"""AGENTE LOGISTICO (Dropi).

Es el unico agente que escribe en un sistema externo con consecuencias
economicas, asi que abre con una asercion de defensa en profundidad: vuelve a
exigir las dos compuertas aunque el grafo ya las haya evaluado.

Si alguien recablea `graph.py` y conecta este nodo por error, el pedido
revienta en vez de despacharse. Esa es la garantia de "Cero Ventas Ficticias":
no depende de que el grafo este bien dibujado.
"""

from __future__ import annotations

from typing import Any

from .. import console_ui
from ..state import HumanRequestKind, OrderState, OrderStatus
from ..tools import dropi
from ..tools.base import ExternalApiError
from ._common import emit, escalate

AGENT = "LOGISTICA"
NODE = "push_to_dropi"


class GateViolationError(RuntimeError):
    """Se intento crear una orden en Dropi sin pasar las compuertas."""


def push_to_dropi(state: OrderState) -> dict[str, Any]:
    # --- Defensa en profundidad -------------------------------------------
    if not state.get("address_verified"):
        raise GateViolationError(
            "Se llego a Dropi sin verificacion de direccion. Revisar el cableado de graph.py."
        )
    if not state.get("customer_confirmed"):
        raise GateViolationError(
            "Se llego a Dropi sin confirmacion del cliente. Revisar el cableado de graph.py."
        )

    order = state["order"]
    geo = state["geo"]
    contact = state["contact"]

    audit = [
        emit(
            AGENT,
            OrderStatus.PUSHING_TO_DROPI.value,
            "Compuertas OK (direccion verificada + cliente confirmado). Transcribiendo el pedido.",
            "wait",
        )
    ]

    # --- Ciudad: se usa la que verifico Google, no la que escribio el cliente
    city_name = geo.get("verified_city") or order.get("city", "")
    # `dropi_city_id` solo existe si un humano lo aporto en un escalamiento
    # anterior. Se prefiere sobre el catalogo porque es una correccion manual.
    city_id = order.get("dropi_city_id") or dropi.resolve_city_id(city_name)

    if city_id is not None and not str(city_id).strip().isdigit():
        audit.append(
            emit(AGENT, "DATO_INVALIDO", "'{0}' no es un city_id valido.".format(city_id), "warn")
        )
        city_id = None

    if city_id is None:
        # Se escala como DATO_FALTANTE, no como pregunta si/no: lo que hace
        # falta es un id concreto. Una aprobacion a ciegas no lo resolveria y
        # el pedido volveria a escalar en bucle.
        result = escalate(
            AGENT,
            HumanRequestKind.MISSING_FIELD,
            "La ciudad '{0}' no esta en el catalogo de Dropi y no voy a elegir una "
            "parecida. Cual es el city_id correcto?".format(city_name),
            resume_to=NODE,
            field="dropi_city_id",
            context={"ciudad": city_name},
        )
        result["audit"] = audit + result["audit"]
        return result

    city_id = int(city_id)

    payload = dropi.build_payload(order, geo, contact, city_id)
    audit.append(
        emit(AGENT, "PAYLOAD", "Payload de Dropi construido (city_id={0}).".format(city_id))
    )
    console_ui.payload("Payload enviado a Dropi", payload)

    # --- Creacion de la orden ---------------------------------------------
    try:
        response = dropi.create_order(payload)
    except ExternalApiError as exc:
        result = escalate(
            AGENT,
            HumanRequestKind.API_FAILURE,
            "Dropi rechazo la orden ({0}). Reintento o detengo?".format(exc.detail),
            resume_to=NODE,
            options=["reintentar", "detener"],
            context={"order_id": order["order_id"]},
        )
        result["audit"] = audit + result["audit"]
        return result

    created = response.get("objects") or {}
    audit.append(
        emit(
            AGENT,
            OrderStatus.SENT_TO_DROPI.value,
            "Orden creada en Dropi: {0} (estado {1}).".format(
                created.get("id", "?"), created.get("status", "?")
            ),
            "ok",
        )
    )

    return {
        "dropi": {
            "dropi_order_id": created.get("id"),
            "dropi_status": created.get("status"),
            "guide_number": created.get("guide_number"),
            "payload": payload,
        },
        "status": OrderStatus.SENT_TO_DROPI.value,
        "human_request": None,
        "audit": audit,
    }
