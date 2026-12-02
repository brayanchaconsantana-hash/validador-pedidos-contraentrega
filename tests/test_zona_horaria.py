"""Fechas mostradas en la zona horaria del negocio.

Internamente todo se guarda en UTC, que es lo correcto para comparar. Pero
mostrarlo asi confunde: en Colombia son cinco horas de diferencia, y un
"vence a las 03:04" en realidad son las 22:04 del dia anterior.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from novamarket.utils import to_local


def test_convierte_de_utc_a_bogota() -> None:
    """Colombia es UTC-5, todo el ano (no hay horario de verano)."""
    assert to_local("2026-09-04T03:04:51", "America/Bogota") == "03/09 22:04"


def test_una_fecha_con_zona_se_respeta() -> None:
    momento = datetime(2026, 9, 4, 3, 4, tzinfo=timezone.utc)
    assert to_local(momento, "America/Bogota") == "03/09 22:04"


def test_el_dia_cambia_al_convertir() -> None:
    """El caso que mas confunde: la hora UTC cae en el dia siguiente."""
    assert to_local("2026-09-05T02:00:00", "America/Bogota").startswith("04/09")


@pytest.mark.parametrize("vacio", ["", None])
def test_una_fecha_vacia_no_rompe(vacio) -> None:
    assert to_local(vacio, "America/Bogota") == ""


def test_una_fecha_ilegible_se_devuelve_tal_cual() -> None:
    """Mejor mostrar el texto raro que tumbar la bandeja."""
    assert to_local("no es una fecha", "America/Bogota") == "no es una fecha"


def test_una_zona_inexistente_no_rompe() -> None:
    """Sin la base de datos de zonas, mejor UTC que un error."""
    salida = to_local("2026-09-04T03:04:51", "Zona/Inventada")
    assert salida == "04/09 03:04"


def test_otras_zonas_funcionan() -> None:
    """La zona es configurable: el sistema no asume Colombia."""
    assert to_local("2026-09-04T03:04:51", "America/Mexico_City").startswith("03/09")
    assert to_local("2026-09-04T03:04:51", "UTC") == "04/09 03:04"
