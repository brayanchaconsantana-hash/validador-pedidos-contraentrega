"""AGENTE CONCIERGE (WhatsApp).

Compuerta #2 contra ventas ficticias. Le escribe al cliente con la direccion
YA NORMALIZADA POR GOOGLE y exige un si explicito.

--- Por que son DOS nodos y no uno -----------------------------------------

El cliente contesta en horas, o nunca. El agente no puede quedarse bloqueado
esperando: se suspende con `interrupt()` y el proceso puede morirse.

Cuando LangGraph reanuda un nodo interrumpido, lo **re-ejecuta desde la primera
linea**. Si el envio del WhatsApp viviera en el mismo nodo que el `interrupt`,
cada reanudacion volveria a mandarle el mensaje al cliente. Por eso:

    concierge_send   -> efecto secundario (enviar). Se checkpointea y no se repite.
    concierge_await  -> solo espera y clasifica. Re-ejecutarlo es inofensivo.

El contador de intentos vive en el estado, no en una variable local, porque
entre un nodo y el otro el proceso pudo haberse reiniciado.

--- Clasificacion de la respuesta ------------------------------------------

Es el punto mas delicado del sistema, porque un falso positivo despacha
mercancia que nadie pidio. Reglas, en este orden:

  1. Se busca por PALABRA COMPLETA, nunca por substring. "No, yo no confirmo
     nada" contiene la palabra "confirmo": un matcher ingenuo la aprobaria.
  2. Las marcas de INCERTIDUMBRE ("no se", "tal vez", "dejame ver") se
     evaluan primero y jamas producen un si.
  3. Pedir cambio de direccion invalida la confirmacion: lo verificado fue
     la direccion anterior, no la nueva.
  4. La NEGACION gana sobre la afirmacion.
  5. Silencio no es consentimiento.
  6. Si tras `max_confirm_attempts` sigue ambiguo, decide un humano.
"""

from __future__ import annotations

import re
from typing import Any

from langgraph.types import interrupt

from ..config import settings
from ..state import (
    TIMEOUT_SENTINEL,
    ApproveAction,
    HaltReason,
    HumanRequestKind,
    OrderState,
    OrderStatus,
    WaitKind,
)
from ..tools import whatsapp
from ..tools.base import ExternalApiError
from ..utils import normalize
from ._common import emit, escalate, halt, now_iso

AGENT = "CONCIERGE"
SEND_NODE = "concierge_send"
AWAIT_NODE = "concierge_await"

CONFIRMED = "CONFIRMADO"
DECLINED = "RECHAZADO"
AMBIGUOUS = "AMBIGUO"

# Orden de evaluacion: 1) cambio de direccion, 2) incertidumbre,
# 3) negacion, 4) afirmacion. Cualquier otra cosa es ambigua.
_ADDRESS_CHANGE = [
    r"\bcambi\w*\b.{0,20}\bdireccion\b",
    r"\botra direccion\b",
    r"\bmejor (?:a|en|para)\b",
    r"\benvi\w+\s+a\s+(?:la|el|otra)\b",
]
_UNCERTAIN = [
    r"\bno se\b",
    r"\btal vez\b",
    r"\bquiza\w*\b",
    r"\bcreo que\b",
    r"\bdejame ver\b",
    r"\bdespues\b",
    r"\bmas tarde\b",
    r"\bmanana\b",
    r"\bmm+\b",
    r"\bno estoy segur\w*\b",
]
_NEGATIVE = [
    r"\bno\b",
    r"\bnop\w*\b",
    r"\bnunca\b",
    r"\bjamas\b",
    r"\bcancel\w*\b",
    r"\banul\w*\b",
    r"\bnegativo\b",
    r"\bequivoc\w*\b",
    r"\bfraude\b",
    r"\bestafa\b",
    r"\bno pedi\b",
]
_AFFIRMATIVE = [
    r"\bsi+\b",
    r"\bclaro\b",
    r"\bconfirm\w*\b",
    r"\bcorrecto\b",
    r"\bdale\b",
    r"\blisto\b",
    r"\boka?y?\b",
    r"\bde acuerdo\b",
    r"\bafirmativo\b",
    r"\bexacto\b",
    r"\bperfecto\b",
    r"\bacepto\b",
]


