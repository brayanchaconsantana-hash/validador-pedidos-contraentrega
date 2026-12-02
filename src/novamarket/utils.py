"""Utilidades de texto compartidas."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo


def strip_accents(text: str) -> str:
    """Quita tildes y dieresis: 'Medellín' -> 'Medellin'."""
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def normalize(text: str) -> str:
    """Normaliza para comparar: sin tildes, minusculas, espacios colapsados."""
    return re.sub(r"\s+", " ", strip_accents(str(text or "")).lower()).strip()


def slug_city(city: str) -> str:
    """Normaliza un nombre de ciudad quitando puntuacion."""
    return re.sub(r"[^a-z ]", "", normalize(city)).strip()


def to_local(value: Any, tz_name: str = "America/Bogota") -> str:
    """Formatea una fecha en la zona horaria del negocio.

    Internamente todo se guarda en UTC, que es lo correcto para comparar y
    ordenar. Pero mostrarlo asi confunde a quien esta de guardia: en Colombia
    son cinco horas de diferencia, y un "vence a las 03:04" en realidad son
    las 22:04 del dia anterior.

    Si falta la base de datos de zonas horarias (en Windows viene del paquete
    `tzdata`), devuelve la hora UTC en vez de reventar: es preferible una
    hora rara a una bandeja que no abre.
    """
    if not value:
        return ""

    momento = value
    if isinstance(value, str):
        try:
            momento = datetime.fromisoformat(value)
        except ValueError:
            return value
    if not isinstance(momento, datetime):
        return str(value)

    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)

    try:
        momento = momento.astimezone(ZoneInfo(tz_name))
    except Exception:  # noqa: BLE001 - sin tzdata, mejor UTC que un error
        pass
    return momento.strftime("%d/%m %H:%M")


def normalize_phone(raw: str, default_country: str = "57") -> str:
    """Lleva un telefono a formato E.164: '+573114567890'.

    Hace falta porque cada fuente escribe el numero distinto y si no coinciden
    exactamente, el mensaje entrante no encuentra su pedido y el cliente queda
    esperando para siempre:

        Shopify   -> '+57 311 456 7890'  o  '3114567890'
        WhatsApp  -> '573114567890'      (sin '+', en el campo `from`)

    Un numero de 10 digitos que empieza por 3 se asume celular colombiano y se
    le antepone el indicativo. Cualquier otro largo se deja como esta: es
    preferible no encontrar el pedido a enrutarlo al cliente equivocado.
    """
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits:
        return ""
    if len(digits) == 10 and digits.startswith("3"):
        digits = default_country + digits
    return "+" + digits
