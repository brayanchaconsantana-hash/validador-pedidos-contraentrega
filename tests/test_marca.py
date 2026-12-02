"""La marca sale de la configuracion, no escrita dentro del codigo.

El negocio se llamo Novamarket y hoy se llama Veltrovo, porque ese fue el
nombre que quedo matriculado en la Camara de Comercio. Cambiarlo obligo a
tocar tres sitios distintos, y uno de ellos —la nota que lee el
domiciliario— no se ve desde ninguna pantalla del sistema.

Estos casos existen para que el proximo cambio sea una linea del `.env` y no
una caceria. Si alguien vuelve a escribir el nombre dentro de un mensaje,
`test_cambiar_la_marca_cambia_los_tres_textos` falla.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket.config import settings
from novamarket.tools import dropi, whatsapp

PEDIDO = {
    "first_name": "Laura",
    "order_id": "NM-1001",
    "total": "129900.00",
    "currency": "COP",
    "address": "Calle 8 #22-57",
    "city": "Bucaramanga",
    "province": "Santander",
    "zip": "680001",
    "phone": "+573001234567",
    "last_name": "Jaimes",
    "line_items": [{"title": "Crispetera", "quantity": 1, "sku": "X", "price": "129900"}],
}

GEO = {
    "formatted_address": "Cl. 8 #22-57, Bucaramanga, Santander, Colombia",
    "location": {"lat": 7.1, "lng": -73.1},
    "location_type": "ROOFTOP",
    "place_id": "abc",
    "verified_city": "Bucaramanga",
}

CONTACTO = {"confirmed_at": "2026-10-07T10:00:00-05:00", "reply": "Si, confirmo"}


def _los_tres_textos() -> list[str]:
    """Los tres sitios donde alguien de fuera ve el nombre del negocio."""
    return [
        whatsapp.build_confirmation_message(PEDIDO, GEO),
        whatsapp.build_reminder_message(PEDIDO),
        dropi.build_payload(PEDIDO, GEO, CONTACTO, city_id=68001)["notes"],
    ]


# ---------------------------------------------------------------------------
def test_los_tres_textos_llevan_la_marca_configurada() -> None:
    for texto in _los_tres_textos():
        assert settings.nombre_comercial in texto


def test_la_marca_de_hoy_es_la_matriculada() -> None:
    """Veltrovo es el nombre que quedo en la Camara de Comercio.

    Si alguien lo cambia sin querer, el cliente recibe un WhatsApp de un
    negocio que no es el que le va a tocar la puerta.
    """
    assert settings.nombre_comercial == "Veltrovo"


def test_cambiar_la_marca_cambia_los_tres_textos(monkeypatch) -> None:
    """El caso que importa: que el nombre no este escrito en ningun mensaje.

    Si alguien vuelve a incrustarlo, aqui aparece el viejo junto al nuevo.
    """
    otra = replace(settings, nombre_comercial="PruebaDeMarca")
    monkeypatch.setattr(whatsapp, "settings", otra)
    monkeypatch.setattr(dropi, "settings", otra)

    for texto in _los_tres_textos():
        assert "PruebaDeMarca" in texto
        assert "Veltrovo" not in texto, "quedo un nombre escrito a mano"
        assert "Novamarket" not in texto, "quedo el nombre viejo escrito a mano"


def test_la_nota_del_domiciliario_empieza_por_la_marca() -> None:
    """Es lo primero que lee quien entrega. Tiene que decir de quien viene."""
    nota = dropi.build_payload(PEDIDO, GEO, CONTACTO, city_id=68001)["notes"]
    assert nota.startswith(settings.nombre_comercial)


@pytest.mark.parametrize("viejo", ["Novamarket", "Novarmarket"])
def test_no_queda_rastro_del_nombre_viejo(viejo) -> None:
    for texto in _los_tres_textos():
        assert viejo not in texto
