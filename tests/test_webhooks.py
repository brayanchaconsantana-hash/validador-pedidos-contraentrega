"""Webhooks de Shopify y WhatsApp.

Lo que se prueba: que nadie sin la firma correcta pueda meter un pedido al
sistema ni responder por un cliente, y que un reintento no se aplique dos veces.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from novamarket.runtime import WAITING_CUSTOMER, Clock, Orchestrator
from novamarket.tools import shopify
from novamarket.webhooks import create_app, extract_messages

SHOPIFY_SECRET = "secreto-de-prueba"
META_SECRET = "secreto-de-prueba"
VERIFY_TOKEN = "token-de-verificacion"
FIXED_NOW = datetime(2026, 9, 2, 12, 0, tzinfo=timezone.utc)

SHOPIFY_URL = "/webhooks/shopify/orders-create"
WHATSAPP_URL = "/webhooks/whatsapp"


# ---------------------------------------------------------------------------
# Vectores de valor conocido
#
# Calculados aparte, no con el codigo que se esta probando. Si alguien cambia
# el algoritmo (a hex en vez de base64, a SHA-1, a firmar el JSON reserializado
# en vez de los bytes crudos), estos dos valores dejan de coincidir.
# ---------------------------------------------------------------------------
VECTOR_BODY = b'{"id":"NM-1001"}'
VECTOR_SHOPIFY = "QzyzqIjcz1PPYiME8ZC9rGiamxFypVbuOqZum94NnLg="
VECTOR_META = "sha256=433cb3a888dccf53cf622304f190bdac689a9b1172a556ee3aa66e9bde0d9cb8"


def test_vector_conocido_de_shopify() -> None:
    from novamarket.webhooks import verify_shopify_signature

    assert verify_shopify_signature(VECTOR_BODY, VECTOR_SHOPIFY, SHOPIFY_SECRET)


def test_vector_conocido_de_meta() -> None:
    from novamarket.webhooks import verify_meta_signature

    assert verify_meta_signature(VECTOR_BODY, VECTOR_META, META_SECRET)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def sign_shopify(body: bytes, secret: str = SHOPIFY_SECRET) -> str:
    return base64.b64encode(
        hmac.new(secret.encode(), body, hashlib.sha256).digest()
    ).decode()


def sign_meta(body: bytes, secret: str = META_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def whatsapp_payload(message: dict) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": "PN-1"},
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


def text_message(body: str, phone: str = "573114567890", wamid: str = "wamid.1") -> dict:
    return {"id": wamid, "from": phone, "type": "text", "text": {"body": body}}


@pytest.fixture
def orch(tmp_path):
    orchestrator = Orchestrator(tmp_path / "webhooks.sqlite", clock=Clock(FIXED_NOW))
    yield orchestrator
    orchestrator.close()


@pytest.fixture
def client(orch):
    app = create_app(
        orch,
        shopify_secret=SHOPIFY_SECRET,
        whatsapp_app_secret=META_SECRET,
        whatsapp_verify_token=VERIFY_TOKEN,
    )
    with TestClient(app) as test_client:
        yield test_client


def post_order(client, order_id: str = "NM-1001", event_id: str = "evt-1", secret=SHOPIFY_SECRET):
    body = json.dumps(shopify.fetch_order(order_id)).encode()
    return client.post(
        SHOPIFY_URL,
        content=body,
        headers={
            "X-Shopify-Hmac-Sha256": sign_shopify(body, secret),
            "X-Shopify-Webhook-Id": event_id,
            "Content-Type": "application/json",
        },
    )


def post_whatsapp(client, payload: dict, secret: str = META_SECRET):
    body = json.dumps(payload).encode()
    return client.post(
        WHATSAPP_URL,
        content=body,
        headers={"X-Hub-Signature-256": sign_meta(body, secret), "Content-Type": "application/json"},
    )


# ---------------------------------------------------------------------------
# Shopify: quien puede meter un pedido
# ---------------------------------------------------------------------------
def test_firma_valida_arranca_el_pedido(client, orch) -> None:
    response = post_order(client)
    assert response.status_code == 200
    assert response.json()["esperando"] == WAITING_CUSTOMER
    assert len(orch.tracked()) == 1


def test_firma_invalida_no_arranca_nada(client, orch) -> None:
    response = post_order(client, secret="secreto-equivocado")
    assert response.status_code == 401
    assert orch.tracked() == []


def test_sin_cabecera_de_firma_no_arranca_nada(client, orch) -> None:
    body = json.dumps(shopify.fetch_order("NM-1001")).encode()
    response = client.post(SHOPIFY_URL, content=body)
    assert response.status_code == 401
    assert orch.tracked() == []


def test_cuerpo_alterado_invalida_la_firma(client, orch) -> None:
    """La firma es sobre los bytes crudos: un byte distinto y ya no cuadra."""
    body = json.dumps(shopify.fetch_order("NM-1001")).encode()
    firma = sign_shopify(body)
    alterado = body.replace(b'"total_price": "189900.00"', b'"total_price": "1.00"')
    assert alterado != body

    response = client.post(
        SHOPIFY_URL,
        content=alterado,
        headers={"X-Shopify-Hmac-Sha256": firma, "Content-Type": "application/json"},
    )
    assert response.status_code == 401
    assert orch.tracked() == []


def test_sin_secreto_configurado_falla_cerrado(orch) -> None:
    """Un secreto ausente no significa 'acepta todo'."""
    app = create_app(orch, shopify_secret="", whatsapp_app_secret="", whatsapp_verify_token="")
    with TestClient(app) as sin_secreto:
        body = json.dumps(shopify.fetch_order("NM-1001")).encode()
        response = sin_secreto.post(
            SHOPIFY_URL,
            content=body,
            headers={"X-Shopify-Hmac-Sha256": sign_shopify(body)},
        )
        assert response.status_code == 503
    assert orch.tracked() == []


def test_el_reintento_de_shopify_no_se_aplica_dos_veces(client, orch) -> None:
    primera = post_order(client, event_id="evt-repetido")
    segunda = post_order(client, event_id="evt-repetido")
    assert primera.json()["estado"] == "procesado"
    assert segunda.json()["estado"] == "duplicado"
    assert len(orch.tracked()) == 1


def test_json_invalido_se_rechaza(client) -> None:
    body = b"{esto no es json"
    response = client.post(
        SHOPIFY_URL,
        content=body,
        headers={"X-Shopify-Hmac-Sha256": sign_shopify(body)},
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# WhatsApp: handshake de registro
# ---------------------------------------------------------------------------
def test_el_handshake_devuelve_el_challenge(client) -> None:
    response = client.get(
        WHATSAPP_URL,
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "1234567890",
        },
    )
    assert response.status_code == 200
    assert response.text == "1234567890"


def test_el_handshake_rechaza_un_token_equivocado(client) -> None:
    response = client.get(
        WHATSAPP_URL,
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "token-falso",
            "hub.challenge": "1234567890",
        },
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# WhatsApp: mensajes entrantes
# ---------------------------------------------------------------------------
def test_un_mensaje_firmado_reanuda_el_pedido(client, orch) -> None:
    post_order(client)
    response = post_whatsapp(client, whatsapp_payload(text_message("Si, confirmo")))
    assert response.status_code == 200
    resultado = response.json()["resultados"][0]
    assert resultado["estado"] == "aplicado"
    assert resultado["dropi_order_id"].startswith("DROPI-")


def test_el_numero_sin_signo_mas_encuentra_su_pedido(client, orch) -> None:
    """Shopify guarda '+573114567890'; WhatsApp manda '573114567890'.

    Si los formatos no se normalizan, el mensaje no encuentra su pedido y el
    cliente queda esperando para siempre.
    """
    post_order(client)
    fila = orch.tracked()[0]
    assert fila.phone.startswith("+")

    response = post_whatsapp(client, whatsapp_payload(text_message("Si", phone="573114567890")))
    assert response.json()["resultados"][0]["estado"] == "aplicado"


def test_firma_invalida_no_responde_por_el_cliente(client, orch) -> None:
    post_order(client)
    body = json.dumps(whatsapp_payload(text_message("Si, confirmo"))).encode()
    response = client.post(
        WHATSAPP_URL,
        content=body,
        headers={"X-Hub-Signature-256": sign_meta(body, "secreto-equivocado")},
    )
    assert response.status_code == 401
    assert orch.snapshot(orch.tracked()[0].thread_id).waiting_for == WAITING_CUSTOMER


def test_el_reintento_de_meta_no_confirma_dos_veces(client) -> None:
    post_order(client)
    payload = whatsapp_payload(text_message("Si, confirmo", wamid="wamid.repetido"))
    primera = post_whatsapp(client, payload)
    segunda = post_whatsapp(client, payload)
    assert primera.json()["resultados"][0]["estado"] == "aplicado"
    assert segunda.json()["resultados"][0]["estado"] == "duplicado"


def test_un_mensaje_sin_pedido_en_espera_no_rompe_nada(client) -> None:
    response = post_whatsapp(client, whatsapp_payload(text_message("hola", phone="573999999999")))
    assert response.status_code == 200
    assert response.json()["resultados"][0]["estado"] == "sin_pedido_en_espera"


def test_un_rechazo_por_whatsapp_detiene_el_pedido(client, orch) -> None:
    post_order(client, order_id="NM-1004", event_id="evt-1004")
    post_whatsapp(
        client,
        whatsapp_payload(text_message("No, yo no pedi eso", phone="573159990001")),
    )
    fila = orch.tracked()[0]
    assert orch.snapshot(fila.thread_id).halt_reason == "CLIENTE_RECHAZO"


# ---------------------------------------------------------------------------
# Lectura del payload
# ---------------------------------------------------------------------------
def test_los_acuses_de_entrega_no_son_respuestas() -> None:
    """Meta manda los 'delivered' y 'read' por el mismo webhook."""
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "statuses": [
                                {"id": "wamid.9", "status": "delivered", "recipient_id": "5731145"}
                            ],
                        },
                    }
                ]
            }
        ],
    }
    assert extract_messages(payload) == []


def test_un_acuse_de_entrega_no_reanuda_el_pedido(client, orch) -> None:
    post_order(client)
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "statuses": [{"id": "wamid.9", "status": "read"}],
                        },
                    }
                ]
            }
        ],
    }
    assert post_whatsapp(client, payload).json()["recibidos"] == 0
    assert orch.snapshot(orch.tracked()[0].thread_id).waiting_for == WAITING_CUSTOMER


def test_el_boton_de_una_plantilla_se_lee_como_texto() -> None:
    """Los Quick Reply de una plantilla llegan como type='button'."""
    message = {
        "id": "wamid.2",
        "from": "573114567890",
        "type": "button",
        "button": {"payload": "CONFIRMAR", "text": "Si, confirmo"},
    }
    leido = extract_messages(whatsapp_payload(message))
    assert leido[0].text == "Si, confirmo"


def test_el_boton_interactivo_se_lee_como_texto() -> None:
    message = {
        "id": "wamid.3",
        "from": "573114567890",
        "type": "interactive",
        "interactive": {
            "type": "button_reply",
            "button_reply": {"id": "btn-si", "title": "Si, confirmo"},
        },
    }
    leido = extract_messages(whatsapp_payload(message))
    assert leido[0].text == "Si, confirmo"


def test_el_boton_confirma_el_pedido_de_punta_a_punta(client) -> None:
    post_order(client)
    message = {
        "id": "wamid.boton",
        "from": "573114567890",
        "type": "button",
        "button": {"payload": "CONFIRMAR", "text": "Si, confirmo"},
    }
    resultado = post_whatsapp(client, whatsapp_payload(message)).json()["resultados"][0]
    assert resultado["dropi_order_id"].startswith("DROPI-")


def test_un_audio_no_es_una_confirmacion(client, orch) -> None:
    """El cliente esta ahi, pero no dijo que si: se repregunta.

    Y la bitacora tiene que decir QUE llego. Para quien revise el caso no es
    lo mismo un cliente que se quedo callado que uno que mando una nota de voz.
    """
    post_order(client)
    message = {
        "id": "wamid.audio",
        "from": "573114567890",
        "type": "audio",
        "audio": {"id": "media-1"},
    }
    resultado = post_whatsapp(client, whatsapp_payload(message)).json()["resultados"][0]
    assert resultado["dropi_order_id"] is None
    assert resultado["esperando"] == WAITING_CUSTOMER

    estado = orch.snapshot(orch.tracked()[0].thread_id)
    bitacora = " ".join(entrada["detail"] for entrada in estado.state["audit"])
    assert "audio" in bitacora


def test_un_mensaje_sin_tipo_se_ignora() -> None:
    """Sin `type` no hay forma de saber que es: no se trata como respuesta."""
    payload = whatsapp_payload({"id": "wamid.raro", "from": "573114567890"})
    assert extract_messages(payload) == []


# ---------------------------------------------------------------------------
# Salud
# ---------------------------------------------------------------------------
def test_health_reporta_si_hay_secretos(client) -> None:
    cuerpo = client.get("/health").json()
    assert cuerpo["status"] == "ok"
    assert cuerpo["firma_shopify"] is True
    assert cuerpo["firma_whatsapp"] is True
    assert cuerpo["sync_pendiente"] == 0


# ---------------------------------------------------------------------------
# Barrido de vencimientos dentro del servidor
# ---------------------------------------------------------------------------
def build_client(orch, sweep_interval: float):
    return TestClient(
        create_app(
            orch,
            shopify_secret=SHOPIFY_SECRET,
            whatsapp_app_secret=META_SECRET,
            whatsapp_verify_token=VERIFY_TOKEN,
            sweep_interval=sweep_interval,
        )
    )


def test_el_barrido_respeta_el_plazo(orch) -> None:
    with build_client(orch, 0) as client:
        post_order(client, order_id="NM-1005", event_id="evt-1005")
        assert client.app.state.sweep_once() == []

        orch.clock.advance(hours=25)
        vencidos = client.app.state.sweep_once()
        assert len(vencidos) == 1
        assert vencidos[0].state["confirm_attempt"] == 2  # reescribio al cliente


def test_el_barrido_periodico_corre_sin_que_nadie_lo_llame(orch) -> None:
    """Por esto el barrido vive dentro del servidor y no en un cron aparte:
    dos procesos escribiendo el mismo SQLite se pisan.

    Se comprueba el EFECTO del barrido —que le reescribio al cliente— y no que
    exista un instante con el pedido vencido y aun sin barrer. Con un
    intervalo de 0,05 s esa ventana dura microsegundos: la version anterior
    afirmaba `find_expired(...)` justo despues de adelantar el reloj, y fallaba
    de vez en cuando cuando el barrido llegaba primero. Es decir, fallaba
    cuando el sistema hacia bien su trabajo.

    Una prueba no puede competir contra aquello que prueba.
    """
    with build_client(orch, 0.05) as client:
        thread_id = post_order(client, order_id="NM-1005", event_id="evt-1005").json()[
            "thread_id"
        ]
        # Antes de adelantar el reloj no hay carrera: el barrido no tiene nada
        # que vencer, asi que esta comprobacion previa es estable.
        assert orch.snapshot(thread_id).state["confirm_attempt"] == 1

        orch.clock.advance(hours=25)

        limite = time.time() + 10
        while time.time() < limite:
            if orch.snapshot(thread_id).state.get("confirm_attempt") == 2:
                break
            time.sleep(0.05)

        assert (
            orch.snapshot(thread_id).state["confirm_attempt"] == 2
        ), "el barrido nunca corrio: nadie le reescribio al cliente"


def test_health_reporta_el_intervalo_del_barrido(orch) -> None:
    with build_client(orch, 0) as client:
        assert client.get("/health").json()["barrido_cada_seg"] == 0
