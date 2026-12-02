"""Webhooks entrantes: Shopify y WhatsApp.

Son las dos puertas por las que el mundo real entra al sistema:

    POST /webhooks/shopify/orders-create   ->  Orchestrator.start_order()
    GET  /webhooks/whatsapp                ->  handshake de verificacion de Meta
    POST /webhooks/whatsapp                ->  Orchestrator.deliver_customer_reply()

Tres reglas que gobiernan este modulo:

1. **Falla cerrado.** Sin secreto configurado el endpoint responde 503. Un
   secreto ausente jamas significa "acepta todo": significa "no puedo
   verificar quien me esta escribiendo, no proceso nada".
2. **Comparacion en tiempo constante.** `hmac.compare_digest`, nunca `==`.
3. **Deduplicacion por identificador de evento.** Shopify y Meta reintentan
   sus webhooks sin avisar. Un reintento no debe volver a aplicarse.

Presupuesto de tiempo: Shopify corta a los 5 segundos y cuenta la entrega como
fallida. El procesamiento va sincrono porque con las APIs reales cabe de sobra,
y porque asi un fallo devuelve error y Shopify reintenta (que es lo que
queremos: `start_order` es idempotente). Si el volumen crece, el paso siguiente
es encolar el evento y responder 200 de inmediato.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import threading
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from .config import INTEGRATIONS, settings
from . import avisos, panel
from .runtime import Orchestrator

logger = logging.getLogger(__name__)

SHOPIFY_SIGNATURE_HEADER = "X-Shopify-Hmac-Sha256"
SHOPIFY_EVENT_HEADER = "X-Shopify-Webhook-Id"
META_SIGNATURE_HEADER = "X-Hub-Signature-256"


# ---------------------------------------------------------------------------
# Verificacion de firmas
# ---------------------------------------------------------------------------
def verify_shopify_signature(raw_body: bytes, header: str | None, secret: str) -> bool:
    """HMAC-SHA256 del cuerpo crudo, en base64.

    El cuerpo tiene que ser los BYTES tal como llegaron. Si se serializa de
    nuevo desde el JSON parseado, cualquier diferencia de espacios o de orden
    de claves cambia la firma y todo se rechaza.
    """
    if not header or not secret:
        return False
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, header)


def verify_meta_signature(raw_body: bytes, header: str | None, secret: str) -> bool:
    """HMAC-SHA256 del cuerpo crudo, en hexadecimal, con prefijo 'sha256='."""
    if not header or not secret or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


# ---------------------------------------------------------------------------
# Lectura del payload de WhatsApp
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class InboundMessage:
    id: str
    phone: str
    text: str
    kind: str


def _message_text(message: dict[str, Any]) -> str | None:
    """Convierte un mensaje entrante en el texto que clasifica el Concierge.

    Los botones de una plantilla llegan como `button`; los de un mensaje
    interactivo, como `interactive.button_reply`. Se usa el titulo visible
    porque es el que el clasificador entiende ("Si, confirmo").

    Un audio, una foto o una ubicacion NO son una confirmacion, pero tampoco
    son silencio: el cliente esta ahi. Se devuelven como marcador, el
    clasificador los da por ambiguos y el Concierge repregunta.
    """
    kind = message.get("type")

    if kind == "text":
        return ((message.get("text") or {}).get("body") or "").strip()

    if kind == "button":  # boton de respuesta rapida de una plantilla
        button = message.get("button") or {}
        return (button.get("text") or button.get("payload") or "").strip()

    if kind == "interactive":
        interactive = message.get("interactive") or {}
        for key in ("button_reply", "list_reply"):
            reply = interactive.get(key)
            if reply:
                return (reply.get("title") or reply.get("id") or "").strip()
        return None

    if kind:
        return "[mensaje de tipo {0}]".format(kind)
    return None


def extract_messages(payload: dict[str, Any]) -> list[InboundMessage]:
    """Saca los mensajes entrantes de un payload de la Cloud API.

    Meta manda por el mismo webhook los acuses de entrega y lectura, que van
    en `statuses` y no en `messages`. Aqui solo se miran los mensajes: un
    acuse de "entregado" no es una respuesta del cliente.
    """
    found: list[InboundMessage] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            if value.get("messaging_product") != "whatsapp":
                continue
            for message in value.get("messages") or []:
                text = _message_text(message)
                if text is None:
                    continue
                found.append(
                    InboundMessage(
                        id=str(message.get("id") or ""),
                        phone=str(message.get("from") or ""),
                        text=text,
                        kind=str(message.get("type") or ""),
                    )
                )
    return found


# ---------------------------------------------------------------------------
# Aplicacion
# ---------------------------------------------------------------------------
def create_app(
    orchestrator: Orchestrator | None = None,
    *,
    shopify_secret: str | None = None,
    whatsapp_app_secret: str | None = None,
    whatsapp_verify_token: str | None = None,
    sweep_interval: float | None = None,
) -> FastAPI:
    """Construye la app. Todo es inyectable para poder probarla."""
    owns_orchestrator = orchestrator is None
    orch = orchestrator or Orchestrator()

    secrets = {
        "shopify": shopify_secret if shopify_secret is not None else settings.shopify_webhook_secret,
        "whatsapp": (
            whatsapp_app_secret
            if whatsapp_app_secret is not None
            else settings.whatsapp_app_secret
        ),
        "verify": (
            whatsapp_verify_token
            if whatsapp_verify_token is not None
            else settings.whatsapp_verify_token
        ),
    }

    # SQLite y el grafo no son seguros para escrituras concurrentes. Con este
    # candado el servidor procesa un evento a la vez, que es correcto y
    # suficiente a este volumen. Escalar = varias instancias contra Postgres.
    lock = threading.Lock()

    interval = (
        settings.sweep_interval_seconds if sweep_interval is None else float(sweep_interval)
    )

    def sweep_once() -> list[Any]:
        """Vence las esperas cumplidas. Bajo el mismo candado que los webhooks.

        Por eso el barrido vive DENTRO del servidor y no en un cron aparte:
        dos procesos escribiendo el mismo SQLite se pisan. Cuando se migre a
        Postgres puede separarse.
        """
        with lock:
            vencidos = orch.sweep_timeouts()
        # Fuera del candado: el barrido corre solo, de madrugada incluida, y
        # es justo cuando nadie esta mirando la bandeja.
        for outcome in vencidos:
            avisos.por_pedido(outcome)
        return vencidos

    async def sweeper() -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                vencidos = await run_in_threadpool(sweep_once)
            except Exception:  # noqa: BLE001 - un fallo no debe matar el bucle
                logger.exception("Fallo el barrido de vencimientos")
                continue
            if vencidos:
                logger.info("Barrido: %s pedidos vencidos", len(vencidos))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(sweeper()) if interval > 0 else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if owns_orchestrator:
                orch.close()

    app = FastAPI(title="Novamarket AI Agents", lifespan=lifespan)
    app.state.orchestrator = orch
    app.state.sweep_once = sweep_once
    app.state.sweep_interval = interval

    # El panel comparte servidor, orquestador y candado con los webhooks: es
    # el mismo SQLite, y dos escritores lo corrompen. Tambien comparte tunel,
    # que es lo que lo hace alcanzable desde el celular sin montar nada mas.
    app.include_router(panel.build_router(orch, lock))

    def _require_secret(name: str) -> str:
        secret = secrets[name]
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="Falta el secreto de firma. El webhook no procesa nada sin poder "
                "verificar el origen.",
            )
        return secret

    # --- Salud ------------------------------------------------------------
    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "pendientes": len(orch.pending()),
            "sync_pendiente": len(orch.pending_sync()),
            "barrido_cada_seg": interval,
            "firma_shopify": bool(secrets["shopify"]),
            "firma_whatsapp": bool(secrets["whatsapp"]),
            # Para poder comprobar, ANTES de apuntarle una tienda real, que
            # nada mas de lo previsto esta conectado al mundo.
            "integraciones": {
                name: ("live" if settings.is_live(name) else "mock") for name in INTEGRATIONS
            },
        }

    # --- Shopify ----------------------------------------------------------
    @app.post("/webhooks/shopify/orders-create")
    async def shopify_orders_create(request: Request) -> dict[str, Any]:
        secret = _require_secret("shopify")
        raw = await request.body()

        if not verify_shopify_signature(raw, request.headers.get(SHOPIFY_SIGNATURE_HEADER), secret):
            raise HTTPException(status_code=401, detail="Firma de Shopify invalida")

        try:
            order = json.loads(raw)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Cuerpo JSON invalido") from None
        if not isinstance(order, dict) or not order.get("id"):
            raise HTTPException(status_code=400, detail="El pedido no trae 'id'")

        event_id = request.headers.get(SHOPIFY_EVENT_HEADER) or ""

        def _handle() -> dict[str, Any]:
            with lock:
                if not orch.registry.claim_event(event_id, orch.clock()):
                    return {"estado": "duplicado", "order_id": str(order["id"])}
                outcome = orch.start_order(order)
                avisos.por_pedido(outcome)
                return {
                    "estado": "procesado",
                    "order_id": outcome.order_id,
                    "thread_id": outcome.thread_id,
                    "esperando": outcome.waiting_for,
                    "dropi_order_id": outcome.dropi_order_id,
                }

        return await run_in_threadpool(_handle)

    # --- WhatsApp: handshake de registro ----------------------------------
    @app.get("/webhooks/whatsapp")
    async def whatsapp_verify(request: Request) -> PlainTextResponse:
        """Meta llama aqui una sola vez, al registrar el webhook."""
        token = _require_secret("verify")
        params = request.query_params
        if params.get("hub.mode") == "subscribe" and hmac.compare_digest(
            params.get("hub.verify_token") or "", token
        ):
            return PlainTextResponse(params.get("hub.challenge") or "")
        raise HTTPException(status_code=403, detail="Token de verificacion invalido")

    # --- WhatsApp: mensajes entrantes -------------------------------------
    @app.post("/webhooks/whatsapp")
    async def whatsapp_inbound(request: Request) -> dict[str, Any]:
        secret = _require_secret("whatsapp")
        raw = await request.body()

        if not verify_meta_signature(raw, request.headers.get(META_SIGNATURE_HEADER), secret):
            raise HTTPException(status_code=401, detail="Firma de Meta invalida")

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Cuerpo JSON invalido") from None

        messages = extract_messages(payload if isinstance(payload, dict) else {})

        def _handle() -> dict[str, Any]:
            aplicados: list[dict[str, Any]] = []
            with lock:
                for message in messages:
                    if not orch.registry.claim_event(message.id, orch.clock()):
                        aplicados.append({"id": message.id, "estado": "duplicado"})
                        continue
                    outcome = orch.deliver_customer_reply(message.phone, message.text)
                    avisos.por_pedido(outcome)
                    if outcome is None:
                        # Ningun pedido esperaba a este numero. No es un error:
                        # la gente escribe cuando quiere.
                        aplicados.append({"id": message.id, "estado": "sin_pedido_en_espera"})
                        continue
                    aplicados.append(
                        {
                            "id": message.id,
                            "estado": "aplicado",
                            "order_id": outcome.order_id,
                            "esperando": outcome.waiting_for,
                            "dropi_order_id": outcome.dropi_order_id,
                        }
                    )
            return {"recibidos": len(messages), "resultados": aplicados}

        # Siempre 200: si Meta recibe un error, reintenta y termina
        # desactivando el webhook.
        return await run_in_threadpool(_handle)

    return app
