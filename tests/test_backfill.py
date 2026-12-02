"""La red de seguridad: rescatar pedidos que nunca entraron por webhook.

Un webhook se pierde por muchas razones —servidor caido, PC apagado, Shopify
que agota sus reintentos y lo desactiva— y esos pedidos quedan en la tienda
sin que nadie los valide. Esto los recupera.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from novamarket.runtime import Clock, Orchestrator, parse_iso
from novamarket.tools import shopify

FIXED_NOW = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def orch(tmp_path):
    orchestrator = Orchestrator(tmp_path / "backfill.sqlite", clock=Clock(FIXED_NOW))
    yield orchestrator
    orchestrator.close()


def pedido(order_id, dias_atras=0, cancelado=False, ciudad="Bucaramanga"):
    creado = FIXED_NOW - timedelta(days=dias_atras)
    return {
        "id": order_id,
        "name": "#{0}".format(order_id),
        "created_at": creado.isoformat(),
        "cancelled_at": creado.isoformat() if cancelado else None,
        "currency": "COP",
        "total_price": "100000.00",
        "phone": None,
        "customer": {"first_name": "Ana", "last_name": "Perez", "phone": "+573114567890"},
        "shipping_address": {
            "address1": "Carrera 27 # 36-14",
            "address2": "Apto 502",
            "city": ciudad,
            "province": "Santander",
            "country_code": "CO",
            "zip": "680002",
            "phone": None,
        },
        "line_items": [{"sku": "S", "title": "Item", "quantity": 1, "price": "100000.00"}],
    }


@pytest.fixture
def tienda(monkeypatch):
    """Sustituye el catalogo de pedidos que devuelve Shopify."""

    def _set(pedidos):
        monkeypatch.setattr(shopify, "list_recent_orders", lambda limit=50: list(pedidos)[:limit])

    return _set


# ---------------------------------------------------------------------------
# Que se rescata y que no
# ---------------------------------------------------------------------------
def test_encuentra_los_pedidos_que_nunca_entraron(orch, tienda) -> None:
    tienda([pedido("A1"), pedido("A2")])
    informe = orch.backfill()
    assert informe.reviewed == 2
    assert informe.missing == 2


def test_no_reprocesa_los_que_ya_conoce(orch, tienda) -> None:
    """Lo que ya entro por webhook no se vuelve a tocar."""
    ya_entro = pedido("A1")
    orch.start_order(ya_entro)

    tienda([ya_entro, pedido("A2")])
    informe = orch.backfill()
    assert informe.already_known == 1
    assert informe.missing == 1
    assert informe.candidates[0]["id"] == "A2"


def test_ignora_los_pedidos_cancelados(orch, tienda) -> None:
    tienda([pedido("A1", cancelado=True), pedido("A2")])
    informe = orch.backfill()
    assert informe.cancelled == 1
    assert informe.missing == 1


def test_ignora_los_pedidos_viejos(orch, tienda) -> None:
    """No se le escribe a alguien por una compra de hace meses.

    No se acuerda, y un WhatsApp sobre un pedido viejo parece una estafa.
    """
    tienda([pedido("VIEJO", dias_atras=30), pedido("NUEVO", dias_atras=1)])
    informe = orch.backfill()
    assert informe.too_old == 1
    assert informe.missing == 1
    assert informe.candidates[0]["id"] == "NUEVO"


def test_la_antiguedad_maxima_es_configurable(orch, tienda) -> None:
    tienda([pedido("A1", dias_atras=20)])
    assert orch.backfill().missing == 0            # 7 dias por defecto
    assert orch.backfill(max_age_days=30).missing == 1


def test_un_pedido_sin_id_no_rompe_el_barrido(orch, tienda) -> None:
    tienda([{"id": None, "created_at": FIXED_NOW.isoformat()}, pedido("A1")])
    informe = orch.backfill()
    assert informe.sin_id == 1
    assert informe.missing == 1


# ---------------------------------------------------------------------------
# No aplica nada sin permiso explicito
# ---------------------------------------------------------------------------
def test_por_defecto_solo_informa(orch, tienda) -> None:
    """Procesar le escribe al cliente. Una lista mal filtrada seria un envio masivo."""
    tienda([pedido("A1"), pedido("A2")])
    informe = orch.backfill()

    assert informe.applied is False
    assert informe.processed == []
    assert orch.tracked() == [], "no debio registrar nada"


def test_con_aplicar_los_procesa(orch, tienda) -> None:
    tienda([pedido("A1")])
    informe = orch.backfill(apply=True)

    assert informe.applied is True
    assert len(informe.processed) == 1
    assert informe.processed[0].waiting_for == "CLIENTE"
    assert len(orch.tracked()) == 1


def test_aplicar_dos_veces_no_duplica(orch, tienda) -> None:
    """La segunda pasada ya los conoce: la idempotencia sigue mandando."""
    tienda([pedido("A1")])
    orch.backfill(apply=True)
    segundo = orch.backfill(apply=True)

    assert segundo.already_known == 1
    assert segundo.missing == 0
    assert len(orch.tracked()) == 1


def test_el_rescatado_pasa_por_las_mismas_compuertas(orch, tienda) -> None:
    """Un pedido recuperado no es un pedido privilegiado.

    Se usa la direccion de NM-1008: existe y geocodifica bien, pero en Bogota
    cuando el pedido dice Medellin. Asi se comprueba que el cruce de ciudad
    sigue actuando sobre un pedido que entro por la red de seguridad.
    """
    sospechoso = pedido("A1", ciudad="Medellin")
    sospechoso["shipping_address"].update(
        {"address1": "Carrera 7 # 71-21", "address2": "Torre B of. 902", "province": "Antioquia"}
    )
    tienda([sospechoso])

    informe = orch.backfill(apply=True)
    assert informe.processed[0].halt_reason == "CIUDAD_NO_COINCIDE"
    assert not informe.processed[0].reached_dropi


# ---------------------------------------------------------------------------
# Traduccion desde la Admin API
# ---------------------------------------------------------------------------
def test_traduce_un_pedido_de_graphql_a_la_forma_del_webhook() -> None:
    """Asi `normalize_order`, ya probado, sigue siendo el unico que entiende Shopify."""
    node = {
        "id": "gid://shopify/Order/6001234567890",
        "name": "#1001",
        "createdAt": "2026-09-09T14:00:00Z",
        "cancelledAt": None,
        "displayFinancialStatus": "PENDING",
        "phone": None,
        "totalPriceSet": {"shopMoney": {"amount": "129900.00", "currencyCode": "COP"}},
        "customer": {
            "firstName": "Brayan",
            "lastName": "Santana",
            "phone": None,
            "email": "b@ejemplo.com",
        },
        "shippingAddress": {
            "firstName": "Brayan",
            "lastName": "Chacon",
            "address1": "Calle 8 #22-57",
            "address2": None,
            "city": "Bucaramanga",
            "province": "Santander",
            "countryCodeV2": "CO",
            "zip": "680001",
            "phone": "+57 316 5075779",
        },
        "billingAddress": None,
        "lineItems": {
            "edges": [
                {
                    "node": {
                        "sku": "CIN-CRP-01",
                        "title": "Crispetera",
                        "quantity": 1,
                        "originalUnitPriceSet": {"shopMoney": {"amount": "129900.00"}},
                        "variant": {"id": "gid://shopify/ProductVariant/44556677"},
                    }
                }
            ]
        },
    }

    crudo = shopify.order_from_graphql(node)
    assert crudo["id"] == 6001234567890            # sin el prefijo gid://
    assert crudo["total_price"] == "129900.00"
    assert crudo["currency"] == "COP"

    # Y el resto del sistema lo lee sin saber que vino de GraphQL.
    orden = shopify.normalize_order(crudo)
    assert orden["customer_name"] == "Brayan Santana"
    assert orden["phone"] == "+57 316 5075779"     # respaldo desde el envio
    assert orden["city"] == "Bucaramanga"
    assert orden["line_items"][0]["variant_id"] == 44556677


def test_un_pedido_de_graphql_sin_direccion_no_revienta() -> None:
    crudo = shopify.order_from_graphql({"id": "gid://shopify/Order/1", "lineItems": {"edges": []}})
    assert shopify.normalize_order(crudo)["address"] == ""


# ---------------------------------------------------------------------------
# Fechas
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "valor",
    ["2026-09-09T14:00:00Z", "2026-09-09T14:00:00+00:00", "2026-09-09T09:00:00-05:00"],
)
def test_lee_las_fechas_de_shopify(valor: str) -> None:
    assert parse_iso(valor) is not None


def test_una_fecha_ilegible_no_descarta_el_pedido(orch, tienda) -> None:
    """Ante la duda, se revisa. Descartarlo en silencio seria perder una venta."""
    roto = pedido("A1")
    roto["created_at"] = "no es una fecha"
    tienda([roto])
    assert orch.backfill().missing == 1