def _first_match(text: str, patterns: list[str]) -> str | None:
    for pattern in patterns:
        if re.search(pattern, text):
            return pattern
    return None


def classify_reply(reply: str) -> tuple[str, str]:
    """Clasifica la respuesta del cliente. Devuelve (veredicto, motivo)."""
    text = normalize(reply)
    if not text:
        return AMBIGUOUS, "respuesta vacia"

    if _first_match(text, _ADDRESS_CHANGE):
        return AMBIGUOUS, "el cliente pide cambiar la direccion ya verificada"
    if _first_match(text, _UNCERTAIN):
        return AMBIGUOUS, "el cliente expresa duda, no un si"
    if _first_match(text, _NEGATIVE):
        return DECLINED, "negacion explicita"
    if _first_match(text, _AFFIRMATIVE):
        return CONFIRMED, "afirmacion explicita"
    return AMBIGUOUS, "no coincide con ningun patron conocido"


# ---------------------------------------------------------------------------
# Nodo 1: enviar. Tiene efecto secundario, por eso vive solo.
# ---------------------------------------------------------------------------
def send_confirmation(state: OrderState) -> dict[str, Any]:
    order = state["order"]
    geo = state["geo"]
    phone = order["phone"]
    attempt = state.get("confirm_attempt", 0)

    # El segundo mensaje depende de POR QUE se vuelve a escribir. No es lo
    # mismo que el cliente contestara algo confuso a que no contestara nada.
    motivo = state.get("reask_reason", "")
    if attempt == 0:
        text = whatsapp.build_confirmation_message(order, geo)
        label = "Mensaje de confirmacion"
    elif motivo == "silencio":
        text = whatsapp.build_reminder_message(order)
        label = "Recordatorio por silencio"
    else:
        text = whatsapp.build_clarification_message()
        label = "Repregunta por ambiguedad"

    try:
        whatsapp.send_message(phone, text)
    except ExternalApiError as exc:
        return escalate(
            AGENT,
            HumanRequestKind.API_FAILURE,
            "WhatsApp fallo ({0}). Reintento o detengo?".format(exc.detail),
            resume_to=SEND_NODE,
            options=["reintentar", "detener"],
            context={"telefono": phone, "order_id": order["order_id"]},
        )

    return {
        "confirm_attempt": attempt + 1,
        "retry_contact": False,
        "reask_reason": "",
        "status": OrderStatus.CONTACTING_CUSTOMER.value,
        "human_request": None,
        "audit": [
            emit(
                AGENT,
                OrderStatus.CONTACTING_CUSTOMER.value,
                "{0} enviado a {1} (intento {2}/{3})".format(
                    label, phone, attempt + 1, settings.max_confirm_attempts
                ),
                "wait",
            )
        ],
    }


