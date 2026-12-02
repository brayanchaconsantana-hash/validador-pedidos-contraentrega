"""AGENTE GERENTE (orquestador).

No geocodifica, no escribe por WhatsApp y no toca Dropi. Sus cuatro trabajos:

1. `intake`        - recibe el JSON de Shopify, lo normaliza y exige datos completos.
2. `human_review`  - unico punto de contacto con el humano.
3. `halt`          - cierra el pedido detenido y explica por que.
4. `finish`        - cierra el pedido aprobado.

Las decisiones de ruteo NO viven aqui sino en `graph.py`, como aristas
condicionales: son codigo determinista, no criterio de un modelo.
"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from .. import console_ui
from ..config import settings
from ..state import ApproveAction, HaltReason, HumanRequestKind, OrderState, OrderStatus
from ..tools import shopify
from ._common import emit, escalate, halt

AGENT = "GERENTE"


# ---------------------------------------------------------------------------
# 1. Recepcion y validacion de datos
# ---------------------------------------------------------------------------
def intake(state: OrderState) -> dict[str, Any]:
    """Normaliza el pedido de Shopify y verifica que no falte ningun dato."""
    # Si ya existe `order` es porque volvemos de un Human-in-the-Loop:
    # no se re-normaliza para no pisar el dato que aporto el humano.
    order = state.get("order") or shopify.normalize_order(state["raw_order"])

    audit = [
        emit(
            AGENT,
            OrderStatus.RECEIVED.value,
            "Pedido {0} recibido de Shopify | {1} | {2} | ${3} {4}".format(
                order["order_id"],
                order["customer_name"] or "(sin nombre)",
                order["city"] or "(sin ciudad)",
                order["total"] or "?",
                order["currency"],
            ),
        )
    ]

    # `not order.get(f)` cubre cadena vacia, lista vacia, None y clave ausente.
    missing = [field for field in settings.required_order_fields if not order.get(field)]

    if missing:
        field = missing[0]
        audit.append(
            emit(
                AGENT,
                OrderStatus.VALIDATING_DATA.value,
                "Faltan datos obligatorios: {0}".format(", ".join(missing)),
                "fail",
            )
        )
        result = escalate(
            AGENT,
            HumanRequestKind.MISSING_FIELD,
            "El pedido {0} no trae '{1}'. Cual es el valor correcto?".format(
                order["order_id"], field
            ),
            resume_to="intake",
            field=field,
            context={"order_id": order["order_id"], "faltantes": missing},
        )
        result["order"] = order
        result["audit"] = audit + result["audit"]
        return result

    audit.append(
        emit(
            AGENT,
            OrderStatus.VALIDATING_DATA.value,
            "Datos completos. Delegando al Agente de Verificacion.",
            "ok",
        )
    )
    return {
        "order": order,
        "status": OrderStatus.VALIDATING_DATA.value,
        "halted": False,
        "human_request": None,
        "audit": audit,
    }


# ---------------------------------------------------------------------------
# 2. Human-in-the-Loop
# ---------------------------------------------------------------------------
def human_review(state: OrderState) -> dict[str, Any]:
    """Pausa el grafo y espera la decision de una persona.

    `interrupt()` congela la ejecucion y la persiste en el checkpointer. Al
    reanudar con `Command(resume=...)` este nodo se re-ejecuta desde el
    principio, por eso no debe tener efectos secundarios antes del interrupt.
    """
    request = state.get("human_request") or {}

    # <-- La ejecucion se detiene exactamente aqui.
    answer = str(interrupt(request)).strip()

    kind = request.get("kind")
    order = dict(state.get("order") or {})
    audit = [emit("HUMANO", "RESPUESTA", "El humano respondio: '{0}'".format(answer), "info")]

    # --- Dato faltante: el humano lo aporta y se revalida ------------------
    if kind == HumanRequestKind.MISSING_FIELD.value:
        field = request.get("field")
        if not answer:
            stop = halt(
                "HUMANO",
                HaltReason.HUMAN_ABORTED,
                "El humano no aporto el campo '{0}'.".format(field),
            )
            stop["audit"] = audit + stop["audit"]
            return stop
        order[field] = answer
        audit.append(emit(AGENT, "DATO_APORTADO", "Campo '{0}' completado manualmente.".format(field), "ok"))
        return {"order": order, "human_request": None, "audit": audit}

    # --- Falla de API: reintentar o abortar --------------------------------
    if kind == HumanRequestKind.API_FAILURE.value:
        if answer.lower().startswith("reint"):
            audit.append(emit(AGENT, "REINTENTO", "Reintentando la llamada fallida.", "wait"))
            return {"human_request": None, "audit": audit}
        stop = halt("HUMANO", HaltReason.HUMAN_ABORTED, "El humano decidio no reintentar.")
        stop["audit"] = audit + stop["audit"]
        return stop

    # --- Excepcion logica: aprobar manualmente o abortar -------------------
    if kind == HumanRequestKind.LOGIC_EXCEPTION.value:
        if answer.lower().startswith("aprob"):
            accion = request.get("approve_action")

            # Cada escalamiento declara QUE abre su "aprobar". Aprobar una
            # direccion dudosa no puede dar por confirmado al cliente.
            if accion == ApproveAction.ACCEPT_ADDRESS.value:
                audit.append(
                    emit(
                        AGENT,
                        "APROBACION_MANUAL",
                        "DIRECCION aprobada manualmente. Sigue faltando la "
                        "confirmacion del cliente.",
                        "warn",
                    )
                )
                return {"human_request": None, "address_verified": True, "audit": audit}

            if accion == ApproveAction.CONFIRM_CUSTOMER.value:
                contact = dict(state.get("contact") or {})
                contact["confirmed_by"] = "HUMANO"
                contact["reply"] = contact.get("reply") or "(aprobado manualmente)"
                audit.append(
                    emit(
                        AGENT,
                        "APROBACION_MANUAL",
                        "COMPRA aprobada manualmente por un humano. Queda registrado en Dropi.",
                        "warn",
                    )
                )
                return {
                    "human_request": None,
                    "customer_confirmed": True,
                    "contact": contact,
                    "audit": audit,
                }

            # Escalamiento sin accion declarada: no se abre ninguna compuerta
            # a ciegas. Preferible detener que abrir la equivocada.
            stop = halt(
                "HUMANO",
                HaltReason.HUMAN_ABORTED,
                "El escalamiento no declara que abre un 'aprobar'. No se abre "
                "ninguna compuerta por si acaso.",
            )
            stop["audit"] = audit + stop["audit"]
            return stop

        stop = halt("HUMANO", HaltReason.HUMAN_ABORTED, "El humano no aprobo el pedido.")
        stop["audit"] = audit + stop["audit"]
        return stop

    stop = halt("HUMANO", HaltReason.HUMAN_ABORTED, "Escalamiento sin tipo reconocido.")
    stop["audit"] = audit + stop["audit"]
    return stop


# ---------------------------------------------------------------------------
# 3 y 4. Nodos terminales
# ---------------------------------------------------------------------------
def halt_node(state: OrderState) -> dict[str, Any]:
    """Cierre de un pedido detenido."""
    order = state.get("order") or {}
    console_ui.verdict(
        approved=False,
        title="Pedido {0} - motivo: {1}".format(
            order.get("order_id", "?"), state.get("halt_reason", "?")
        ),
        detail=state.get("halt_detail", ""),
    )
    return {
        "status": OrderStatus.HALTED.value,
        "audit": [emit(AGENT, OrderStatus.HALTED.value, "Pedido cerrado sin enviar a Dropi.", "fail")],
    }


def finish_node(state: OrderState) -> dict[str, Any]:
    """Cierre de un pedido aprobado."""
    order = state.get("order") or {}
    dropi = state.get("dropi") or {}
    console_ui.verdict(
        approved=True,
        title="Pedido {0} -> orden Dropi {1}".format(
            order.get("order_id", "?"), dropi.get("dropi_order_id", "?")
        ),
        detail="Direccion verificada por Google Maps y compra confirmada por el cliente.",
    )
    return {
        "status": OrderStatus.SENT_TO_DROPI.value,
        "audit": [emit(AGENT, OrderStatus.SENT_TO_DROPI.value, "Flujo completado con exito.", "ok")],
    }
