"""Adaptador de la Google Maps Geocoding API.

Dos modos, elegidos por `NOVAMARKET_LIVE`:

    mock  (por defecto)  -> responde desde `mocks/google_maps.py`
    live  (con "maps")   -> llama a la API real

El contrato es el payload nativo de Google en los dos casos, asi que el
Agente de Verificacion no sabe ni le importa cual esta activo.

Geocodificar es la integracion mas segura para conectar primero: es de solo
lectura, no le escribe a nadie y no tiene efectos secundarios. Si algo sale
mal, lo peor que pasa es que un pedido se detenga o escale a un humano.
"""

from __future__ import annotations

from typing import Any

from ..config import settings
from ..mocks.google_maps import MOCK_API_FAILURE, MOCK_GEOCODE
from ..utils import normalize
from .base import ExternalApiError, retry_call

SERVICE = "GoogleMaps"
GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
TIMEOUT_SECONDS = 10.0

#: Respuestas de Google que se curan solas: son de carga o de cuota, no de
#: la peticion. REQUEST_DENIED o INVALID_REQUEST no se arreglan reintentando.
TRANSIENT_STATUSES = frozenset({"OVER_QUERY_LIMIT", "UNKNOWN_ERROR"})


def geocode(address_line: str) -> dict[str, Any]:
    """Geocodifica una direccion.

    Devuelve el payload crudo de Google. Lanza `ExternalApiError` si el
    servicio falla; el llamador NUNCA debe tratar ese error como
    "direccion invalida" ni como "direccion valida": debe escalar.
    """
    if settings.is_live("maps"):
        return retry_call(lambda: _geocode_live(address_line))
    return retry_call(lambda: _geocode_mock(address_line))


def _geocode_mock(address_line: str) -> dict[str, Any]:
    key = normalize(address_line)

    if key in MOCK_API_FAILURE:
        # Un 500 simulado es pasajero: se reintenta y, si persiste, escala.
        raise ExternalApiError(SERVICE, MOCK_API_FAILURE[key], transient=True)

    response = MOCK_GEOCODE.get(key)
    if response is None:
        # No esta en el mock: se comporta como una direccion inexistente,
        # que es lo mismo que devolveria Google ante un texto sin sentido.
        return {"status": "ZERO_RESULTS", "results": []}

    return response


def _geocode_live(address_line: str) -> dict[str, Any]:
    """Llamada real. La clave no aparece en ningun log ni en las excepciones."""
    if not settings.google_maps_api_key:
        raise ExternalApiError(
            SERVICE,
            "'maps' esta en NOVAMARKET_LIVE pero falta GOOGLE_MAPS_API_KEY",
        )

    import httpx  # import perezoso: el modo mock no necesita la dependencia

    params: dict[str, str] = {
        "address": address_line,
        "key": settings.google_maps_api_key,
        "language": "es",
    }
    # Restringe la busqueda a los paises donde operamos. Sin esto, una
    # direccion colombiana ambigua puede resolverse en otro pais.
    if settings.allowed_countries:
        params["components"] = "|".join(
            "country:{0}".format(code) for code in settings.allowed_countries
        )

    try:
        response = httpx.get(GEOCODE_URL, params=params, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        datos = response.json()
    except httpx.HTTPStatusError as exc:
        codigo = exc.response.status_code
        # 5xx y 429 son del lado de Google o de cuota: se reintentan.
        # Un 400 o un 403 significan peticion o clave mal: no se curan solos.
        raise ExternalApiError(
            SERVICE,
            "HTTP {0}".format(codigo),
            transient=codigo >= 500 or codigo == 429,
        ) from exc
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            SERVICE, "fallo de red: {0}".format(type(exc).__name__), transient=True
        ) from exc
    except ValueError as exc:  # respuesta que no es JSON
        raise ExternalApiError(SERVICE, "respuesta ilegible", transient=True) from exc

    # Google responde 200 con el problema dentro del cuerpo.
    if datos.get("status") in TRANSIENT_STATUSES:
        raise ExternalApiError(SERVICE, str(datos.get("status")), transient=True)
    return datos


def extract_component(result: dict[str, Any], component_type: str) -> str:
    """Lee un `address_component` del resultado (locality, country, etc.)."""
    for comp in result.get("address_components", []):
        if component_type in comp.get("types", []):
            return comp.get("short_name") or comp.get("long_name") or ""
    return ""
