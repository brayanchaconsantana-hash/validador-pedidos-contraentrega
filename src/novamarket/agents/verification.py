"""AGENTE DE VERIFICACION (Google Maps Geocoding).

Compuerta #1 contra ventas ficticias. Responde una sola pregunta:
la direccion existe Y es lo bastante precisa para que un domiciliario
llegue a una puerta?

Que se rechaza y por que:
  - ZERO_RESULTS        -> la direccion no existe.
  - GEOMETRIC_CENTER    -> es el centro de una via, no un inmueble.
  - APPROXIMATE         -> es el centroide de un barrio o ciudad.
  - partial_match       -> Google adivino; para contra entrega es inaceptable.
  - pais no habilitado  -> fuera de la zona de operacion.
  - ciudad distinta     -> el pedido dice Medellin y geocodifica en Bogota.
  - varios resultados   -> direccion ambigua: la resuelve un humano.

Una falla de la API NO es un "no": se escala a un humano.

La regla vive en `evaluate_result`, separada del nodo del grafo, para que la
herramienta de calibracion (`main.py --calibrar`) pueda medir el umbral con
direcciones reales aplicando EXACTAMENTE el mismo criterio. Si la regla
estuviera embebida en el nodo, la calibracion mediria otra cosa.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from ..config import settings
from ..state import ApproveAction, HaltReason, HumanRequestKind, OrderState, OrderStatus
from ..tools import google_maps as gmaps
from ..tools import shopify
from ..tools.base import ExternalApiError
from ..utils import slug_city
from ._common import emit, escalate, halt

AGENT = "VERIFICACION"
NODE = "verify_address"


def describe_result(result: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    """Extrae de un resultado de Google lo que le importa a la compuerta."""
    geometry = result.get("geometry") or {}
    return {
        "formatted_address": result.get("formatted_address", ""),
        "place_id": result.get("place_id", ""),
        "location": geometry.get("location", {}),
        "location_type": geometry.get("location_type", ""),
        "verified_city": gmaps.extract_component(result, "locality"),
        "country": gmaps.extract_component(result, "country").upper(),
        "partial_match": bool(result.get("partial_match") or response.get("partial_match")),
    }


class GateOutcome(str, Enum):
    """Los tres finales posibles de la compuerta #1."""

    ACCEPT = "ACEPTAR"
    REVIEW = "REVISAR"
    HALT = "DETENER"


@dataclass(frozen=True)
class Verdict:
    outcome: GateOutcome
    reason: HaltReason | None = None

    @property
    def accepted(self) -> bool:
        return self.outcome is GateOutcome.ACCEPT


def evaluate_result(geo: dict[str, Any], declared_city: str) -> Verdict:
    """Aplica la compuerta a una direccion ya geocodificada.

    Funcion pura: sin efectos secundarios y sin tocar el estado del grafo.
    Es la misma que usa `main.py --calibrar`, para que medir el umbral y
    aplicarlo no puedan desincronizarse.
    """
    if geo["location_type"] not in settings.accepted_location_types:
        return Verdict(GateOutcome.HALT, HaltReason.ADDRESS_IMPRECISE)
    if geo["country"] not in settings.allowed_countries:
        return Verdict(GateOutcome.HALT, HaltReason.ADDRESS_COUNTRY_NOT_ALLOWED)
    if settings.require_city_match and slug_city(geo["verified_city"]) != slug_city(declared_city):
        return Verdict(GateOutcome.HALT, HaltReason.ADDRESS_CITY_MISMATCH)

    # `partial_match` se evalua AL FINAL, a proposito: solo dice algo cuando
    # todo lo demas ya cuadra. Si la ciudad no coincide, manda la ciudad.
    if geo["partial_match"]:
        politica = settings.partial_match_policy
        if politica == "detener":
            return Verdict(GateOutcome.HALT, HaltReason.ADDRESS_PARTIAL_MATCH)
        if politica != "aceptar":
            # "revisar" y tambien cualquier valor mal escrito: ante una
            # configuracion que no entiendo, decide una persona.
            return Verdict(GateOutcome.REVIEW, HaltReason.ADDRESS_PARTIAL_MATCH)

    return Verdict(GateOutcome.ACCEPT)


_MOTIVOS = {
    HaltReason.ADDRESS_IMPRECISE: (
        "Precision '{location_type}' insuficiente (se exige {aceptadas}). "
        "No identifica un inmueble."
    ),
    HaltReason.ADDRESS_PARTIAL_MATCH: (
        "Google marco partial_match: hubo parte de lo escrito que no logro "
        "encajar (un complemento, un barrio, o el numero exacto)."
    ),
    HaltReason.ADDRESS_COUNTRY_NOT_ALLOWED: (
        "La direccion esta en '{country}' y solo operamos en {paises}."
    ),
    HaltReason.ADDRESS_CITY_MISMATCH: (
        "El pedido dice '{declarada}' pero la direccion geocodifica en "
        "'{verified_city}'. Indicador tipico de dato falso."
    ),
}


