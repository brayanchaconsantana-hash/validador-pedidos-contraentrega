"""El segundo mensaje depende de por que se vuelve a escribir.

No es lo mismo que el cliente conteste algo confuso a que no conteste nada.
Antes las dos situaciones mandaban el mismo texto, asi que a quien nunca
escribio le llegaba "Perdon, no logramos entender tu respuesta": una disculpa
por algo que el cliente no hizo. Con dinero de por medio y un cliente que
quiza ni recuerda la compra, ese mensaje resta ventas.
"""

from __future__ import annotations

import pytest
from factories import make_order, verified_geo

from novamarket.agents import concierge
from novamarket.agents.concierge import await_reply, send_confirmation
from novamarket.state import TIMEOUT_SENTINEL
from novamarket.tools import whatsapp


@pytest.fixture
def sent(monkeypatch):
    box: list[tuple[str, str]] = []
    monkeypatch.setattr(
        whatsapp, "send_message", lambda phone, text: box.append((phone, text)) or {"status": "sent"}
    )
    return box


@pytest.fixture
def waiting(monkeypatch):
    def _install(reply):
        monkeypatch.setattr(concierge, "interrupt", lambda payload: reply)

    return _install


def base(**overrides):
    state = {"order": make_order(), "geo": verified_geo()}
    state.update(overrides)
    return state


# ---------------------------------------------------------------------------
# Los textos
# ---------------------------------------------------------------------------
def test_el_recordatorio_no_se_disculpa_por_nada() -> None:
    texto = whatsapp.build_reminder_message({"first_name": "Laura", "order_id": "NM-1001"})
    assert "no logramos entender" not in texto, "el cliente no escribio nada"
    assert "Laura" in texto and "NM-1001" in texto
    assert "SI" in texto and "NO" in texto, "tiene que seguir pidiendo un si o un no"


def test_el_recordatorio_explica_por_que_insistimos() -> None:
    """Sin confirmacion no se despacha: que el cliente sepa que depende de el."""
    assert "confirm" in whatsapp.build_reminder_message(
        {"first_name": "Ana", "order_id": "X"}
    ).lower()


def test_la_repregunta_por_ambiguedad_si_se_disculpa() -> None:
    assert "no logramos entender" in whatsapp.build_clarification_message()


def test_los_dos_mensajes_son_distintos() -> None:
    uno = whatsapp.build_reminder_message({"first_name": "A", "order_id": "1"})
    assert uno != whatsapp.build_clarification_message()


# ---------------------------------------------------------------------------
# Que el motivo viaje del que espera al que envia
# ---------------------------------------------------------------------------
def test_el_vencimiento_marca_silencio(waiting) -> None:
    waiting(TIMEOUT_SENTINEL)
    assert await_reply(base(confirm_attempt=1))["reask_reason"] == "silencio"


def test_una_respuesta_confusa_marca_ambiguo(waiting) -> None:
    waiting("mmm no se, dejame pensarlo")
    assert await_reply(base(confirm_attempt=1))["reask_reason"] == "ambiguo"


# ---------------------------------------------------------------------------
# Que salga el mensaje correcto
# ---------------------------------------------------------------------------
def test_al_que_no_contesta_le_llega_el_recordatorio(sent) -> None:
    send_confirmation(base(confirm_attempt=1, reask_reason="silencio"))
    assert "no logramos entender" not in sent[0][1]
    assert "Todavia no hemos recibido tu respuesta" in sent[0][1]


def test_al_que_contesta_confuso_le_llega_la_repregunta(sent) -> None:
    send_confirmation(base(confirm_attempt=1, reask_reason="ambiguo"))
    assert "no logramos entender" in sent[0][1]


def test_el_primer_mensaje_siempre_es_el_de_confirmacion(sent) -> None:
    """Aunque venga con motivo puesto, el intento 0 lleva el pedido completo."""
    send_confirmation(base(confirm_attempt=0, reask_reason="silencio"))
    assert "Queremos confirmar tu pedido" in sent[0][1]


def test_el_motivo_se_limpia_al_enviar(sent) -> None:
    """Si quedara pegado, el tercer mensaje saldria por el motivo del segundo."""
    assert send_confirmation(base(confirm_attempt=1, reask_reason="silencio"))["reask_reason"] == ""


# ---------------------------------------------------------------------------
# Camino completo: vencer y volver a escribir
# ---------------------------------------------------------------------------
def test_de_punta_a_punta_el_silencio_produce_recordatorio(waiting, sent) -> None:
    waiting(TIMEOUT_SENTINEL)
    tras_esperar = await_reply(base(confirm_attempt=1))
    assert tras_esperar["retry_contact"] is True

    send_confirmation(base(confirm_attempt=1, reask_reason=tras_esperar["reask_reason"]))

    assert "Todavia no hemos recibido tu respuesta" in sent[0][1]
