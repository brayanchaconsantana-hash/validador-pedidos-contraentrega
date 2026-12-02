"""La bitacora en vivo del panel: ver a los agentes, no solo el resultado.

Sin esto el panel mostraba donde acabo cada pedido, pero no el camino. El
paso a paso solo existia en el archivo de registro y en un comando, que es
justo lo que no sirve desde un celular.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from novamarket import panel, runtime
from novamarket.tools import shopify
from novamarket.webhooks import create_app

CLAVE = "clave-de-prueba-larga-y-fea"


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "bitacora.sqlite")
    )
    with runtime.Orchestrator() as o:
        yield o


@pytest.fixture
def dentro(orch, monkeypatch):
    monkeypatch.setattr(panel, "settings", replace(panel.settings, panel_token=CLAVE))
    cliente = TestClient(create_app(orch))
    cliente.cookies.set(panel.COOKIE, CLAVE)
    return cliente


# ---------------------------------------------------------------------------
# La bitacora mezclada
# ---------------------------------------------------------------------------
def test_muestra_los_pasos_de_los_agentes(dentro, orch) -> None:
    orch.start_order(shopify.fetch_order("NM-1001"))
    bitacora = dentro.get("/panel/datos").json()["bitacora"]

    agentes = {p["agente"] for p in bitacora}
    assert {"GERENTE", "VERIFICACION", "CONCIERGE"} <= agentes
    assert any("Geocodificando" in p["detalle"] for p in bitacora)


def test_cada_paso_dice_de_que_pedido_es(dentro, orch) -> None:
    """Con dos pedidos a la vez, sin esto son frases sueltas."""
    orch.start_order(shopify.fetch_order("NM-1001"))
    orch.start_order(shopify.fetch_order("NM-1002"))
    bitacora = dentro.get("/panel/datos").json()["bitacora"]

    assert {"NM-1001", "NM-1002"} <= {p["order_id"] for p in bitacora}
    assert all(p["order_id"] for p in bitacora)


def test_lo_mas_nuevo_va_arriba(dentro, orch) -> None:
    orch.start_order(shopify.fetch_order("NM-1001"))
    bitacora = dentro.get("/panel/datos").json()["bitacora"]

    primero = next(p for p in bitacora if p["order_id"] == "NM-1001")
    assert primero["agente"] != "GERENTE" or "recibido" not in primero["detalle"], (
        "el primer paso del pedido no puede quedar arriba del todo"
    )


def test_los_pasos_de_un_pedido_no_salen_barajados(dentro, orch) -> None:
    """El desempate importa: un pedido entero pasa en menos de un segundo.

    Las marcas de tiempo van al segundo. Ordenando solo por hora, los pasos
    de un mismo pedido quedan en orden arbitrario y la bitacora deja de
    contar una historia.
    """
    orch.start_order(shopify.fetch_order("NM-1001"))
    bitacora = dentro.get("/panel/datos").json()["bitacora"]

    # Mas nuevo primero: al revertir, tienen que quedar en el orden real.
    delpedido = [p for p in bitacora if p["order_id"] == "NM-1001"][::-1]
    assert "recibido de Shopify" in delpedido[0]["detalle"]
    assert delpedido[0]["agente"] == "GERENTE"
    indices = [p["i"] for p in delpedido]
    assert indices == sorted(indices), "los pasos salieron desordenados"


def test_la_bitacora_se_recorta(dentro, orch) -> None:
    """Una lista infinita en el celular no la lee nadie."""
    for pedido in ("NM-1001", "NM-1002", "NM-1003", "NM-1008"):
        orch.start_order(shopify.fetch_order(pedido))
    assert len(dentro.get("/panel/datos").json()["bitacora"]) <= 40


def test_los_recientes_dicen_cuantos_pasos_llevan(dentro, orch) -> None:
    orch.start_order(shopify.fetch_order("NM-1001"))
    recientes = dentro.get("/panel/datos").json()["recientes"]
    assert recientes[0]["pasos"] > 0


# ---------------------------------------------------------------------------
# El recorrido de un pedido
# ---------------------------------------------------------------------------
def test_el_recorrido_trae_el_paso_a_paso(dentro, orch) -> None:
    orch.start_order(shopify.fetch_order("NM-1001"))
    datos = dentro.get("/panel/pedido", params={"id": "NM-1001"}).json()

    assert datos["order_id"] == "NM-1001"
    assert [p["agente"] for p in datos["pasos"]][0] == "GERENTE"
    assert any(p["agente"] == "CONCIERGE" for p in datos["pasos"])


def test_el_recorrido_acepta_el_thread_id(dentro, orch) -> None:
    outcome = orch.start_order(shopify.fetch_order("NM-1001"))
    assert dentro.get("/panel/pedido", params={"id": outcome.thread_id}).status_code == 200


def test_el_recorrido_de_un_despachado_trae_la_orden_de_dropi(dentro, orch) -> None:
    from novamarket import simulator

    simulator.process(orch, shopify.fetch_order("NM-1001"))
    assert dentro.get("/panel/pedido", params={"id": "NM-1001"}).json()["dropi"]


def test_un_pedido_inexistente(dentro) -> None:
    assert dentro.get("/panel/pedido", params={"id": "NO-EXISTE"}).status_code == 404


def test_el_recorrido_exige_clave(orch, monkeypatch) -> None:
    monkeypatch.setattr(panel, "settings", replace(panel.settings, panel_token=CLAVE))
    orch.start_order(shopify.fetch_order("NM-1001"))
    respuesta = TestClient(create_app(orch)).get("/panel/pedido", params={"id": "NM-1001"})

    assert respuesta.status_code == 401
    assert "Geocodificando" not in respuesta.text, "no puede filtrar la bitacora en el error"
