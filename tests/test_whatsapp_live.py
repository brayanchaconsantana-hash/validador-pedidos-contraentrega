"""Cliente real de WhatsApp (Cloud API de Meta)."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from novamarket import config
from novamarket.tools import whatsapp as wa
from novamarket.tools.base import ExternalApiError


@pytest.fixture
def live(monkeypatch):
    def _set(**overrides):
        campos = {
            "live_integrations": frozenset({"whatsapp"}),
            "whatsapp_token": "TOKEN-SECRETO",
            "whatsapp_phone_number_id": "123456",
        }
        campos.update(overrides)
        nuevo = replace(config.settings, **campos)
        for modulo in (config, wa):
            monkeypatch.setattr(modulo, "settings", nuevo, raising=False)
        return nuevo

    return _set


def ok(url, payload=None):
    return httpx.Response(
        200,
        json=payload or {"messages": [{"id": "wamid.ABC"}]},
        request=httpx.Request("POST", url),
    )


# ---------------------------------------------------------------------------
# Formato del telefono
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("escrito", "esperado"),
    [
        ("+573114567890", "573114567890"),
        ("+57 311 456 7890", "573114567890"),
        ("3114567890", "573114567890"),
    ],
)
def test_el_telefono_va_solo_en_digitos(live, escrito, esperado) -> None:
    """La Cloud API rechaza el '+' y los espacios."""
    live()
    assert wa.build_payload(escrito, "hola")["to"] == esperado


# ---------------------------------------------------------------------------
# Texto libre vs plantilla
# ---------------------------------------------------------------------------
def test_sin_plantilla_manda_texto_libre(live) -> None:
    live(whatsapp_template="")
    cuerpo = wa.build_payload("+573114567890", "hola")
    assert cuerpo["type"] == "text"
    assert cuerpo["text"]["body"] == "hola"


def test_con_plantilla_manda_plantilla(live) -> None:
    """Iniciar una conversacion exige plantilla aprobada por Meta."""
    live(whatsapp_template="confirmacion_pedido", whatsapp_template_language="es")
    cuerpo = wa.build_payload("+573114567890", "Hola Laura, confirmas?")

    assert cuerpo["type"] == "template"
    assert cuerpo["template"]["name"] == "confirmacion_pedido"
    assert cuerpo["template"]["language"]["code"] == "es"
    parametros = cuerpo["template"]["components"][0]["parameters"]
    assert parametros[0]["text"] == "Hola Laura, confirmas?"


# ---------------------------------------------------------------------------
# Envio
# ---------------------------------------------------------------------------
def test_envia_a_la_url_correcta_con_el_token(live, monkeypatch) -> None:
    live(whatsapp_api_version="v21.0")
    capturado: dict = {}

    def _post(url, json=None, headers=None, timeout=None):
        capturado.update({"url": url, "json": json, "headers": headers})
        return ok(url)

    monkeypatch.setattr(httpx, "post", _post)
    respuesta = wa.send_message("+573114567890", "hola")

    assert capturado["url"] == "https://graph.facebook.com/v21.0/123456/messages"
    assert capturado["headers"]["Authorization"] == "Bearer TOKEN-SECRETO"
    assert respuesta["messages"][0]["id"] == "wamid.ABC"


def test_sin_credenciales_escala_en_vez_de_fingir(live) -> None:
    live(whatsapp_token="", whatsapp_phone_number_id="")
    with pytest.raises(ExternalApiError, match="WHATSAPP_TOKEN"):
        wa.send_message("+573114567890", "hola")


def test_el_error_de_meta_llega_explicado(live, monkeypatch) -> None:
    """Sin el motivo, un 400 de Meta es imposible de diagnosticar."""

    def _post(url, json=None, headers=None, timeout=None):
        return httpx.Response(
            400,
            json={"error": {"message": "Template name does not exist in es"}},
            request=httpx.Request("POST", url),
        )

    live()
    monkeypatch.setattr(httpx, "post", _post)
    with pytest.raises(ExternalApiError) as error:
        wa.send_message("+573114567890", "hola")
    assert "Template name does not exist" in error.value.detail


def test_el_token_nunca_aparece_en_el_error(live, monkeypatch) -> None:
    def _post(url, json=None, headers=None, timeout=None):
        raise httpx.ConnectTimeout("fallo con Bearer TOKEN-SECRETO")

    live()
    monkeypatch.setattr(httpx, "post", _post)
    with pytest.raises(ExternalApiError) as error:
        wa.send_message("+573114567890", "hola")
    assert "TOKEN-SECRETO" not in str(error.value)


def test_un_fallo_de_envio_no_se_reintenta(live, monkeypatch) -> None:
    """Un reintento le llegaria dos veces al cliente."""
    llamadas = {"n": 0}

    def _post(url, json=None, headers=None, timeout=None):
        llamadas["n"] += 1
        return httpx.Response(500, json={}, request=httpx.Request("POST", url))

    live()
    monkeypatch.setattr(httpx, "post", _post)
    with pytest.raises(ExternalApiError):
        wa.send_message("+573114567890", "hola")
    assert llamadas["n"] == 1


# ---------------------------------------------------------------------------
# Sin modo live, nada sale a la red
# ---------------------------------------------------------------------------
def test_en_modo_mock_no_sale_a_la_red(monkeypatch) -> None:
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: pytest.fail("no deberia llamar a Meta")
    )
    assert wa.send_message("+573114567890", "hola")["status"] == "sent"