def explain(reason: HaltReason, geo: dict[str, Any], declared_city: str) -> str:
    return _MOTIVOS[reason].format(
        aceptadas=" o ".join(settings.accepted_location_types),
        paises=", ".join(settings.allowed_countries),
        declarada=declared_city,
        location_type=geo.get("location_type") or "?",
        country=geo.get("country") or "?",
        verified_city=geo.get("verified_city") or "?",
    )


def verify_address(state: OrderState) -> dict[str, Any]:
    order = state["order"]
    address_line = shopify.full_address_line(order)

    audit = [
        emit(
            AGENT,
            OrderStatus.VERIFYING_ADDRESS.value,
            'Geocodificando: "{0}"'.format(address_line),
            "wait",
        )
    ]

    # --- Llamada a la API --------------------------------------------------
    try:
        response = gmaps.geocode(address_line)
    except ExternalApiError as exc:
        veces = (
            " tras {0} intentos".format(exc.attempts) if getattr(exc, "attempts", 1) > 1 else ""
        )
        result = escalate(
            AGENT,
            HumanRequestKind.API_FAILURE,
            "Google Maps fallo{0} ({1}). Reintento o detengo el pedido?".format(
                veces, exc.detail
            ),
            resume_to=NODE,
            options=["reintentar", "detener"],
            context={
                "direccion": address_line,
                "error": exc.detail,
                "intentos_automaticos": getattr(exc, "attempts", 1),
            },
        )
        result["audit"] = audit + result["audit"]
        return result

    status = response.get("status")
    results = response.get("results") or []

    # --- La direccion no existe -------------------------------------------
    if status == "ZERO_RESULTS" or not results:
        stop = halt(
            AGENT,
            HaltReason.ADDRESS_NOT_FOUND,
            'Google Maps no encontro "{0}". Direccion inexistente.'.format(address_line),
        )
        stop["audit"] = audit + stop["audit"]
        return stop

    # --- Cualquier otro status distinto de OK es una falla del servicio ----
    if status != "OK":
        result = escalate(
            AGENT,
            HumanRequestKind.API_FAILURE,
            "Google Maps respondio status={0}. Reintento o detengo?".format(status),
            resume_to=NODE,
            options=["reintentar", "detener"],
            context={"direccion": address_line, "status": status},
        )
        result["audit"] = audit + result["audit"]
        return result

    geo = describe_result(results[0], response)

    # --- Direccion ambigua: mas de un candidato ---------------------------
    if len(results) > 1:
        result = escalate(
            AGENT,
            HumanRequestKind.LOGIC_EXCEPTION,
            "Google devolvio {0} ubicaciones distintas para la misma direccion. "
            "Apruebo la primera o detengo?".format(len(results)),
            # Al aprobar se sigue hacia el Concierge: volver a geocodificar
            # daria el mismo empate y escalaria en bucle.
            resume_to="concierge_send",
            options=["aprobar", "detener"],
            approve_action=ApproveAction.ACCEPT_ADDRESS.value,
            context={"candidatos": [r.get("formatted_address") for r in results]},
        )
        result["geo"] = geo
        result["audit"] = audit + result["audit"]
        return result

    audit.append(
        emit(
            AGENT,
            "GEOCODIFICADO",
            'Google devolvio: "{0}" [{1}]'.format(geo["formatted_address"], geo["location_type"]),
        )
    )

    # --- La compuerta ------------------------------------------------------
    verdict = evaluate_result(geo, order["city"])

    if verdict.outcome is GateOutcome.HALT:
        stop = halt(AGENT, verdict.reason, explain(verdict.reason, geo, order["city"]))
        stop["audit"] = audit + stop["audit"]
        return stop

    if verdict.outcome is GateOutcome.REVIEW:
        # Ni aceptar ni rechazar: los datos no alcanzan para decidir solo.
        # Escalar no rompe "Cero Ventas Ficticias" porque nada se despacha
        # sin que una persona lo apruebe.
        result = escalate(
            AGENT,
            HumanRequestKind.LOGIC_EXCEPTION,
            "{0} La direccion es de la ciudad correcta y con precision "
            "suficiente. Apruebo o detengo?".format(
                explain(verdict.reason, geo, order["city"])
            ),
            resume_to="concierge_send",
            options=["aprobar", "detener"],
            approve_action=ApproveAction.ACCEPT_ADDRESS.value,
            context={
                "escrita_por_el_cliente": address_line,
                "encontrada_por_google": geo["formatted_address"],
                "precision": geo["location_type"],
                "ciudad_verificada": geo["verified_city"],
            },
        )
        result["geo"] = geo
        result["audit"] = audit + result["audit"]
        return result

    audit.append(
        emit(
            AGENT,
            OrderStatus.ADDRESS_VERIFIED.value,
            "Direccion REAL y PRECISA. Delegando al Agente Concierge.",
            "ok",
        )
    )
    return {
        "geo": geo,
        "address_verified": True,
        "status": OrderStatus.ADDRESS_VERIFIED.value,
        "human_request": None,
        "audit": audit,
    }
