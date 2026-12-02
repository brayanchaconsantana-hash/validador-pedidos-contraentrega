"""Escritura de vuelta a Shopify.

El sistema decide; esto deja el rastro en la tienda. La regla que gobierna
todo el modulo: el rastro es contabilidad, no parte de la decision. Si la
Admin API esta caida, el pedido NO se invalida ni se queda esperando a un
humano; el fallo se guarda y se reintenta.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from novamarket import simulator
from novamarket.mocks import shopify_admin
from novamarket.runtime import Clock, Orchestrator
from novamarket.config import settings
from novamarket.tools import shopify

MARCA = shopify._slug_tag(settings.nombre_comercial)

FIXED_NOW = datetime(2026, 9, 2, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def orch(tmp_path):
    orchestrator = Orchestrator(tmp_path / "writeback.sqlite", clock=Clock(FIXED_NOW))
    yield orchestrator
    orchestrator.close()


def run(orch: Orchestrator, order_id: str, human_answers: list[str] | None = None):
    return simulator.process(orch, shopify.fetch_order(order_id), human_answers)


def tienda(order_id: str) -> dict:
    return shopify_admin.WRITEBACK_LOG[order_id]


# ---------------------------------------------------------------------------
# Qué queda escrito
# ---------------------------------------------------------------------------
def test_un_pedido_despachado_queda_marcado_como_verificado(orch) -> None:
    outcome = run(orch, "NM-1001")
    registro = tienda("NM-1001")
    assert MARCA + "-verificado" in registro["tags"]
    assert outcome.dropi_order_id.lower() in registro["tags"]
    assert outcome.dropi_order_id in registro["notes"][0]


def test_la_etiqueta_de_dropi_no_duplica_el_prefijo(orch) -> None:
    decision = shopify.Decision(order_id="NM-1", approved=True, dropi_order_id="DROPI-ABC123")
    assert "dropi-abc123" in shopify.decision_tags(decision)
    assert "dropi-dropi-abc123" not in shopify.decision_tags(decision)


def test_un_pedido_detenido_queda_marcado_con_su_motivo(orch) -> None:
    run(orch, "NM-1002")
    registro = tienda("NM-1002")
    assert MARCA + "-detenido" in registro["tags"]
    assert MARCA + "-direccion-inexistente" in registro["tags"]
    assert "DIRECCION_INEXISTENTE" in registro["notes"][0]


def test_la_nota_explica_por_que_se_detuvo(orch) -> None:
    """Quien abra el pedido en Shopify tiene que entender que paso."""
    run(orch, "NM-1008")
    nota = tienda("NM-1008")["notes"][0]
    assert "Medellin" in nota and "Bogota" in nota


@pytest.mark.parametrize("order_id", ["NM-1002", "NM-1003", "NM-1004", "NM-1005", "NM-1008"])
def test_todo_pedido_cerrado_deja_rastro(orch, order_id: str) -> None:
    run(orch, order_id)
    assert order_id in shopify_admin.WRITEBACK_LOG


def test_un_pedido_en_curso_no_deja_rastro_todavia(orch) -> None:
    """NM-1007 queda esperando a un humano: no se ha decidido nada."""
    run(orch, "NM-1007")
    assert "NM-1007" not in shopify_admin.WRITEBACK_LOG


# ---------------------------------------------------------------------------
# Cancelar es opt-in
# ---------------------------------------------------------------------------
def test_por_defecto_no_cancela_nada(orch) -> None:
    """Etiquetar es reversible; cancelar no. La decision es de una persona."""
    run(orch, "NM-1002")
    assert tienda("NM-1002")["cancelled"] is False


def test_con_la_cancelacion_activa_si_cancela(orch, monkeypatch) -> None:
    monkeypatch.setattr(shopify, "settings", replace(shopify.settings, cancel_halted_orders=True))
    run(orch, "NM-1002")
    registro = tienda("NM-1002")
    assert registro["cancelled"] is True
    assert registro["cancel_reason"] == "DIRECCION_INEXISTENTE"


def test_un_pedido_aprobado_nunca_se_cancela(orch, monkeypatch) -> None:
    monkeypatch.setattr(shopify, "settings", replace(shopify.settings, cancel_halted_orders=True))
    run(orch, "NM-1001")
    assert tienda("NM-1001")["cancelled"] is False


# ---------------------------------------------------------------------------
# Cuando la Admin API falla
# ---------------------------------------------------------------------------
def test_un_fallo_de_shopify_no_invalida_la_decision(orch) -> None:
    shopify_admin.MOCK_WRITEBACK_FAILURES["NM-1001"] = "HTTP 503 Service Unavailable"
    outcome = run(orch, "NM-1001")

    assert outcome.reached_dropi, "el pedido se despacho igual"
    assert outcome.shopify_sync == {"ok": False, "error": "HTTP 503 Service Unavailable"}
    assert outcome.waiting_for is None, "no se escala a un humano por contabilidad"


def test_el_fallo_queda_registrado_para_reintentar(orch) -> None:
    shopify_admin.MOCK_WRITEBACK_FAILURES["NM-1002"] = "HTTP 503"
    run(orch, "NM-1002")

    pendientes = orch.pending_sync()
    assert len(pendientes) == 1
    assert pendientes[0]["order_id"] == "NM-1002"
    assert pendientes[0]["attempts"] == 1


def test_el_reintento_escribe_lo_que_habia_quedado_pendiente(orch) -> None:
    shopify_admin.MOCK_WRITEBACK_FAILURES["NM-1002"] = "HTTP 503"
    run(orch, "NM-1002")
    assert "NM-1002" not in shopify_admin.WRITEBACK_LOG

    shopify_admin.MOCK_WRITEBACK_FAILURES.clear()  # la API vuelve
    resultados = orch.retry_shopify_sync()

    assert resultados[0]["estado"] == "aplicado"
    assert MARCA + "-detenido" in tienda("NM-1002")["tags"]
    assert orch.pending_sync() == []


def test_un_reintento_fallido_sigue_pendiente_y_cuenta_los_intentos(orch) -> None:
    shopify_admin.MOCK_WRITEBACK_FAILURES["NM-1002"] = "HTTP 503"
    run(orch, "NM-1002")
    orch.retry_shopify_sync()

    pendientes = orch.pending_sync()
    assert len(pendientes) == 1
    assert pendientes[0]["attempts"] == 2


def test_el_reintento_conserva_la_decision_original(orch) -> None:
    """Se reescribe lo que se decidio entonces, no lo que se decidiria hoy."""
    shopify_admin.MOCK_WRITEBACK_FAILURES["NM-1004"] = "HTTP 503"
    run(orch, "NM-1004")

    shopify_admin.MOCK_WRITEBACK_FAILURES.clear()
    orch.retry_shopify_sync()

    assert MARCA + "-cliente-rechazo" in tienda("NM-1004")["tags"]


def test_el_reintento_sobrevive_al_reinicio(tmp_path) -> None:
    """El pendiente esta en la base, no en memoria."""
    db = tmp_path / "sync.sqlite"
    shopify_admin.MOCK_WRITEBACK_FAILURES["NM-1002"] = "HTTP 503"

    primero = Orchestrator(db, clock=Clock(FIXED_NOW))
    run(primero, "NM-1002")
    primero.close()

    shopify_admin.MOCK_WRITEBACK_FAILURES.clear()
    segundo = Orchestrator(db, clock=Clock(FIXED_NOW))
    try:
        assert len(segundo.pending_sync()) == 1
        assert segundo.retry_shopify_sync()[0]["estado"] == "aplicado"
    finally:
        segundo.close()


# ---------------------------------------------------------------------------
# Construccion de etiquetas
# ---------------------------------------------------------------------------
def test_las_etiquetas_no_llevan_caracteres_raros() -> None:
    """Shopify no acepta cualquier cosa como etiqueta."""
    decision = shopify.Decision(
        order_id="NM-1", approved=False, halt_reason="CIUDAD_NO_COINCIDE", detail="x"
    )
    for tag in shopify.decision_tags(decision):
        assert all(ch.isalnum() or ch == "-" for ch in tag), tag
