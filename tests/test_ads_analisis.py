"""El informe completo: gasto de Meta cruzado con ventas verificadas.

Lo que se comprueba aqui es sobre todo que los dos numeros NO se confundan:
el que Meta te ensena y el que de verdad pagas por una venta entregable.
"""

from __future__ import annotations

import pytest
from novamarket.ads.analisis import Informe, analizar
from novamarket.ads.reglas import Umbrales, Veredicto
from novamarket.ads.union import SIN_ATRIBUIR

UMBRALES = Umbrales(
    margen_por_venta=59_900.0,     # los de la crispetera
    tope_sin_venta=119_800.0,
    dias_minimos=2,
    gasto_minimo=50_000.0,
)


def fila(id_, gasto, ventas_meta, dias=5, nombre=None, activo=True):
    return {
        "id": id_,
        "nombre": nombre or ("Conjunto " + id_),
        "gasto": gasto,
        "ventas_meta": ventas_meta,
        "dias_activo": dias,
        "activo": activo,
    }


# ---------------------------------------------------------------------------
# El caso que justifica todo
# ---------------------------------------------------------------------------
def test_los_dos_numeros_no_se_confunden() -> None:
    """Meta diria 20.000 por venta. La realidad son 100.000."""
    informe = analizar([fila("A", 200_000, 10)], {"A": 2}, UMBRALES)

    assert informe.costo_aparente_por_venta == 20_000
    assert informe.costo_real_por_venta == 100_000
    assert informe.para_apagar, "con esas cifras hay que apagarlo"


def test_un_conjunto_que_meta_no_reporta_en_las_confirmadas_cuenta_cero() -> None:
    """Gasto y no trajo nada entregable. No es 'sin datos', es cero."""
    informe = analizar([fila("A", 150_000, 5)], {}, UMBRALES)

    a = informe.analisis[0]
    assert a.rendimiento.ventas_confirmadas == 0
    assert a.decision.veredicto is Veredicto.MATAR


# ---------------------------------------------------------------------------
# Separar lo bueno de lo malo
# ---------------------------------------------------------------------------
def test_separa_lo_que_se_apaga_de_lo_que_sigue() -> None:
    informe = analizar(
        [
            fila("BUENO", 100_000, 5),
            fila("MALO", 200_000, 8),
            fila("NUEVO", 20_000, 0, dias=1),
        ],
        {"BUENO": 4, "MALO": 1},
        UMBRALES,
    )

    assert [a.rendimiento.id for a in informe.para_apagar] == ["MALO"]
    assert [a.rendimiento.id for a in informe.por_veredicto(Veredicto.DEJAR)] == ["BUENO"]
    assert [a.rendimiento.id for a in informe.por_veredicto(Veredicto.ESPERAR)] == ["NUEVO"]


def test_dice_cuanto_gasto_se_detiene() -> None:
    """Lo que el Guardian deja de gastarte si le haces caso."""
    informe = analizar(
        [fila("MALO", 200_000, 8), fila("BUENO", 100_000, 5)],
        {"MALO": 1, "BUENO": 4},
        UMBRALES,
    )
    assert informe.gasto_que_se_detiene == 200_000


# ---------------------------------------------------------------------------
# Las ventas que ningun anuncio trajo
# ---------------------------------------------------------------------------
def test_las_ventas_sin_atribuir_van_aparte() -> None:
    """No son un error: hay ventas que llegan sin pasar por un anuncio.

    Metersela a un conjunto lo haria ver rentable sin serlo.
    """
    informe = analizar([fila("A", 100_000, 3)], {"A": 3, SIN_ATRIBUIR: 5}, UMBRALES)

    assert informe.ventas_sin_atribuir == 5
    assert informe.ventas_confirmadas == 3, "las sueltas no se le suman a ningun anuncio"


