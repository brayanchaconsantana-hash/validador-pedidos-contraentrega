"""Adaptador de WhatsApp.

Fase 1: `send_message` es un mock.
Fase 3: pasa a ser un POST a la WhatsApp Cloud API.

OJO con el sentido del flujo: el agente NUNCA "lee" mensajes. Envia y se
suspende. Los mensajes ENTRANTES llegan por webhook y entran al sistema por
`runtime.Orchestrator.deliver_customer_reply`, no por este modulo.
`simulate_inbound` existe solo para que el demo y los tests puedan hacer de
webhook sin levantar un servidor.
"""

from __future__ import annotations

from typing import Any

from ..config import settings
from ..mocks.whatsapp import MOCK_REPLIES, MOCK_SEND_FAILURE
from ..utils import normalize_phone
from .base import ExternalApiError

SERVICE = "WhatsApp"
GRAPH_URL = "https://graph.facebook.com/{version}/{phone_id}/messages"
TIMEOUT_SECONDS = 20.0


def send_message(phone: str, text: str) -> dict[str, Any]:
    """Envia un mensaje al cliente.

    NO se reintenta a proposito. Si el mensaje salio pero la respuesta se
    perdio, un reintento le llegaria dos veces al cliente. Ante la duda,
    escala: es mejor que una persona revise a que el cliente reciba el mismo
    mensaje duplicado y desconfie.
    """
    if settings.is_live("whatsapp"):
        return _send_live(phone, text)
    if phone in MOCK_SEND_FAILURE:
        raise ExternalApiError(SERVICE, MOCK_SEND_FAILURE[phone])
    return {"messaging_product": "whatsapp", "to": phone, "status": "sent", "body": text}


def _api_phone(phone: str) -> str:
    """La Cloud API quiere solo digitos: '+57 311...' -> '57311...'."""
    return normalize_phone(phone, settings.default_country_code).lstrip("+")


def build_payload(phone: str, text: str) -> dict[str, Any]:
    """Arma el cuerpo del mensaje segun haya plantilla configurada o no.

    La Cloud API no deja INICIAR una conversacion con texto libre: el primer
    mensaje tiene que ser una plantilla aprobada por Meta. Solo despues de
    que el cliente responde se abre la ventana de 24h para texto libre.

    Con `WHATSAPP_TEMPLATE` puesto se envia esa plantilla, pasandole el texto
    como unico parametro del cuerpo. Sin ella se manda texto libre, que sirve
    para responder dentro de la ventana pero fallara al iniciar.
    """
    destino = _api_phone(phone)
    plantilla = settings.whatsapp_template.strip()

    if not plantilla:
        return {
            "messaging_product": "whatsapp",
            "to": destino,
            "type": "text",
            "text": {"body": text},
        }

    return {
        "messaging_product": "whatsapp",
        "to": destino,
        "type": "template",
        "template": {
            "name": plantilla,
            "language": {"code": settings.whatsapp_template_language},
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": text}]}
            ],
        },
    }


def _send_live(phone: str, text: str) -> dict[str, Any]:
    if not settings.whatsapp_token or not settings.whatsapp_phone_number_id:
        raise ExternalApiError(
            SERVICE,
            "'whatsapp' esta en NOVAMARKET_LIVE pero falta WHATSAPP_TOKEN o "
            "WHATSAPP_PHONE_NUMBER_ID",
        )

    import httpx

    url = GRAPH_URL.format(
        version=settings.whatsapp_api_version, phone_id=settings.whatsapp_phone_number_id
    )
    try:
        respuesta = httpx.post(
            url,
            json=build_payload(phone, text),
            headers={
                "Authorization": "Bearer {0}".format(settings.whatsapp_token),
                "Content-Type": "application/json",
            },
            timeout=TIMEOUT_SECONDS,
        )
        respuesta.raise_for_status()
        return respuesta.json()
    except httpx.HTTPStatusError as exc:
        # Meta explica el motivo en el cuerpo; sin eso el error es inutil.
        detalle = "HTTP {0}".format(exc.response.status_code)
        try:
            error = (exc.response.json() or {}).get("error") or {}
            if error.get("message"):
                detalle = "{0}: {1}".format(detalle, error["message"])
        except ValueError:
            pass
        raise ExternalApiError(SERVICE, detalle) from exc
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            SERVICE, "fallo de red: {0}".format(type(exc).__name__)
        ) from exc


