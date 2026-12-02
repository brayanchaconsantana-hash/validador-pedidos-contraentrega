"""Runtime: arranca pedidos y los despierta cuando llega un evento externo.

Esta es la capa que en produccion consumen tres entradas distintas:

    webhook orders/create de Shopify  -> start_order()
    webhook de mensajes de WhatsApp   -> deliver_customer_reply()
    cron cada N minutos               -> sweep_timeouts()
    bandeja del equipo                -> pending() / resolve_human()

El grafo nunca bloquea. Cada llamada lo empuja hasta la siguiente pausa y
devuelve un `Outcome` que dice exactamente que esta esperando y por que.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from langgraph.types import Command

from .config import settings
from .graph import build_graph
from .persistence import OrderRegistry, TrackedOrder, connect, open_checkpointer, utc_now
from .state import TIMEOUT_SENTINEL, OrderStatus, WaitKind
from .tools import shopify
from .tools.base import ExternalApiError

WAITING_CUSTOMER = "CLIENTE"
WAITING_HUMAN = "HUMANO"


class Clock:
    """Reloj inyectable. En produccion es la hora real; en tests se adelanta."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or utc_now()

    def __call__(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> datetime:
        self._now = self._now + timedelta(**delta)
        return self._now


@dataclass
class Outcome:
    """Donde quedo un pedido despues de empujarlo."""

    thread_id: str
    order_id: str
    status: str
    waiting_for: str | None          # None | "CLIENTE" | "HUMANO"
    request: dict[str, Any] | None   # payload del interrupt, si esta pausado
    halt_reason: str | None
    dropi_order_id: str | None
    state: dict[str, Any] = field(repr=False, default_factory=dict)
    note: str = ""
    # Resultado de escribir la decision de vuelta en Shopify. `None` mientras
    # el pedido siga en curso; con "error" dentro si la Admin API fallo.
    shopify_sync: dict[str, Any] | None = None

    @property
    def is_pending(self) -> bool:
        return self.waiting_for is not None

    @property
    def reached_dropi(self) -> bool:
        return bool(self.dropi_order_id)


@dataclass
class BackfillReport:
    """Que encontro la red de seguridad y que hizo con ello."""

    max_age_days: int
    applied: bool
    reviewed: int = 0
    already_known: int = 0
    cancelled: int = 0
    too_old: int = 0
    sin_id: int = 0
    candidates: list[dict[str, Any]] = field(default_factory=list, repr=False)
    processed: list[Outcome] = field(default_factory=list, repr=False)

    @property
    def missing(self) -> int:
        """Pedidos que se escaparon del webhook."""
        return len(self.candidates)


def parse_iso(valor: str | None) -> datetime | None:
    """Fecha ISO de Shopify a datetime con zona horaria. `None` si no se puede."""
    if not valor:
        return None
    texto = str(valor).replace("Z", "+00:00")
    try:
        momento = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def interrupt_value(state: dict[str, Any]) -> dict[str, Any] | None:
    """Extrae el payload del interrupt de un estado pausado."""
    interrupts = state.get("__interrupt__")
    if not interrupts:
        return None
    first = interrupts[0]
    value = getattr(first, "value", first)
    return value if isinstance(value, dict) else {"question": str(value)}


class Orchestrator:
    """Fachada sobre el grafo persistente."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db_path = Path(db_path or settings.db_path)
        self.clock = clock or Clock()
        self.checkpointer = open_checkpointer(self.db_path)
        self._conn = connect(self.db_path)
        self.registry = OrderRegistry(self._conn)
        self.graph = build_graph(self.checkpointer)

    # --- Ciclo de vida -----------------------------------------------------
    def close(self) -> None:
        for conn in (getattr(self.checkpointer, "conn", None), self._conn):
            try:
                if conn is not None:
                    conn.close()
            except Exception:  # noqa: BLE001 - cerrar nunca debe tumbar el proceso
                pass

    def __enter__(self) -> Orchestrator:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # --- Entradas ----------------------------------------------------------
    def start_order(self, raw_order: dict[str, Any]) -> Outcome:
        """Webhook `orders/create` de Shopify.

        Idempotente: Shopify reintenta sus webhooks, y sin esto un reintento
        crearia una segunda orden en Dropi para el mismo pedido.
        """
        order_id = str(raw_order["id"])
        existing = self.registry.get_by_order(order_id)
        if existing is not None:
            estado = self.snapshot(existing.thread_id, note="duplicado ignorado (idempotencia)")
            if estado.state.get("audit"):
                return estado
            # Reclamo huerfano: el pedido quedo marcado como recibido y el
            # procesamiento murio antes de que ningun agente dejara rastro.
            #
            # Sin esto la venta se pierde en silencio: Shopify reintenta, el
            # registro dice "ese ya lo vi", y nadie vuelve a mirar el pedido.
            # Paso de verdad —un UnicodeEncodeError al pintar un simbolo en
            # consola tumbo el primer pedido que entro por webhook.
            #
            # Se reanuda sobre el MISMO thread, no sobre uno nuevo: asi el
            # checkpointer salta lo que ya estuviera hecho. Y solo cuando la
            # bitacora esta vacia, porque un pedido que alcanzo a moverse pudo
            # haber llegado a Dropi, y repetirlo seria despachar dos veces.
            return self._advance(existing.thread_id, {"raw_order": raw_order, "audit": []})

        thread_id = "ord-{0}-{1}".format(order_id, uuid4().hex[:8])
        phone = ((raw_order.get("customer") or {}).get("phone") or "").strip()
        self.registry.create(order_id, thread_id, phone, self.clock())
        return self._advance(thread_id, {"raw_order": raw_order, "audit": []})

    def deliver_customer_reply(self, phone: str, text: str) -> Outcome | None:
        """Webhook de mensaje entrante de WhatsApp.

        Devuelve `None` si el numero no corresponde a ningun pedido en espera:
        un mensaje suelto no debe despertar nada.
        """
        row = self.registry.find_awaiting_reply(phone)
        if row is None:
            return None
        return self._advance(row.thread_id, Command(resume=text))

    def sweep_timeouts(self) -> list[Outcome]:
        """Cron: vence las esperas que pasaron de la ventana."""
        expired = self.registry.find_expired(self.clock())
        return [self._advance(row.thread_id, Command(resume=TIMEOUT_SENTINEL)) for row in expired]

    def backfill(
        self,
        limit: int = 50,
        max_age_days: int | None = None,
        apply: bool = False,
    ) -> BackfillReport:
        """Recupera pedidos de Shopify que nunca entraron por webhook.

        Es la red de seguridad: si el servidor estuvo caido, el PC apagado, o
        Shopify agoto sus reintentos y desactivo el webhook, esos pedidos
        quedan en la tienda sin que nadie los valide. Esto los rescata.

        Por defecto NO aplica nada: primero informa que haria. Procesar un
        pedido le escribe al cliente, y una lista mal filtrada seria un envio
        masivo de WhatsApps.
        """
        tope = settings.backfill_max_age_days if max_age_days is None else max_age_days
        corte = self.clock() - timedelta(days=tope)

        informe = BackfillReport(max_age_days=tope, applied=apply)
        for raw in shopify.list_recent_orders(limit):
            informe.reviewed += 1
            order_id = str(raw.get("id") or "").strip()

            if not order_id:
                informe.sin_id += 1
                continue
            if self.registry.get_by_order(order_id) is not None:
                informe.already_known += 1
                continue
            if raw.get("cancelled_at"):
                informe.cancelled += 1
                continue

            creado = parse_iso(raw.get("created_at"))
            if creado is not None and creado < corte:
                informe.too_old += 1
                continue

            informe.candidates.append(raw)

        if apply:
            for raw in informe.candidates:
                informe.processed.append(self.start_order(raw))

        return informe

    def resolve_human(self, thread_id: str, answer: str) -> Outcome:
        """Una persona del equipo responde un escalamiento."""
        if self.registry.get_by_thread(thread_id) is None:
            raise KeyError("thread desconocido: {0}".format(thread_id))
        return self._advance(thread_id, Command(resume=answer))

    # --- Consultas ---------------------------------------------------------
    def pending(self) -> list[TrackedOrder]:
        return self.registry.pending()

    def tracked(self) -> list[TrackedOrder]:
        return self.registry.all()

    def snapshot(self, thread_id: str, note: str = "") -> Outcome:
        """Estado actual sin ejecutar nada."""
        row = self.registry.get_by_thread(thread_id)
        if row is None:
            raise KeyError("thread desconocido: {0}".format(thread_id))
        snap = self.graph.get_state(self._config(thread_id))
        values = dict(snap.values or {})
        request = None
        for task in snap.tasks or ():
            for pause in getattr(task, "interrupts", ()) or ():
                request = getattr(pause, "value", None)
                break
            if request is not None:
                break
        return self._outcome(thread_id, row.order_id, values, request, note)

    # --- Interno -----------------------------------------------------------
    def _config(self, thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}}

    def _advance(self, thread_id: str, payload: Any) -> Outcome:
        row = self.registry.get_by_thread(thread_id)
        order_id = row.order_id if row else ""
        state = self.graph.invoke(payload, self._config(thread_id))
        request = interrupt_value(state)
        now = self.clock()
        sync: dict[str, Any] | None = None

        if request is not None and request.get("kind") == WaitKind.CUSTOMER_REPLY.value:
            deadline = now + timedelta(hours=settings.customer_reply_timeout_hours)
            self.registry.mark_waiting_customer(thread_id, request.get("phone", ""), deadline, now)
        elif request is not None:
            self.registry.mark_waiting_human(thread_id, str(request.get("question", "")), now)
        else:
            self.registry.mark_done(
                thread_id, state.get("halt_reason") or state.get("status") or "", now
            )
            sync = self._write_back(thread_id, order_id, state)

        return self._outcome(thread_id, order_id, state, request, shopify_sync=sync)

    # --- Escritura de vuelta a Shopify -------------------------------------
    def _write_back(self, thread_id: str, order_id: str, state: dict[str, Any]) -> dict[str, Any]:
        """Deja rastro en la tienda de lo que se decidio.

        Va FUERA del grafo a proposito. El grafo decide; esto es contabilidad.
        Si la Admin API esta caida, la decision no se invalida ni el pedido se
        queda esperando a un humano: se guarda el fallo y se reintenta despues
        con `retry_shopify_sync()`.
        """
        decision = shopify.Decision(
            order_id=order_id,
            approved=bool((state.get("dropi") or {}).get("dropi_order_id")),
            dropi_order_id=(state.get("dropi") or {}).get("dropi_order_id"),
            halt_reason=state.get("halt_reason"),
            detail=state.get("halt_detail", ""),
        )
        try:
            applied = shopify.apply_decision(decision)
        except ExternalApiError as exc:
            self.registry.record_sync_failure(
                order_id, thread_id, json.dumps(decision.as_dict()), exc.detail, self.clock()
            )
            return {"ok": False, "error": exc.detail}
        self.registry.clear_sync_failure(order_id)
        return {"ok": True, **applied}

    def retry_shopify_sync(self) -> list[dict[str, Any]]:
        """Reintenta las escrituras que quedaron pendientes."""
        results: list[dict[str, Any]] = []
        for row in self.registry.sync_failures():
            decision = shopify.Decision(**json.loads(row["payload"]))
            try:
                applied = shopify.apply_decision(decision)
            except ExternalApiError as exc:
                self.registry.record_sync_failure(
                    decision.order_id, row["thread_id"], row["payload"], exc.detail, self.clock()
                )
                results.append(
                    {"order_id": decision.order_id, "estado": "fallo", "error": exc.detail}
                )
                continue
            self.registry.clear_sync_failure(decision.order_id)
            results.append({"order_id": decision.order_id, "estado": "aplicado", **applied})
        return results

    def pending_sync(self) -> list[dict[str, Any]]:
        return self.registry.sync_failures()

    def _outcome(
        self,
        thread_id: str,
        order_id: str,
        state: dict[str, Any],
        request: dict[str, Any] | None,
        note: str = "",
        shopify_sync: dict[str, Any] | None = None,
    ) -> Outcome:
        waiting = None
        status = state.get("status") or ""
        if request is not None:
            if request.get("kind") == WaitKind.CUSTOMER_REPLY.value:
                waiting, status = WAITING_CUSTOMER, OrderStatus.AWAITING_CUSTOMER.value
            else:
                waiting, status = WAITING_HUMAN, OrderStatus.NEEDS_HUMAN.value
        return Outcome(
            thread_id=thread_id,
            order_id=order_id,
            status=status,
            waiting_for=waiting,
            request=request if isinstance(request, dict) else None,
            halt_reason=state.get("halt_reason"),
            dropi_order_id=(state.get("dropi") or {}).get("dropi_order_id"),
            state=state,
            note=note,
            shopify_sync=shopify_sync,
        )
