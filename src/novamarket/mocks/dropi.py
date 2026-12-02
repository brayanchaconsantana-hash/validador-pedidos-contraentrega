"""Respuestas simuladas de la API de Dropi."""

from __future__ import annotations

import hashlib
from typing import Any

# Mapa ciudad -> city_id de Dropi.
# En produccion esto se resuelve contra el endpoint de ciudades de Dropi.
# NUNCA se inventa un id: si la ciudad no esta, el Agente Logistico escala
# a un humano en vez de mandar el pedido a una ciudad equivocada.
MOCK_CITY_IDS: dict[str, int] = {
    "bucaramanga": 68001,
    "floridablanca": 68276,
    "giron": 68307,
    "piedecuesta": 68547,
    "bogota": 11001,
    "medellin": 5001,
    "cali": 76001,
}


def mock_create_order(payload: dict[str, Any]) -> dict[str, Any]:
    """Simula POST /orders de Dropi devolviendo un id determinista."""
    seed = "{0}|{1}".format(payload.get("shopify_reference"), payload.get("phone"))
    suffix = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8].upper()
    return {
        "isSuccess": True,
        "message": "Orden creada correctamente",
        "objects": {
            "id": "DROPI-" + suffix,
            "status": "PENDIENTE",
            "guide_number": None,
        },
    }