def simulate_inbound(phone: str, attempt: int) -> str | None:
    """Guion del cliente simulado para el intento `attempt` (1-indexado).

    Hace de webhook entrante en el demo y en los tests. `None` significa que
    el cliente no contesta y la espera terminara venciendo.
    """
    replies = MOCK_REPLIES.get(phone)
    if not replies:
        # Numero desconocido: silencio. Jamas una confirmacion.
        return None
    index = attempt - 1
    return replies[index] if 0 <= index < len(replies) else None


def build_confirmation_message(order: dict[str, Any], geo: dict[str, Any]) -> str:
    """Redacta el mensaje de confirmacion.

    Muestra la direccion TAL COMO LA ESCRIBIO EL CLIENTE, que es la que va a
    recibir el domiciliario. Antes se mostraba la normalizada por Google, pero
    con datos reales se vio que Google puede recortarla ("Calle 36 # 27-14" ->
    "Cl 36 #27"): el cliente no reconoceria su direccion, y confirmaria una
    que no se puede entregar.

    Google sigue mandando en la VERIFICACION. Aqui solo se usa para nombrar
    la ciudad que quedo confirmada.
    """
    from . import shopify
    items = "\n".join(
        "  - {0} x{1}".format(item.get("title", "?"), item.get("quantity", 1))
        for item in order.get("line_items", [])
    )
    return (
        "Hola {name}! Te escribimos de {marca}.\n"
        "Queremos confirmar tu pedido {oid}:\n"
        "{items}\n"
        "Total: ${total} {cur} (pago contra entrega)\n"
        "Direccion de entrega: {addr}\n\n"
        "Respondes SI para confirmar o NO para cancelar?"
    ).format(
        marca=settings.nombre_comercial,
        name=order.get("first_name") or order.get("customer_name", ""),
        oid=order.get("order_id", ""),
        items=items,
        total=order.get("total", ""),
        cur=order.get("currency", "COP"),
        addr="{0}, {1}".format(
            shopify.delivery_address_line(order),
            geo.get("verified_city") or order.get("city", ""),
        ),
    )


def build_clarification_message() -> str:
    """Repregunta cuando el cliente respondio algo que no fue ni si ni no.

    Solo para respuestas ambiguas. Al que no contesto nada le corresponde
    `build_reminder_message`: disculparse por no entender a alguien que nunca
    escribio es confuso y queda mal.
    """
    return (
        "Perdon, no logramos entender tu respuesta. "
        "Para despachar tu pedido necesitamos un SI o un NO. "
        "Confirmas la compra y la direccion de entrega?"
    )


def build_reminder_message(order: dict[str, Any]) -> str:
    """Recordatorio para el cliente que no contesto.

    Deja a la vista por que insistimos: sin confirmacion no se despacha. Es
    la misma regla que protege al negocio de los envios fallidos, dicha de
    forma que el cliente la entienda.
    """
    return (
        "Hola {name}! Te escribimos de {marca} por tu pedido {oid}.\n"
        "Todavia no hemos recibido tu respuesta, y no despachamos ningun "
        "pedido sin que el cliente lo confirme.\n"
        "Sigues interesado? Respondes SI para confirmar o NO para cancelar."
    ).format(
        marca=settings.nombre_comercial,
        name=order.get("first_name") or order.get("customer_name", ""),
        oid=order.get("order_id", ""),
    )


def message_for_state(state: dict[str, Any]) -> str:
    """El mensaje que el Concierge enviaria AHORA para este pedido.

    Se reconstruye desde el estado en vez de guardarse: asi la bandeja y el
    panel muestran exactamente lo que saldria, sin una copia que se pueda
    desactualizar.

    Vive aqui y no en la interfaz porque lo consultan la bandeja de consola y
    el panel web. Duplicarlo fue justo lo que dejo la bandeja mostrando la
    repregunta a clientes que no habian escrito nada.
    """
    if int(state.get("confirm_attempt", 1)) <= 1:
        return build_confirmation_message(state.get("order") or {}, state.get("geo") or {})
    if state.get("reask_reason") == "silencio":
        return build_reminder_message(state.get("order") or {})
    return build_clarification_message()
