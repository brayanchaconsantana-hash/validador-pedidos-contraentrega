"""El grafo completo sobre los 8 escenarios, a traves del runtime real."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from novamarket import simulator
from novamarket.runtime import WAITING_CUSTOMER, WAITING_HUMAN, Clock, Orchestrator, Outcome
from novamarket.state import HaltReason, OrderStatus
from novamarket.tools import shopify

FIXED_NOW = datetime(2026, 9, 2, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def orch(tmp_path):
    """Un orquestador con base de datos propia y reloj controlable."""
    orchestrator = Orchestrator(tmp_path / "flow.sqlite", clock=Clock(FIXED_NOW))
    yield orchestrator
    orchestrator.close()


def run(orch: Orchestrator, order_id: str, human_answers: list[str] | None = None) -> Outcome:
    """Corre el pedido simulando al cliente y el paso del tiempo."""
    return simulator.process(orch, shopify.fetch_order(order_id), human_answers)


# --- Camino feliz ----------------------------------------------------------
def test_pedido_valido_llega_a_dropi(orch) -> None:
    outcome = run(orch, "NM-1001")
    assert outcome.status == OrderStatus.SENT_TO_DROPI.value
    assert outcome.reached_dropi


# --- Cortes por direccion --------------------------------------------------
@pytest.mark.parametrize(
    ("order_id", "reason"),
    [
        ("NM-1002", HaltReason.ADDRESS_NOT_FOUND),
        ("NM-1003", HaltReason.ADDRESS_IMPRECISE),
        ("NM-1008", HaltReason.ADDRESS_CITY_MISMATCH),
    ],
)
def test_direcciones_invalidas_se_detienen(orch, order_id: str, reason: HaltReason) -> None:
    outcome = run(orch, order_id)
    assert outcome.state["halted"] is True
    assert outcome.halt_reason == reason.value
    assert not outcome.reached_dropi


def test_direccion_invalida_ni_siquiera_escribe_al_cliente(orch) -> None:
    """No se molesta al cliente por un pedido que ya esta muerto."""
    outcome = run(orch, "NM-1002")
    assert "contact" not in outcome.state
    assert not any(e["agent"] == "CONCIERGE" for e in outcome.state["audit"])


# --- Cortes por el cliente -------------------------------------------------
def test_rechazo_explicito_no_se_despacha(orch) -> None:
    outcome = run(orch, "NM-1004")
    assert outcome.halt_reason == HaltReason.CUSTOMER_DECLINED.value
    assert not outcome.reached_dropi


def test_cliente_mudo_no_se_despacha(orch) -> None:
    """NM-1005 nunca contesta: vence la ventana las dos veces."""
    outcome = run(orch, "NM-1005")
    assert outcome.halt_reason == HaltReason.CUSTOMER_NO_RESPONSE.value
    assert outcome.state["silent_replies"] == 2
    assert not outcome.reached_dropi


# --- Human-in-the-Loop -----------------------------------------------------
def test_dato_faltante_deja_el_pedido_esperando_a_una_persona(orch) -> None:
    outcome = run(orch, "NM-1006")
    assert outcome.waiting_for == WAITING_HUMAN
    assert not outcome.reached_dropi


def test_dato_aportado_por_el_humano_reanuda_el_flujo(orch) -> None:
    outcome = run(orch, "NM-1006", human_answers=["+573998887766"])
    assert outcome.status == OrderStatus.SENT_TO_DROPI.value
    assert outcome.state["order"]["phone"] == "+573998887766"


def test_api_caida_pausa_sin_asumir_nada(orch) -> None:
    outcome = run(orch, "NM-1007")
    assert outcome.waiting_for == WAITING_HUMAN
    assert outcome.state.get("address_verified") is not True
    assert not outcome.reached_dropi


def test_el_humano_puede_detener_el_pedido(orch) -> None:
    outcome = run(orch, "NM-1007", human_answers=["detener"])
    assert outcome.halt_reason == HaltReason.HUMAN_ABORTED.value


def test_reintentar_vuelve_a_ejecutar_el_nodo_que_fallo(orch) -> None:
    """La API sigue caida, asi que el grafo vuelve a pedir una decision."""
    outcome = run(orch, "NM-1007", human_answers=["reintentar"])
    assert outcome.waiting_for == WAITING_HUMAN
    assert not outcome.reached_dropi


def test_el_escalamiento_dice_quien_y_por_que(orch) -> None:
    request = run(orch, "NM-1007").request
    assert request["agent"] == "VERIFICACION"
    assert request["options"] == ["reintentar", "detener"]
    assert "500" in request["context"]["error"]


# --- La pausa por el cliente -----------------------------------------------
def test_arrancar_un_pedido_no_bloquea(orch) -> None:
    """`start_order` devuelve el control apenas se envia el WhatsApp."""
    outcome = orch.start_order(shopify.fetch_order("NM-1001"))
    assert outcome.waiting_for == WAITING_CUSTOMER
    assert outcome.request["kind"] == "ESPERANDO_RESPUESTA_CLIENTE"
    assert outcome.request["phone"] == "+573114567890"
    assert not outcome.reached_dropi


# --- Invariante global -----------------------------------------------------
@pytest.mark.parametrize("raw", shopify.list_orders(), ids=lambda r: r["id"])
def test_invariante_cero_ventas_ficticias(orch, raw: dict) -> None:
    """Ningun pedido llega a Dropi sin las dos compuertas.

    Se corre sin respuestas humanas: lo que se despache aqui se despacho solo.
    """
    outcome = run(orch, raw["id"])
    if outcome.reached_dropi:
        assert outcome.state["address_verified"] is True
        assert outcome.state["customer_confirmed"] is True
        assert outcome.state["contact"]["verdict"] == "CONFIRMADO"


# --- Revision humana de la direccion ---------------------------------------
def test_partial_match_para_el_pedido_y_pide_revision(orch) -> None:
    """NM-1009: precision maxima y ciudad correcta, pero Google dudo."""
    outcome = run(orch, "NM-1009")
    assert outcome.waiting_for == WAITING_HUMAN
    assert not outcome.reached_dropi
    assert outcome.request["approve_action"] == "ACEPTAR_DIRECCION"
    # El escalamiento tiene que dejarle ver a la persona ambas versiones.
    assert "Torre 2 Apto 301" in outcome.request["context"]["escrita_por_el_cliente"]
    assert outcome.request["context"]["precision"] == "ROOFTOP"


def test_aprobar_la_direccion_no_da_por_confirmado_al_cliente(orch) -> None:
    """La trampa que hace falta blindar.

    Un "aprobar" abre UNA compuerta, la que declare el escalamiento. Si
    aprobar una direccion tambien confirmara la compra, se despacharia
    mercancia sin que el cliente haya dicho nada.
    """
    inicial = orch.start_order(shopify.fetch_order("NM-1009"))
    tras_aprobar = orch.resolve_human(inicial.thread_id, "aprobar")

    assert tras_aprobar.state["address_verified"] is True
    assert tras_aprobar.state.get("customer_confirmed") is not True
    assert not tras_aprobar.reached_dropi
    # Y sigue el flujo normal: ahora se le escribe al cliente.
    assert tras_aprobar.waiting_for == WAITING_CUSTOMER


def test_aprobada_la_direccion_el_pedido_completa_su_curso(orch) -> None:
    outcome = run(orch, "NM-1009", human_answers=["aprobar"])
    assert outcome.status == OrderStatus.SENT_TO_DROPI.value
    assert outcome.state["contact"]["confirmed_by"] == "CLIENTE"


def test_si_el_humano_no_aprueba_la_direccion_se_detiene(orch) -> None:
    outcome = run(orch, "NM-1009", human_answers=["detener"])
    assert outcome.halt_reason == HaltReason.HUMAN_ABORTED.value
    assert not outcome.reached_dropi


def test_solo_un_pedido_se_despacha_sin_intervencion_humana(orch) -> None:
    despachados = [r["id"] for r in shopify.list_orders() if run(orch, r["id"]).reached_dropi]
    assert despachados == ["NM-1001"]
