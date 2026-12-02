"""Combos: un SKU que vale por varias cajas.

Shopify cuenta un combo como UNA linea de pedido. Dropi tiene que recibir las
unidades de verdad. Entre esas dos cuentas esta la diferencia entre entregar
lo que el cliente compro y que le cierren la puerta en la cara al mensajero.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket import config
from novamarket.tools import dropi as dropi_tool
from novamarket.tools.base import ExternalApiError


@pytest.fixture
def con_mapa(monkeypatch):
    """Instala un DROPI_SKU_MAP concreto para un test."""

    def _set(mapa):
        nuevo = replace(config.settings, dropi_sku_map=mapa)
        monkeypatch.setattr(config, "settings", nuevo)
        return nuevo

    return _set


def pedido(sku: str, cantidad: int = 1) -> dict:
    return {
        "shopify_reference": "VEL-1",
        "phone": "+573110000000",
        "type": "WITH COLLECTION",
        "products": [{"sku": sku, "price": 139900, "quantity": cantidad}],
    }


# ---------------------------------------------------------------------------
# El multiplicador
# ---------------------------------------------------------------------------
def test_el_combo_despacha_las_unidades_que_promete(con_mapa) -> None:
    """Una linea de combo son dos lamparas, no una.

    Es el bug que motivo todo esto: el cliente paga por dos y recibe una.
    """
    con_mapa({"VEL-SAN-02": [1444045, 2]})

    argumentos = dropi_tool.build_mcp_arguments(pedido("VEL-SAN-02"))

    assert argumentos["products"] == [{"id": 1444045, "price": 139900.0, "quantity": 2}]


def test_dos_combos_son_cuatro_unidades(con_mapa) -> None:
    """Lo que pidio el cliente POR lo que trae cada combo."""
    con_mapa({"VEL-SAN-02": [1444045, 2]})

    argumentos = dropi_tool.build_mcp_arguments(pedido("VEL-SAN-02", cantidad=2))

    assert argumentos["products"][0]["quantity"] == 4


def test_el_sku_simple_sigue_despachando_una_unidad(con_mapa) -> None:
    """El formato viejo del .env no cambia de significado.

    La crispetera lleva meses mapeada como un numero pelado; si esa forma
    empezara a despachar de mas, el arreglo del combo habria roto lo que ya
    funcionaba.
    """
    con_mapa({"CIN-CRP-01": 1847013})

    argumentos = dropi_tool.build_mcp_arguments(pedido("CIN-CRP-01", cantidad=3))

    assert argumentos["products"] == [{"id": 1847013, "price": 139900.0, "quantity": 3}]


def test_resolve_product_devuelve_id_y_unidades(con_mapa) -> None:
    con_mapa({"CIN-CRP-01": 1847013, "VEL-SAN-02": [1444045, 2]})

    assert dropi_tool.resolve_product({"sku": "CIN-CRP-01"}) == (1847013, 1)
    assert dropi_tool.resolve_product({"sku": "VEL-SAN-02"}) == (1444045, 2)
    # Quien solo quiera el id lo sigue teniendo.
    assert dropi_tool.resolve_product_id({"sku": "VEL-SAN-02"}) == 1444045


def test_un_sku_de_combo_sin_mapear_escala(con_mapa) -> None:
    """La regla de no adivinar vale igual para los combos."""
    con_mapa({"CIN-CRP-01": 1847013})

    with pytest.raises(ExternalApiError, match="DROPI_SKU_MAP"):
        dropi_tool.build_mcp_arguments(pedido("VEL-SAN-02"))


# ---------------------------------------------------------------------------
# Lectura del .env
# ---------------------------------------------------------------------------
def test_el_env_acepta_las_dos_formas(monkeypatch) -> None:
    monkeypatch.setenv(
        "DROPI_SKU_MAP", '{"CIN-CRP-01": 1847013, "VEL-SAN-02": [1444045, 2]}'
    )

    mapa = config._env_json_map("DROPI_SKU_MAP")

    assert mapa == {"CIN-CRP-01": 1847013, "VEL-SAN-02": (1444045, 2)}


def test_un_combo_de_cero_unidades_vacia_el_mapa(monkeypatch) -> None:
    """Un error de dedo detiene el pedido; no despacha una caja vacia.

    Mismo criterio que con el JSON roto: el mapa vacio hace que el Agente
    Logistico escale a una persona.
    """
    monkeypatch.setenv("DROPI_SKU_MAP", '{"VEL-SAN-02": [1444045, 0]}')

    assert config._env_json_map("DROPI_SKU_MAP") == {}
