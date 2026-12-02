"""Reintentos ante fallos pasajeros.

Un parpadeo de red no deberia despertar a nadie. Pero reintentar lo que no se
cura solo —una credencial invalida— solo gasta tiempo, y reintentar una
escritura puede duplicarla.
"""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from novamarket import config
from novamarket.tools import dropi as dropi_tool
from novamarket.tools import google_maps as maps_tool
from novamarket.tools import shopify as shopify_tool
from novamarket.tools import whatsapp as whatsapp_tool
from novamarket.tools.base import ExternalApiError, retry_call


@pytest.fixture
def sin_esperas(monkeypatch):
    """Reintentos instantaneos: el test mide la logica, no el reloj."""
    esperas: list[float] = []
    monkeypatch.setattr(
        "novamarket.tools.base.time.sleep", lambda segundos: esperas.append(segundos)
    )
    return esperas


# ---------------------------------------------------------------------------
# Que se reintenta y que no
# ---------------------------------------------------------------------------
def test_un_fallo_pasajero_se_reintenta() -> None:
    intentos = {"n": 0}

    def operacion():
        intentos["n"] += 1
        if intentos["n"] < 3:
            raise ExternalApiError("X", "timeout", transient=True)
        return "listo"

    assert retry_call(operacion, intentos=3, dormir=lambda _s: None) == "listo"
    assert intentos["n"] == 3


def test_un_fallo_permanente_no_se_reintenta() -> None:
    """Reintentar un 401 solo gasta tiempo: la clave no se arregla sola."""
    intentos = {"n": 0}

    def operacion():
        intentos["n"] += 1
        raise ExternalApiError("X", "HTTP 401", transient=False)

    with pytest.raises(ExternalApiError):
        retry_call(operacion, intentos=5, dormir=lambda _s: None)
    assert intentos["n"] == 1, "no debio reintentarse ni una vez"


def test_se_rinde_despues_del_ultimo_intento() -> None:
    intentos = {"n": 0}

    def operacion():
        intentos["n"] += 1
        raise ExternalApiError("X", "timeout", transient=True)

    with pytest.raises(ExternalApiError) as error:
        retry_call(operacion, intentos=3, dormir=lambda _s: None)
    assert intentos["n"] == 3
    assert error.value.attempts == 3, "el error dice cuantas veces se intento"


def test_la_espera_crece_entre_intentos(monkeypatch) -> None:
    """Para no golpear un servicio que ya esta en problemas."""
    monkeypatch.setattr(
        config, "settings", replace(config.settings, api_retry_base_seconds=1.0)
    )
    esperas: list[float] = []

    def operacion():
        raise ExternalApiError("X", "timeout", transient=True)

    with pytest.raises(ExternalApiError):
        retry_call(operacion, intentos=4, dormir=esperas.append)
    assert esperas == [1.0, 2.0, 4.0]


def test_no_espera_despues_del_ultimo_intento() -> None:
    esperas: list[float] = []

    def operacion():
        raise ExternalApiError("X", "timeout", transient=True)

    with pytest.raises(ExternalApiError):
        retry_call(operacion, intentos=2, dormir=esperas.append)
    assert len(esperas) == 1, "no tiene sentido esperar para no volver a intentar"


# ---------------------------------------------------------------------------
# Como clasifica Google sus fallos
# ---------------------------------------------------------------------------
@pytest.fixture
def maps_live(monkeypatch):
    nuevo = replace(
        config.settings,
        live_integrations=frozenset({"maps"}),
        google_maps_api_key="clave",
        api_retry_base_seconds=0.0,
    )
    for modulo in (config, maps_tool, shopify_tool):
        monkeypatch.setattr(modulo, "settings", nuevo, raising=False)
    return nuevo


def respuesta(url, payload, codigo=200):
    return httpx.Response(codigo, json=payload, request=httpx.Request("GET", url))


