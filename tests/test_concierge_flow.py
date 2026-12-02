"""Compuerta #2, nodo por nodo.

El Concierge son dos nodos porque el cliente tarda horas en contestar:
`concierge_send` tiene el efecto secundario y `concierge_await` solo espera.
Aqui se prueban por separado, con el `interrupt()` sustituido.
"""

from __future__ import annotations

import pytest
from factories import make_order, verified_geo

from novamarket.agents import concierge
from novamarket.agents.concierge import await_reply, send_confirmation
from novamarket.config import settings
from novamarket.state import TIMEOUT_SENTINEL, HaltReason, HumanRequestKind, WaitKind
from novamarket.tools import whatsapp
from novamarket.tools.base import ExternalApiError


@pytest.fixture
def sent(monkeypatch):
    """Captura los mensajes enviados; opcionalmente hace fallar el envio."""
    box: list[tuple[str, str]] = []

    def _send(phone: str, text: str):
        box.append((phone, text))
        return {"status": "sent"}

    monkeypatch.setattr(whatsapp, "send_message", _send)
    return box


@pytest.fixture
def waiting(monkeypatch):
    """Sustituye `interrupt()` y devuelve el payload con que fue llamado."""
    captured: dict = {}

    def _install(reply):
        def _interrupt(payload):
            captured.clear()
            captured.update(payload)
            return reply

        monkeypatch.setattr(concierge, "interrupt", _interrupt)
        return captured

    return _install


def base(**overrides):
    state = {"order": make_order(), "geo": verified_geo()}
    state.update(overrides)
    return state


# ---------------------------------------------------------------------------
# Nodo 1: enviar
# ---------------------------------------------------------------------------
def test_el_primer_mensaje_lleva_la_direccion_que_escribio_el_cliente(sent) -> None:
    """Tiene que reconocer su propia direccion, y es la que recibe el domiciliario.

    Antes se mostraba la version normalizada de Google. Con datos reales se
    la vio recortar "Calle 36 # 27-14" a "Cl 36 #27": el cliente no la
    reconoce y confirmaria una direccion que no se puede entregar.
    """
    orden = make_order(address_extra="Apto 502")
    result = send_confirmation(base(order=orden))
    phone, text = sent[0]
    assert phone == orden["phone"]
    assert orden["address"] in text
    assert "Apto 502" in text, "el complemento tambien tiene que llegar"
    assert result["confirm_attempt"] == 1


def test_el_mensaje_nombra_la_ciudad_que_verifico_google(sent) -> None:
    send_confirmation(base())
    assert verified_geo()["verified_city"] in sent[0][1]


def test_el_segundo_mensaje_es_la_repregunta(sent) -> None:
    send_confirmation(base(confirm_attempt=1))
    assert "SI o un NO" in sent[0][1]


def test_falla_de_envio_escala(monkeypatch) -> None:
    def _boom(*_a, **_k):
        raise ExternalApiError("WhatsApp", "HTTP 503")

    monkeypatch.setattr(whatsapp, "send_message", _boom)
    result = send_confirmation(base())
    assert result["human_request"]["kind"] == HumanRequestKind.API_FAILURE.value
    assert result["resume_to"] == "concierge_send"


# ---------------------------------------------------------------------------
# Nodo 2: esperar y clasificar
# ---------------------------------------------------------------------------
def test_la_pausa_dice_a_quien_y_por_cuanto_se_espera(waiting) -> None:
    payload = waiting("Si, confirmo")
    await_reply(base(confirm_attempt=1))
    assert payload["kind"] == WaitKind.CUSTOMER_REPLY.value
    assert payload["phone"] == make_order()["phone"]
    assert payload["attempt"] == 1
    assert payload["timeout_hours"] == settings.customer_reply_timeout_hours


def test_si_explicito_confirma(waiting) -> None:
    waiting("Si, confirmo")
    result = await_reply(base(confirm_attempt=1))
    assert result["customer_confirmed"] is True
    assert result["contact"]["confirmed_by"] == "CLIENTE"
    assert result["contact"]["attempts"] == 1


def test_rechazo_detiene(waiting) -> None:
    waiting("No, yo no confirmo nada, jamas pedi eso")
    result = await_reply(base(confirm_attempt=1))
    assert result["halted"] is True
    assert result["halt_reason"] == HaltReason.CUSTOMER_DECLINED.value
    assert result.get("customer_confirmed") is not True


def test_ambiguo_con_intentos_restantes_reintenta(waiting) -> None:
    waiting("mmm dejame ver")
    result = await_reply(base(confirm_attempt=1))
    assert result["retry_contact"] is True
    assert result.get("customer_confirmed") is not True
    assert result.get("halted") is not True


def test_ambiguo_agotados_los_intentos_escala(waiting) -> None:
    """Tras agotar los intentos decide una persona, no el agente."""
    waiting("es que no se, tal vez manana")
    result = await_reply(base(confirm_attempt=settings.max_confirm_attempts))
    assert result.get("customer_confirmed") is not True
    assert result.get("halted") is not True
    assert result["human_request"]["kind"] == HumanRequestKind.LOGIC_EXCEPTION.value
    # Si el humano aprueba, va derecho a Dropi: no tiene sentido reescribirle.
    assert result["resume_to"] == "push_to_dropi"


# ---------------------------------------------------------------------------
# Vencimiento de la espera
# ---------------------------------------------------------------------------
def test_primer_vencimiento_reintenta(waiting) -> None:
    waiting(TIMEOUT_SENTINEL)
    result = await_reply(base(confirm_attempt=1))
    assert result["retry_contact"] is True
    assert result["silent_replies"] == 1


def test_silencio_en_todos_los_intentos_detiene(waiting) -> None:
    """El silencio no es consentimiento."""
    waiting(TIMEOUT_SENTINEL)
    result = await_reply(
        base(confirm_attempt=settings.max_confirm_attempts, silent_replies=1)
    )
    assert result["halted"] is True
    assert result["halt_reason"] == HaltReason.CUSTOMER_NO_RESPONSE.value
    assert result.get("customer_confirmed") is not True


def test_silencio_y_luego_ambiguo_escala_en_vez_de_detener(waiting) -> None:
    """No es lo mismo un cliente mudo que uno que contesta cosas raras."""
    waiting("mmm")
    result = await_reply(
        base(confirm_attempt=settings.max_confirm_attempts, silent_replies=1)
    )
    assert result.get("halted") is not True
    assert result["human_request"]["kind"] == HumanRequestKind.LOGIC_EXCEPTION.value


def test_un_none_se_trata_como_silencio(waiting) -> None:
    """Si el resume llega vacio, jamas se interpreta como confirmacion."""
    waiting(None)
    result = await_reply(base(confirm_attempt=settings.max_confirm_attempts, silent_replies=1))
    assert result.get("customer_confirmed") is not True
    assert result["halt_reason"] == HaltReason.CUSTOMER_NO_RESPONSE.value