# ---------------------------------------------------------------------------
# Totales
# ---------------------------------------------------------------------------
def test_los_totales_suman_todos_los_conjuntos() -> None:
    informe = analizar(
        [fila("A", 100_000, 4), fila("B", 60_000, 2)], {"A": 3, "B": 2}, UMBRALES
    )
    assert informe.gasto_total == 160_000
    assert informe.ventas_confirmadas == 5
    assert informe.ventas_segun_meta == 6
    assert informe.costo_real_por_venta == 32_000


def test_sin_ventas_el_costo_no_se_sabe() -> None:
    informe = analizar([fila("A", 100_000, 0)], {}, UMBRALES)
    assert informe.costo_real_por_venta is None
    assert informe.costo_aparente_por_venta is None


def test_un_informe_vacio_no_rompe() -> None:
    informe = analizar([], {}, UMBRALES)
    assert informe.gasto_total == 0
    assert informe.costo_real_por_venta is None
    assert informe.para_apagar == []


# ---------------------------------------------------------------------------
# Datos sucios de Meta
# ---------------------------------------------------------------------------
def test_filas_incompletas_no_rompen() -> None:
    """Meta a veces omite campos cuando no hay actividad."""
    informe = analizar([{"id": "A"}], {}, UMBRALES)

    a = informe.analisis[0]
    assert a.rendimiento.gasto == 0
    assert a.rendimiento.nombre == "A", "sin nombre, se usa el id"
    assert a.decision.veredicto is Veredicto.ESPERAR


def test_la_tasa_de_confirmacion_por_conjunto() -> None:
    informe = analizar([fila("A", 200_000, 10)], {"A": 2}, UMBRALES)
    assert informe.analisis[0].tasa_de_confirmacion == 0.2


@pytest.mark.parametrize("veredicto", list(Veredicto))
def test_se_puede_filtrar_por_cualquier_veredicto(veredicto) -> None:
    informe = Informe()
    assert informe.por_veredicto(veredicto) == []


# ---------------------------------------------------------------------------
# Como se ve
# ---------------------------------------------------------------------------
def _pintar(informe, capsys) -> str:
    from novamarket.ads import consola

    capsys.readouterr()
    consola.mostrar(informe)
    return capsys.readouterr().out


def test_ensena_los_dos_costos_uno_al_lado_del_otro(capsys) -> None:
    """Es lo que hace ver el problema de un vistazo."""
    salida = _pintar(analizar([fila("A", 200_000, 10)], {"A": 2}, UMBRALES), capsys)

    assert "Segun Meta" in salida and "De verdad" in salida
    assert "$20.000" in salida, "el costo que Meta te ensenaria"
    assert "$100.000" in salida, "el que de verdad pagas"


def test_dice_cuanto_se_deja_de_gastar(capsys) -> None:
    salida = _pintar(analizar([fila("A", 200_000, 10)], {"A": 2}, UMBRALES), capsys)
    assert "$200.000" in salida
    assert "Nada se apaga solo" in salida, "que quede claro quien decide"


def test_explica_el_motivo_de_lo_que_hay_que_apagar(capsys) -> None:
    salida = _pintar(analizar([fila("A", 150_000, 5)], {}, UMBRALES), capsys)
    assert "MATAR" in salida
    assert "sin una sola venta confirmada" in salida


def test_no_explica_lo_que_va_bien(capsys) -> None:
    """Solo se detalla lo que hay que tocar; el resto es ruido."""
    salida = _pintar(analizar([fila("A", 100_000, 5)], {"A": 5}, UMBRALES), capsys)
    assert "DEJAR" in salida
    assert salida.count("Ganas") <= 1


def test_avisa_de_las_ventas_sin_atribuir(capsys) -> None:
    salida = _pintar(
        analizar([fila("A", 100_000, 3)], {"A": 3, SIN_ATRIBUIR: 4}, UMBRALES), capsys
    )
    assert "sin decir de que anuncio" in salida


def test_un_informe_vacio_lo_dice(capsys) -> None:
    assert "No hay conjuntos" in _pintar(analizar([], {}, UMBRALES), capsys)
