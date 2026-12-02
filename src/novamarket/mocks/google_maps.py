"""Respuestas simuladas de la Google Maps Geocoding API.

La forma del payload replica la respuesta real de la API
(`status`, `results[].geometry.location_type`, `address_components`,
`partial_match`) para que sustituir este mock por el cliente real no obligue
a tocar la logica del Agente de Verificacion.
"""

from __future__ import annotations

from typing import Any


def _components(street: str, city: str, dept: str, country: str = "CO") -> list[dict[str, Any]]:
    return [
        {"long_name": street, "short_name": street, "types": ["route"]},
        {"long_name": city, "short_name": city, "types": ["locality", "political"]},
        {
            "long_name": dept,
            "short_name": dept,
            "types": ["administrative_area_level_1", "political"],
        },
        {"long_name": "Colombia", "short_name": country, "types": ["country", "political"]},
    ]


# Clave: direccion en una sola linea, en minusculas y sin espacios sobrantes.
MOCK_GEOCODE: dict[str, dict[str, Any]] = {
    # NM-1001 -> ROOFTOP en la ciudad correcta. Debe pasar la compuerta.
    "carrera 27 # 36-14, apto 502, bucaramanga, santander, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Cra. 27 #36-14, Bucaramanga, Santander, Colombia",
                "place_id": "ChIJmock0001BucaramangaCra27",
                "geometry": {
                    "location": {"lat": 7.11539, "lng": -73.11989},
                    "location_type": "ROOFTOP",
                },
                "address_components": _components("Carrera 27", "Bucaramanga", "Santander"),
                "types": ["street_address"],
            }
        ],
    },
    # NM-1002 -> direccion inventada: Google no encuentra nada.
    "calle falsa 123, springfield, santander, co": {"status": "ZERO_RESULTS", "results": []},
    # NM-1003 -> solo el barrio: centroide de poligono, no una vivienda.
    "barrio provenza, cerca al parque, bucaramanga, santander, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Provenza, Bucaramanga, Santander, Colombia",
                "place_id": "ChIJmock0003Provenza",
                "geometry": {
                    "location": {"lat": 7.08321, "lng": -73.10744},
                    "location_type": "APPROXIMATE",
                },
                "address_components": _components("Provenza", "Bucaramanga", "Santander"),
                "types": ["neighborhood", "political"],
                "partial_match": True,
            }
        ],
    },
    # NM-1004 -> direccion valida en Bogota. El corte llega despues, por WhatsApp.
    "calle 105 # 14-32, casa 3, bogota, cundinamarca, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Cl. 105 #14-32, Bogota, Colombia",
                "place_id": "ChIJmock0004BogotaCl105",
                "geometry": {
                    "location": {"lat": 4.69512, "lng": -74.04187},
                    "location_type": "ROOFTOP",
                },
                "address_components": _components("Calle 105", "Bogota", "Cundinamarca"),
                "types": ["street_address"],
            }
        ],
    },
    # NM-1005 -> direccion valida; el cliente nunca contesta.
    "carrera 33 # 45-21, bucaramanga, santander, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Cra. 33 #45-21, Bucaramanga, Santander, Colombia",
                "place_id": "ChIJmock0005BucaramangaCra33",
                "geometry": {
                    "location": {"lat": 7.11876, "lng": -73.11223},
                    "location_type": "ROOFTOP",
                },
                "address_components": _components("Carrera 33", "Bucaramanga", "Santander"),
                "types": ["street_address"],
            }
        ],
    },
    # NM-1006 -> misma torre del 1001, otro apto (se usa tras resolver el HITL).
    "carrera 27 # 36-14, apto 201, bucaramanga, santander, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Cra. 27 #36-14, Bucaramanga, Santander, Colombia",
                "place_id": "ChIJmock0006BucaramangaCra27",
                "geometry": {
                    "location": {"lat": 7.11539, "lng": -73.11989},
                    "location_type": "ROOFTOP",
                },
                "address_components": _components("Carrera 27", "Bucaramanga", "Santander"),
                "types": ["street_address"],
            }
        ],
    },
    # NM-1008 -> el cliente escribio Medellin pero la direccion es de Bogota.
    "carrera 7 # 71-21, torre b of. 902, medellin, antioquia, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Cra. 7 #71-21, Bogota, Colombia",
                "place_id": "ChIJmock0008BogotaCra7",
                "geometry": {
                    "location": {"lat": 4.65331, "lng": -74.05612},
                    "location_type": "ROOFTOP",
                },
                "address_components": _components("Carrera 7", "Bogota", "Cundinamarca"),
                "types": ["street_address"],
            }
        ],
    },
    # NM-1009 -> precision maxima y ciudad correcta, pero Google no logro
    # encajar "Torre 2 Apto 301" y marca partial_match. Este caso salio de
    # medir con direcciones colombianas reales: la casa existe, el complemento
    # sobra. Ni aceptar ni rechazar: lo mira una persona.
    "carrera 15 # 100-43, torre 2 apto 301, bogota, cundinamarca, co": {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Cra. 15 #100-43, Bogota, Colombia",
                "place_id": "ChIJmock0009BogotaCra15",
                "geometry": {
                    "location": {"lat": 4.68412, "lng": -74.04903},
                    "location_type": "ROOFTOP",
                },
                "address_components": _components("Carrera 15", "Bogota", "Cundinamarca"),
                "types": ["street_address"],
                "partial_match": True,
            }
        ],
    },
}

# Direcciones que simulan una caida de la API: fuerzan Human-in-the-Loop.
MOCK_API_FAILURE: dict[str, str] = {
    "avenida quebrada seca # 20-11, bucaramanga, santander, co": (
        "HTTP 500 - Internal Server Error (Geocoding API)"
    )
}