@pytest.mark.parametrize(
    ("codigo", "se_reintenta"),
    [(500, True), (502, True), (503, True), (429, True), (400, False), (403, False)],
)
def test_clasifica_los_codigos_http(maps_live, monkeypatch, codigo, se_reintenta) -> None:
    llamadas = {"n": 0}

    def _get(url, params=None, timeout=None):
        llamadas["n"] += 1
        return httpx.Response(codigo, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", _get)
    with pytest.raises(ExternalApiError):
        maps_tool.geocode("Calle 1")
    assert llamadas["n"] == (3 if se_reintenta else 1)


def test_un_corte_de_red_se_reintenta(maps_live, monkeypatch) -> None:
    llamadas = {"n": 0}

    def _get(url, params=None, timeout=None):
        llamadas["n"] += 1
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(httpx, "get", _get)
    with pytest.raises(ExternalApiError, match="red"):
        maps_tool.geocode("Calle 1")
    assert llamadas["n"] == 3


def test_over_query_limit_se_reintenta(maps_live, monkeypatch) -> None:
    """Google devuelve 200 con el problema dentro del cuerpo."""
    llamadas = {"n": 0}

    def _get(url, params=None, timeout=None):
        llamadas["n"] += 1
        return respuesta(url, {"status": "OVER_QUERY_LIMIT", "results": []})

    monkeypatch.setattr(httpx, "get", _get)
    with pytest.raises(ExternalApiError, match="OVER_QUERY_LIMIT"):
        maps_tool.geocode("Calle 1")
    assert llamadas["n"] == 3


def test_request_denied_no_se_reintenta(maps_live, monkeypatch) -> None:
    """La clave esta mal: insistir no la arregla. Que lo vea una persona."""
    llamadas = {"n": 0}

    def _get(url, params=None, timeout=None):
        llamadas["n"] += 1
        return respuesta(url, {"status": "REQUEST_DENIED", "results": []})

    monkeypatch.setattr(httpx, "get", _get)
    salida = maps_tool.geocode("Calle 1")   # no lanza: lo evalua el agente
    assert salida["status"] == "REQUEST_DENIED"
    assert llamadas["n"] == 1


def test_una_respuesta_buena_no_reintenta(maps_live, monkeypatch) -> None:
    llamadas = {"n": 0}

    def _get(url, params=None, timeout=None):
        llamadas["n"] += 1
        return respuesta(url, {"status": "ZERO_RESULTS", "results": []})

    monkeypatch.setattr(httpx, "get", _get)
    maps_tool.geocode("Calle 1")
    assert llamadas["n"] == 1


# ---------------------------------------------------------------------------
# Las escrituras NO se reintentan
# ---------------------------------------------------------------------------
def test_dropi_no_se_reintenta(monkeypatch) -> None:
    """Un reintento podria despachar la misma mercancia dos veces."""
    llamadas = {"n": 0}

    def _crear(payload):
        llamadas["n"] += 1
        raise ExternalApiError("Dropi", "timeout", transient=True)

    monkeypatch.setattr(dropi_tool, "mock_create_order", _crear)
    with pytest.raises(ExternalApiError):
        dropi_tool.create_order({"shopify_reference": "X", "phone": "+57"})
    assert llamadas["n"] == 1


def test_whatsapp_no_se_reintenta(monkeypatch) -> None:
    """Un reintento le llegaria dos veces al cliente."""
    monkeypatch.setitem(whatsapp_tool.MOCK_SEND_FAILURE, "+573000000000", "timeout")
    llamadas = {"n": 0}
    original = whatsapp_tool.ExternalApiError

    class Contador(original):  # type: ignore[misc, valid-type]
        def __init__(self, *a, **k):
            llamadas["n"] += 1
            super().__init__(*a, **k)

    monkeypatch.setattr(whatsapp_tool, "ExternalApiError", Contador)
    with pytest.raises(original):
        whatsapp_tool.send_message("+573000000000", "hola")
    assert llamadas["n"] == 1


# ---------------------------------------------------------------------------
# Lo que ve el humano cuando se agotan
# ---------------------------------------------------------------------------
def test_el_escalamiento_dice_cuantas_veces_se_intento() -> None:
    """Para que quien lo revise sepa que no fue un tropiezo aislado."""
    from factories import make_order
    from novamarket.agents.verification import verify_address

    resultado = verify_address(
        {"order": make_order(address="Avenida Quebrada Seca # 20-11", address_extra="")}
    )
    peticion = resultado["human_request"]
    assert peticion["context"]["intentos_automaticos"] == 3
    assert "3 intentos" in peticion["question"]
