"""Defensa en profundidad del Agente Logistico.

Es el unico agente con consecuencias economicas. Reafirma las dos compuertas
aunque el grafo ya las haya evaluado: si alguien recablea `graph.py`, el
pedido revienta en vez de despacharse.
"""

from __future__ import annotations

import pytest
from factories import confirmed_contact, make_order, verified_geo

from novamarket.agents.logistics import GateViolationError, push_to_dropi
from novamarket.state import HumanRequestKind


def state(**overrides):
    base = {
        "order": make_order(),
        "geo": verified_geo(),
        "contact": confirmed_contact(),
        "address_verified": True,
        "customer_confirmed": True,
    }
    base.update(overrides)
    return base


# --- La garantia de "Cero Ventas Ficticias" --------------------------------
def test_sin_verificacion_de_direccion_revienta() -> None:
    with pytest.raises(GateViolationError, match="verificacion de direccion"):
        push_to_dropi(state(address_verified=False))


def test_sin_confirmacion_del_cliente_revienta() -> None:
    with pytest.raises(GateViolationError, match="confirmacion del cliente"):
        push_to_dropi(state(customer_confirmed=False))


@pytest.mark.parametrize(
    "gates",
    [
        {"address_verified": False, "customer_confirmed": False},
        {"address_verified": None, "customer_confirmed": True},
        {"address_verified": True, "customer_confirmed": None},
    ],
)
def test_ninguna_compuerta_ausente_llega_a_dropi(gates: dict) -> None:
    with pytest.raises(GateViolationError):
        push_to_dropi(state(**gates))


# --- Camino feliz ----------------------------------------------------------
def test_con_las_dos_compuertas_crea_la_orden() -> None:
    result = push_to_dropi(state())
    assert result["dropi"]["dropi_order_id"].startswith("DROPI-")
    assert result["dropi"]["dropi_status"] == "PENDIENTE"


def test_el_payload_lleva_la_direccion_completa_que_escribio_el_cliente() -> None:
    """Google verifica, pero no dicta la direccion de entrega.

    Con datos reales se vio a Google recortar "Calle 36 # 27-14" a
    "Cl 36 #27". Mandarle eso al domiciliario es mandarlo sin numero de casa.
    """
    orden = make_order(address="Calle 36 # 27-14", address_extra="Apto 502")
    payload = push_to_dropi(state(order=orden))["dropi"]["payload"]
    assert payload["dir"] == "Calle 36 # 27-14, Apto 502"


def test_la_version_de_google_queda_en_las_notas() -> None:
    """No se pierde: sirve de rastro y le ayuda al domiciliario a ubicarse."""
    payload = push_to_dropi(state())["dropi"]["payload"]
    assert verified_geo()["formatted_address"] in payload["notes"]
    assert "lat" in payload["notes"] and "lng" in payload["notes"]


def test_el_payload_deja_rastro_de_auditoria() -> None:
    """Dropi debe poder reconstruir por que se despacho este pedido."""
    payload = push_to_dropi(state())["dropi"]["payload"]
    assert verified_geo()["place_id"] in payload["notes"]
    assert "ROOFTOP" in payload["notes"]
    assert confirmed_contact()["reply"] in payload["notes"]
    assert payload["shopify_reference"] == make_order()["order_id"]


def test_ciudad_desconocida_escala_en_vez_de_adivinar() -> None:
    """No se elige una ciudad 'parecida': la resuelve un humano.

    Se escala pidiendo el dato concreto, no un si/no: una aprobacion a ciegas
    no resolveria nada y el pedido volveria a escalar en bucle.
    """
    geo = verified_geo()
    geo["verified_city"] = "Villa Que No Existe"
    result = push_to_dropi(state(geo=geo))
    assert "dropi" not in result
    assert result["human_request"]["kind"] == HumanRequestKind.MISSING_FIELD.value
    assert result["human_request"]["field"] == "dropi_city_id"
    assert result["resume_to"] == "push_to_dropi"


def test_el_city_id_aportado_por_un_humano_desbloquea_el_pedido() -> None:
    geo = verified_geo()
    geo["verified_city"] = "Villa Que No Existe"
    order = make_order(dropi_city_id="68001")
    result = push_to_dropi(state(order=order, geo=geo))
    assert result["dropi"]["payload"]["city_id"] == 68001


def test_un_city_id_basura_no_se_manda_a_dropi() -> None:
    """Si el humano escribe cualquier cosa, se vuelve a preguntar."""
    geo = verified_geo()
    geo["verified_city"] = "Villa Que No Existe"
    result = push_to_dropi(state(order=make_order(dropi_city_id="no se"), geo=geo))
    assert "dropi" not in result
    assert result["human_request"]["field"] == "dropi_city_id"
