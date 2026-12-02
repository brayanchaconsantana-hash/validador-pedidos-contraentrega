"""Lectura de pedidos con la forma real de Shopify.

Los mocks son limpios; los pedidos de verdad no. Segun como se hizo la compra
—invitado, cuenta creada, checkout acelerado— el nombre y el telefono
aparecen en sitios distintos. Si `normalize_order` solo mira `customer`,
media tienda escala por "falta el telefono".
"""

from __future__ import annotations

import pytest
from novamarket.tools import shopify

LINE_ITEMS = [
    {
        "sku": "NM-AUD-01",
        "title": "Audifonos Bluetooth Pro",
        "quantity": 1,
        "price": "189900.00",
        "variant_id": 44556677,
    }
]

DIRECCION = {
    "first_name": "Laura",
    "last_name": "Jaimes",
    "address1": "Carrera 27 # 36-14",
    "address2": "Apto 502",
    "city": "Bucaramanga",
    "province": "Santander",
    "country_code": "CO",
    "zip": "680002",
    "phone": "+57 311 456 7890",
}


def pedido(**overrides):
    base = {
        "id": 5678901234567,
        "name": "#1002",
        "order_number": 1002,
        "created_at": "2026-09-02T09:14:22-05:00",
        "currency": "COP",
        "total_price": "189900.00",
        "phone": None,
        "customer": {
            "first_name": "Laura",
            "last_name": "Jaimes",
            "phone": None,
            "email": "laura@ejemplo.com",
        },
        "shipping_address": dict(DIRECCION),
        "billing_address": dict(DIRECCION),
        "line_items": list(LINE_ITEMS),
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# De donde sale el telefono
# ---------------------------------------------------------------------------
def test_el_telefono_del_cliente_tiene_prioridad() -> None:
    orden = shopify.normalize_order(
        pedido(customer={"first_name": "Laura", "last_name": "J", "phone": "+573110000000"})
    )
    assert orden["phone"] == "+573110000000"


def test_si_el_cliente_no_tiene_telefono_se_toma_el_del_envio() -> None:
    """El caso mas comun en una compra como invitado."""
    orden = shopify.normalize_order(pedido())
    assert orden["phone"] == "+57 311 456 7890"


def test_se_recurre_al_telefono_del_pedido() -> None:
    orden = shopify.normalize_order(
        pedido(
            customer=None,
            shipping_address={**DIRECCION, "phone": None},
            phone="+573119998877",
        )
    )
    assert orden["phone"] == "+573119998877"


def test_se_recurre_al_telefono_de_facturacion() -> None:
    orden = shopify.normalize_order(
        pedido(
            customer=None,
            shipping_address={**DIRECCION, "phone": None},
            phone=None,
            billing_address={**DIRECCION, "phone": "+573112223344"},
        )
    )
    assert orden["phone"] == "+573112223344"


def test_sin_telefono_en_ningun_lado_queda_vacio() -> None:
    """Vacio, no None: asi el Gerente lo detecta y escala en vez de reventar."""
    orden = shopify.normalize_order(
        pedido(
            customer=None,
            shipping_address={**DIRECCION, "phone": None},
            phone=None,
            billing_address=None,
        )
    )
    assert orden["phone"] == ""


# ---------------------------------------------------------------------------
# De donde sale el nombre
# ---------------------------------------------------------------------------
def test_una_compra_como_invitado_toma_el_nombre_del_envio() -> None:
    orden = shopify.normalize_order(pedido(customer=None))
    assert orden["customer_name"] == "Laura Jaimes"
    assert orden["first_name"] == "Laura"


def test_un_cliente_sin_apellido_no_deja_espacios_sueltos() -> None:
    orden = shopify.normalize_order(
        pedido(
            customer={"first_name": "Laura", "last_name": None, "phone": "+573110000000"},
            shipping_address={**DIRECCION, "last_name": None},
        )
    )
    assert orden["customer_name"] == "Laura"


# ---------------------------------------------------------------------------
# Robustez general
# ---------------------------------------------------------------------------
def test_un_id_numerico_de_shopify_se_maneja_bien() -> None:
    """Los ids reales son enteros, no cadenas como en los mocks."""
    orden = shopify.normalize_order(pedido())
    assert orden["order_id"] == 5678901234567


def test_un_pedido_sin_direccion_no_revienta() -> None:
    """Un pedido digital puede no traer direccion de envio."""
    orden = shopify.normalize_order(pedido(shipping_address=None))
    assert orden["address"] == ""
    assert orden["city"] == ""


def test_la_direccion_de_una_sola_linea_se_arma_bien() -> None:
    linea = shopify.full_address_line(shopify.normalize_order(pedido()))
    assert linea == "Carrera 27 # 36-14, Apto 502, Bucaramanga, Santander, CO"


def test_sin_complemento_no_queda_una_coma_suelta() -> None:
    orden = shopify.normalize_order(pedido(shipping_address={**DIRECCION, "address2": ""}))
    assert shopify.full_address_line(orden) == (
        "Carrera 27 # 36-14, Bucaramanga, Santander, CO"
    )


@pytest.mark.parametrize("campo", ["order_id", "customer_name", "phone", "address", "city"])
def test_un_pedido_real_completo_trae_todo_lo_obligatorio(campo: str) -> None:
    orden = shopify.normalize_order(pedido())
    assert orden[campo], "falta {0}".format(campo)