# ---------------------------------------------------------------------------
# Nodo 2: esperar. Sin efectos secundarios: se puede re-ejecutar sin dano.
# ---------------------------------------------------------------------------
def await_reply(state: OrderState) -> dict[str, Any]:
    order = state["order"]
    geo = state["geo"]
    phone = order["phone"]
    attempt = state.get("confirm_attempt", 1)

    # <-- Aqui el pedido se congela. El proceso puede morirse sin perder nada.
    #     Lo despierta el webhook de WhatsApp o el barrido de vencimientos.
    raw_reply = interrupt(
        {
            "kind": WaitKind.CUSTOMER_REPLY.value,
            "agent": AGENT,
            "question": "Esperando la respuesta de {0} al intento {1}.".format(phone, attempt),
            "order_id": order["order_id"],
            "phone": phone,
            "attempt": attempt,
            "timeout_hours": settings.customer_reply_timeout_hours,
        }
    )

    silent = state.get("silent_replies", 0)
    audit: list[dict[str, Any]] = []
    timed_out = raw_reply is None or raw_reply == TIMEOUT_SENTINEL

    if timed_out:
        silent += 1
        verdict, motive = AMBIGUOUS, "vencio la ventana de espera"
        audit.append(
            emit(
                AGENT,
                "SIN_RESPUESTA",
                "El cliente no contesto en {0}h.".format(settings.customer_reply_timeout_hours),
                "warn",
            )
        )
    else:
        reply = str(raw_reply)
        audit.append(emit(AGENT, "RESPUESTA", 'Cliente respondio: "{0}"'.format(reply)))
        verdict, motive = classify_reply(reply)

    # --- Rechazo explicito -------------------------------------------------
    if verdict == DECLINED:
        audit.append(emit(AGENT, DECLINED, "Clasificado como RECHAZO ({0}).".format(motive), "fail"))
        stop = halt(
            AGENT,
            HaltReason.CUSTOMER_DECLINED,
            'El cliente no confirmo la compra: "{0}"'.format(raw_reply),
        )
        stop["audit"] = audit + stop["audit"]
        stop["silent_replies"] = silent
        return stop

    # --- Confirmacion ------------------------------------------------------
    if verdict == CONFIRMED:
        audit.append(
            emit(
                AGENT,
                OrderStatus.CUSTOMER_CONFIRMED.value,
                "Clasificado como CONFIRMACION ({0}). Delegando al Agente Logistico.".format(motive),
                "ok",
            )
        )
        return {
            "contact": {
                "channel": "whatsapp",
                "phone": phone,
                "reply": str(raw_reply),
                "verdict": CONFIRMED,
                "attempts": attempt,
                "confirmed_at": now_iso(),
                "confirmed_by": "CLIENTE",
                "confirmed_address": geo.get("formatted_address", ""),
            },
            "customer_confirmed": True,
            "silent_replies": silent,
            "retry_contact": False,
            "status": OrderStatus.CUSTOMER_CONFIRMED.value,
            "human_request": None,
            "audit": audit,
        }

    # --- Ni si ni no: quedan intentos? -------------------------------------
    if not timed_out:
        audit.append(emit(AGENT, AMBIGUOUS, "Respuesta AMBIGUA ({0}).".format(motive), "warn"))

    if attempt < settings.max_confirm_attempts:
        audit.append(emit(AGENT, "REINTENTO", "Volviendo a escribirle al cliente.", "wait"))
        return {
            "retry_contact": True,
            "silent_replies": silent,
            "reask_reason": "silencio" if timed_out else "ambiguo",
            "audit": audit,
        }

    # --- Se agotaron los intentos ------------------------------------------
    if silent >= attempt:
        stop = halt(
            AGENT,
            HaltReason.CUSTOMER_NO_RESPONSE,
            "El cliente no respondio en {0} intentos. El silencio no es una confirmacion.".format(
                attempt
            ),
        )
        stop["audit"] = audit + stop["audit"]
        stop["silent_replies"] = silent
        return stop

    result = escalate(
        AGENT,
        HumanRequestKind.LOGIC_EXCEPTION,
        "El cliente respondio de forma ambigua {0} veces y no puedo deducir un si "
        "o un no. Apruebo el pedido o lo detengo?".format(attempt),
        # Si el humano aprueba, el pedido sigue derecho a Dropi: no tiene
        # sentido volver a escribirle al cliente.
        resume_to="push_to_dropi",
        options=["aprobar", "detener"],
        approve_action=ApproveAction.CONFIRM_CUSTOMER.value,
        context={"telefono": phone, "order_id": order["order_id"]},
    )
    result["contact"] = {
        "channel": "whatsapp",
        "phone": phone,
        "verdict": AMBIGUOUS,
        "attempts": attempt,
    }
    result["silent_replies"] = silent
    result["audit"] = audit + result["audit"]
    return result
