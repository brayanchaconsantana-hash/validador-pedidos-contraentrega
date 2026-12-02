"""Compuerta #1: la direccion existe y es lo bastante precisa?"""

from __future__ import annotations

import pytest
from factories import geo_response, make_order

from novamarket.agents.verification import (
    GateOutcome,
    describe_result,
    evaluate_result,
    verify_address,
)
from novamarket.state import ApproveAction, HaltReason, HumanRequestKind
from novamarket.tools import google_maps
from novamarket.tools.base import ExternalApiError


@pytest.fixture
def fake_geocode(monkeypatch):
    """Sustituye la Geocoding API por una respuesta controlada."""

    def _install(response=None, error: Exception | None = None):
        def _geocode(_address_line: str):
            if error is not None:
                raise error
            return response

        monkeypatch.setattr(google_maps, "geocode", _geocode)

    return _install


def run(order=None):
    return verify_address({"order": order or make_order()})


# --- Cortes duros ----------------------------------------------------------
def test_direccion_inexistente_detiene(fake_geocode) -> None:
    fake_geocode({"status": "ZERO_RESULTS", "results": []})
    state = run()
    assert state["halted"] is True
    assert state["halt_reason"] == HaltReason.ADDRESS_NOT_FOUND.value


@pytest.mark.parametrize("location_type", ["APPROXIMATE", "GEOMETRIC_CENTER"])
def test_precision_insuficiente_detiene(fake_geocode, location_type: str) -> None:
    """Un centroide de barrio o de via no identifica un inmueble."""
    fake_geocode(geo_response(location_type=location_type))
    state = run()
    assert state["halted"] is True
    assert state["halt_reason"] == HaltReason.ADDRESS_IMPRECISE.value


def test_partial_match_va_a_revision_humana(fake_geocode) -> None:
    """No se rechaza de plano ni se acepta: decide una persona.

    Medido con 29 direcciones colombianas reales, esa bandera provoco 9 de 16
    rechazos y no atrapo ninguno de los 5 casos de control. Rechazarla mataba
    ventas buenas; ignorarla seria decidir sin datos.
    """
    fake_geocode(geo_response(partial=True))
    state = run()
    assert state.get("halted") is not True
    assert state.get("address_verified") is not True
    assert state["human_request"]["kind"] == HumanRequestKind.LOGIC_EXCEPTION.value
    assert state["human_request"]["approve_action"] == ApproveAction.ACCEPT_ADDRESS.value
    # La direccion viaja en el estado para poder seguir si el humano aprueba.
    assert state["geo"]["partial_match"] is True


def test_al_ir_a_revision_no_se_vuelve_a_geocodificar(fake_geocode) -> None:
    """Si el humano aprueba, el flujo sigue al Concierge, no al geocoder."""
    fake_geocode(geo_response(partial=True))
    assert run()["resume_to"] == "concierge_send"


def test_la_politica_de_partial_match_es_configurable(fake_geocode, monkeypatch) -> None:
    from dataclasses import replace

    from novamarket.agents import verification

    fake_geocode(geo_response(partial=True))

    monkeypatch.setattr(
        verification, "settings", replace(verification.settings, partial_match_policy="detener")
    )
    assert run()["halt_reason"] == HaltReason.ADDRESS_PARTIAL_MATCH.value

    monkeypatch.setattr(
        verification, "settings", replace(verification.settings, partial_match_policy="aceptar")
    )
    assert run()["address_verified"] is True


def test_una_politica_mal_escrita_manda_a_revision(fake_geocode, monkeypatch) -> None:
    """Ante configuracion que no entiendo, decide una persona."""
    from dataclasses import replace

    from novamarket.agents import verification

    fake_geocode(geo_response(partial=True))
    monkeypatch.setattr(
        verification, "settings", replace(verification.settings, partial_match_policy="acetpar")
    )
    state = run()
    assert state.get("address_verified") is not True
    assert state["human_request"]["kind"] == HumanRequestKind.LOGIC_EXCEPTION.value


def test_la_ciudad_manda_sobre_partial_match(fake_geocode) -> None:
    """Si la ciudad no coincide se detiene, aunque haya partial_match.

    El orden importa: partial_match solo dice algo cuando lo demas cuadra.
    """
    fake_geocode(geo_response(city="Bogota", partial=True))
    state = run(make_order(city="Medellin"))
    assert state["halted"] is True
    assert state["halt_reason"] == HaltReason.ADDRESS_CITY_MISMATCH.value


def test_pais_no_habilitado_detiene(fake_geocode) -> None:
    fake_geocode(geo_response(country="US", city="Miami"))
    state = run(make_order(city="Miami"))
    assert state["halted"] is True
    assert state["halt_reason"] == HaltReason.ADDRESS_COUNTRY_NOT_ALLOWED.value


