"""Constructores de datos para los tests."""

from __future__ import annotations

from typing import Any


def make_order(**overrides: Any) -> dict[str, Any]:
    """Pedido normalizado valido. Se sobreescribe lo que cada test necesite."""
    order: dict[str, Any] = {
        "order_id": "T-1",
        "order_number": 1,
        "scenario": "test",
        "customer_name": "Test User",
        "first_name": "Test",
        "last_name": "User",
        "phone": "+573000000000",
        "address": "Calle 1 # 2-3",
        "address_extra": "",
        "city": "Bucaramanga",
        "province": "Santander",
        "country_code": "CO",
        "zip": "680001",
        "currency": "COP",
        "total": "100000.00",
        "line_items": [
            {
                "sku": "S-1",
                "title": "Item de prueba",
                "quantity": 1,
                "price": "100000.00",
                "variant_id": "v-1",
            }
        ],
    }
    order.update(overrides)
    return order


def geo_response(
    location_type: str = "ROOFTOP",
    city: str = "Bucaramanga",
    country: str = "CO",
    partial: bool = False,
    status: str = "OK",
    count: int = 1,
) -> dict[str, Any]:
    """Respuesta con la forma nativa de la Geocoding API de Google."""
    result: dict[str, Any] = {
        "formatted_address": "Direccion normalizada por Google, {0}".format(city),
        "place_id": "place-test",
        "geometry": {"location": {"lat": 1.0, "lng": 2.0}, "location_type": location_type},
        "address_components": [
            {"long_name": city, "short_name": city, "types": ["locality", "political"]},
            {"long_name": country, "short_name": country, "types": ["country", "political"]},
        ],
        "types": ["street_address"],
    }
    if partial:
        result["partial_match"] = True
    return {"status": status, "results": [dict(result) for _ in range(count)]}


def verified_geo(city: str = "Bucaramanga") -> dict[str, Any]:
    """Salida del Agente de Verificacion para un caso aprobado."""
    return {
        "formatted_address": "Cra. 27 #36-14, {0}, Colombia".format(city),
        "place_id": "place-test",
        "location": {"lat": 1.0, "lng": 2.0},
        "location_type": "ROOFTOP",
        "verified_city": city,
        "country": "CO",
        "partial_match": False,
    }


def confirmed_contact(reply: str = "Si, confirmo") -> dict[str, Any]:
    """Salida del Agente Concierge para un caso confirmado."""
    return {
        "channel": "whatsapp",
        "phone": "+573000000000",
        "reply": reply,
        "verdict": "CONFIRMADO",
        "attempts": 1,
        "confirmed_at": "2026-09-02T12:00:00-05:00",
        "confirmed_by": "CLIENTE",
        "confirmed_address": "Cra. 27 #36-14, Bucaramanga, Colombia",
    }