def test_ciudad_distinta_detiene(fake_geocode) -> None:
    """El pedido dice Medellin y la direccion geocodifica en Bogota."""
    fake_geocode(geo_response(city="Bogota"))
    state = run(make_order(city="Medellin"))
    assert state["halted"] is True
    assert state["halt_reason"] == HaltReason.ADDRESS_CITY_MISMATCH.value


# --- Casos que si pasan ----------------------------------------------------
@pytest.mark.parametrize("location_type", ["ROOFTOP", "RANGE_INTERPOLATED"])
def test_precision_aceptada_aprueba(fake_geocode, location_type: str) -> None:
    fake_geocode(geo_response(location_type=location_type))
    state = run()
    assert state.get("halted") is not True
    assert state["address_verified"] is True
    assert state["geo"]["location_type"] == location_type


def test_las_tildes_no_provocan_falso_rechazo(fake_geocode) -> None:
    """'Medellín' del formulario y 'Medellin' de Google son la misma ciudad."""
    fake_geocode(geo_response(city="Medellin"))
    state = run(make_order(city="Medellín"))
    assert state.get("halted") is not True
    assert state["address_verified"] is True


# --- Escalamientos ---------------------------------------------------------
def test_api_caida_escala_y_no_detiene(fake_geocode) -> None:
    """Una API caida no es un 'no': la decide un humano."""
    fake_geocode(error=ExternalApiError("GoogleMaps", "HTTP 500"))
    state = run()
    assert state.get("halted") is not True
    assert state.get("address_verified") is not True
    assert state["human_request"]["kind"] == HumanRequestKind.API_FAILURE.value
    assert state["resume_to"] == "verify_address"


def test_status_inesperado_escala(fake_geocode) -> None:
    fake_geocode(geo_response(status="OVER_QUERY_LIMIT"))
    state = run()
    assert state["human_request"]["kind"] == HumanRequestKind.API_FAILURE.value


def test_direccion_ambigua_escala(fake_geocode) -> None:
    """Varios candidatos: no elegimos por el cliente."""
    fake_geocode(geo_response(count=3))
    state = run()
    assert state.get("address_verified") is not True
    assert state["human_request"]["kind"] == HumanRequestKind.LOGIC_EXCEPTION.value


# --- La regla, aislada del grafo -------------------------------------------
# `evaluate_result` es el seam que comparte el nodo con `main.py --calibrar`.
# Si la calibracion no midiera exactamente esta funcion, mediria otra cosa.
def geo_dict(**overrides):
    base = {
        "formatted_address": "x",
        "place_id": "p",
        "location": {},
        "location_type": "ROOFTOP",
        "verified_city": "Bucaramanga",
        "country": "CO",
        "partial_match": False,
    }
    base.update(overrides)
    return base


def test_la_regla_acepta_una_direccion_buena() -> None:
    assert evaluate_result(geo_dict(), "Bucaramanga").outcome is GateOutcome.ACCEPT


@pytest.mark.parametrize(
    ("geo", "reason"),
    [
        ({"location_type": "APPROXIMATE"}, HaltReason.ADDRESS_IMPRECISE),
        ({"country": "US"}, HaltReason.ADDRESS_COUNTRY_NOT_ALLOWED),
        ({"verified_city": "Bogota"}, HaltReason.ADDRESS_CITY_MISMATCH),
    ],
)
def test_la_regla_rechaza_y_dice_por_que(geo: dict, reason: HaltReason) -> None:
    veredicto = evaluate_result(geo_dict(**geo), "Bucaramanga")
    assert veredicto.outcome is GateOutcome.HALT
    assert veredicto.reason is reason


def test_la_regla_manda_a_revision_el_partial_match() -> None:
    veredicto = evaluate_result(geo_dict(partial_match=True), "Bucaramanga")
    assert veredicto.outcome is GateOutcome.REVIEW
    assert veredicto.reason is HaltReason.ADDRESS_PARTIAL_MATCH


def test_el_nodo_y_el_calibrador_aplican_la_misma_regla(fake_geocode) -> None:
    """Prueba de que el seam no se desincroniza del nodo."""
    respuesta = geo_response(location_type="APPROXIMATE")
    fake_geocode(respuesta)
    del_nodo = run()["halt_reason"]
    del_seam = evaluate_result(
        describe_result(respuesta["results"][0], respuesta), make_order()["city"]
    )
    assert del_nodo == del_seam.reason.value


def test_ningun_corte_marca_la_direccion_como_verificada(fake_geocode) -> None:
    """Invariante: si el pedido no avanza, `address_verified` jamas queda en True."""
    for response, error in (
        ({"status": "ZERO_RESULTS", "results": []}, None),
        (geo_response(location_type="APPROXIMATE"), None),
        (geo_response(partial=True), None),      # va a revision, no se aprueba sola
        (geo_response(country="US"), None),
        (geo_response(count=2), None),
        (None, ExternalApiError("GoogleMaps", "HTTP 500")),
    ):
        fake_geocode(response, error)
        assert run().get("address_verified") is not True
