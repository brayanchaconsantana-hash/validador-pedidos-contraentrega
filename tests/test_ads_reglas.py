"""El Guardian de publicidad: cuando se apaga un anuncio y cuando no.

Estas reglas deciden sobre plata que ya se esta gastando. Los dos errores no
cuestan lo mismo:

  - Apagar algo que servia  -> se pierde una oportunidad.
  - Dejar correr algo malo  -> se pierde el dinero, todos los dias.

Por eso el sesgo es apagar, y por eso cada umbral tiene su caso.
"""

from __future__ import annotations

import pytest
from novamarket.ads.reglas import (
    Decision,
    Rendimiento,
    Umbrales,
    Veredicto,
    brecha_de_confirmacion,
    costo_por_venta,
    evaluar,
)

# Un margen redondo para los casos de unidad, a proposito DISTINTO del real
# (59.900, ver `config.py`). Si fueran el mismo numero, cambiar la cifra de la
# crispetera movería estos casos y no se sabría si fallan por la regla o por
# el dato. Los umbrales de verdad se prueban al final del archivo.
MARGEN = 62_000.0

UMBRALES = Umbrales(
    margen_por_venta=MARGEN,
    tope_sin_venta=150_000.0,
    dias_minimos=2,
    gasto_minimo=50_000.0,
)


def anuncio(**cambios) -> Rendimiento:
    base = {
        "id": "adset-1",
        "nombre": "Crispetera - Bucaramanga",
        "gasto": 100_000.0,
        "ventas_meta": 3,
        "ventas_confirmadas": 3,
        "dias_activo": 5,
    }
    base.update(cambios)
    return Rendimiento(**base)


# ---------------------------------------------------------------------------
# Costo por venta
# ---------------------------------------------------------------------------
def test_el_costo_por_venta_es_gasto_entre_ventas() -> None:
    assert costo_por_venta(120_000, 4) == 30_000


def test_sin_ventas_el_costo_no_se_sabe() -> None:
    """No es infinito ni cero: no se sabe. Confundirlo rompe las comparaciones."""
    assert costo_por_venta(120_000, 0) is None
    assert costo_por_venta(0, 0) is None


# ---------------------------------------------------------------------------
# Se juzga contra las ventas CONFIRMADAS, no contra las de Meta
# ---------------------------------------------------------------------------
def test_juzga_por_las_confirmadas_no_por_las_de_meta() -> None:
    """El caso que justifica todo el sistema.

    Meta ve 10 compras y dice que va bien: 20.000 por venta contra 62.000 de
    margen. Pero solo 2 se pudieron entregar, asi que en realidad cada venta
    real costo 100.000 y esta perdiendo 38.000 en cada una.
    """
    d = evaluar(anuncio(gasto=200_000, ventas_meta=10, ventas_confirmadas=2), UMBRALES)

    assert d.veredicto is Veredicto.MATAR
    assert d.costo_por_venta == 100_000
    assert "62,000" in d.detalle or "62.000" in d.detalle


def test_las_mismas_cifras_pasarian_si_se_juzgara_por_meta() -> None:
    """Contraprueba: con 10 ventas de verdad, ese mismo gasto es rentable."""
    d = evaluar(anuncio(gasto=200_000, ventas_meta=10, ventas_confirmadas=10), UMBRALES)
    assert d.veredicto is Veredicto.DEJAR


def test_la_brecha_de_confirmacion() -> None:
    assert brecha_de_confirmacion(anuncio(ventas_meta=10, ventas_confirmadas=2)) == 0.2
    assert brecha_de_confirmacion(anuncio(ventas_meta=4, ventas_confirmadas=4)) == 1.0


def test_sin_compras_no_hay_brecha_que_calcular() -> None:
    assert brecha_de_confirmacion(anuncio(ventas_meta=0, ventas_confirmadas=0)) is None


# ---------------------------------------------------------------------------
# Gastar sin vender
# ---------------------------------------------------------------------------
def test_gastar_de_mas_sin_una_sola_venta_se_apaga() -> None:
    d = evaluar(anuncio(gasto=150_000, ventas_meta=0, ventas_confirmadas=0), UMBRALES)
    assert d.veredicto is Veredicto.MATAR
    assert d.motivo == "SIN_VENTAS_CONFIRMADAS"


def test_debajo_del_tope_se_le_da_margen() -> None:
    """Apagar al primer dia sin ventas seria tirar el aprendizaje."""
    d = evaluar(anuncio(gasto=90_000, ventas_meta=0, ventas_confirmadas=0), UMBRALES)
    assert d.veredicto is Veredicto.ESPERAR


def test_compras_de_meta_sin_ninguna_confirmada_tambien_se_apaga() -> None:
    """Lo peor de los dos mundos: parece que vende y no entrega nada."""
    d = evaluar(anuncio(gasto=160_000, ventas_meta=6, ventas_confirmadas=0), UMBRALES)
    assert d.veredicto is Veredicto.MATAR
    assert "6" in d.detalle, "hay que decir que Meta si reportaba compras"


# ---------------------------------------------------------------------------
# Costo contra margen
# ---------------------------------------------------------------------------
def test_si_cuesta_mas_de_lo_que_deja_se_apaga() -> None:
    d = evaluar(anuncio(gasto=130_000, ventas_meta=2, ventas_confirmadas=2), UMBRALES)
    assert d.veredicto is Veredicto.MATAR
    assert d.costo_por_venta == 65_000


def test_justo_en_el_margen_todavia_no_se_apaga() -> None:
    """Igual al margen es empatar, no perder. Se apaga POR ENCIMA."""
    d = evaluar(anuncio(gasto=MARGEN * 2, ventas_meta=2, ventas_confirmadas=2), UMBRALES)
    assert d.veredicto is not Veredicto.MATAR


def test_el_margen_justo_se_manda_a_revisar() -> None:
    # 50.000 por venta sobre un margen de 62.000: el 80%, por encima del 70%.
    d = evaluar(anuncio(gasto=100_000, ventas_meta=2, ventas_confirmadas=2), UMBRALES)
    assert d.veredicto is Veredicto.REVISAR


def test_lo_rentable_se_deja_quieto() -> None:
    d = evaluar(anuncio(gasto=60_000, ventas_meta=4, ventas_confirmadas=4), UMBRALES)
    assert d.veredicto is Veredicto.DEJAR
    assert d.costo_por_venta == 15_000


# ---------------------------------------------------------------------------
# No juzgar antes de tiempo
# ---------------------------------------------------------------------------
def test_no_se_juzga_el_primer_dia() -> None:
    d = evaluar(anuncio(dias_activo=1, gasto=500_000, ventas_confirmadas=0), UMBRALES)
    assert d.veredicto is Veredicto.ESPERAR
    assert d.motivo == "SIN_DATOS_SUFICIENTES"


def test_no_se_juzga_con_poco_gasto() -> None:
    """Una venta de casualidad con 10.000 gastados no prueba nada."""
    d = evaluar(anuncio(gasto=10_000, ventas_meta=0, ventas_confirmadas=0), UMBRALES)
    assert d.veredicto is Veredicto.ESPERAR


def test_lo_ya_apagado_no_se_vuelve_a_juzgar(  ) -> None:
    d = evaluar(anuncio(activo=False, gasto=999_999, ventas_confirmadas=0), UMBRALES)
    assert d.veredicto is Veredicto.DEJAR
    assert d.motivo == "YA_APAGADO"


# ---------------------------------------------------------------------------
# Nada de lo que sale de aqui puede aumentar el gasto
# ---------------------------------------------------------------------------
def test_ningun_veredicto_sube_el_gasto() -> None:
    """La asimetria que hace seguro al Guardian.

    Pausar solo puede ahorrar. Si algun dia alguien anade un veredicto de
    "subir presupuesto", este caso falla y obliga a pensarlo dos veces.
    """
    assert {v.value for v in Veredicto} == {"DEJAR", "MATAR", "REVISAR", "ESPERAR"}


@pytest.mark.parametrize(
    "caso",
    [
        anuncio(),
        anuncio(gasto=0, ventas_meta=0, ventas_confirmadas=0, dias_activo=0),
        anuncio(gasto=1_000_000, ventas_meta=0, ventas_confirmadas=0),
        anuncio(ventas_confirmadas=99, ventas_meta=1),
        anuncio(activo=False),
    ],
)
def test_siempre_devuelve_una_decision_con_motivo(caso) -> None:
    """Ningun camino puede quedar sin explicacion: se apaga plata de alguien."""
    d = evaluar(caso, UMBRALES)
    assert isinstance(d, Decision)
    assert d.motivo and d.detalle


# ---------------------------------------------------------------------------
# Umbrales invalidos
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "kw",
    [
        {"margen_por_venta": 0},
        {"margen_por_venta": -1},
        {"tope_sin_venta": 0},
        {"umbral_revisar": 0},
        {"umbral_revisar": 1.5},
    ],
)
def test_umbrales_sin_sentido_no_se_construyen(kw) -> None:
    """Mejor reventar al configurar que decidir raro sobre dinero real."""
    base = {"margen_por_venta": MARGEN, "tope_sin_venta": 150_000.0}
    base.update(kw)
    with pytest.raises(ValueError):
        Umbrales(**base)


# ---------------------------------------------------------------------------
# Los umbrales de verdad, los que van a decidir sobre plata de Brayan
# ---------------------------------------------------------------------------
def test_los_umbrales_configurados_se_leen() -> None:
    from novamarket.ads.reglas import umbrales_actuales

    u = umbrales_actuales()
    assert u.margen_por_venta > 0
    assert u.tope_sin_venta > 0
    assert 0 < u.umbral_revisar <= 1


def test_el_margen_de_la_crispetera() -> None:
    """129.900 de precio - 50.000 de producto - 20.000 de flete.

    Si alguien cambia este numero sin querer, el Guardian empieza a apagar
    anuncios buenos o a dejar correr los malos. Que cueste cambiarlo a ciegas.
    """
    from novamarket.ads.reglas import umbrales_actuales

    assert umbrales_actuales().margen_por_venta == 129_900 - 50_000 - 20_000


def test_el_tope_sin_venta_son_dos_margenes() -> None:
    from novamarket.ads.reglas import umbrales_actuales

    u = umbrales_actuales()
    assert u.tope_sin_venta == pytest.approx(u.margen_por_venta * 2)


def test_con_los_umbrales_reales_un_anuncio_caro_se_apaga() -> None:
    """De punta a punta con las cifras de verdad."""
    from novamarket.ads.reglas import umbrales_actuales

    # 200.000 gastados, Meta ve 10 compras, solo 2 se pudieron entregar.
    d = evaluar(
        Rendimiento("a1", "Crispetera", 200_000, 10, 2, dias_activo=5),
        umbrales_actuales(),
    )
    assert d.veredicto is Veredicto.MATAR
    assert d.costo_por_venta == 100_000


def test_con_los_umbrales_reales_un_anuncio_bueno_sigue() -> None:
    from novamarket.ads.reglas import umbrales_actuales

    # 200.000 gastados y 8 ventas confirmadas: 25.000 cada una.
    d = evaluar(
        Rendimiento("a2", "Crispetera", 200_000, 9, 8, dias_activo=5),
        umbrales_actuales(),
    )
    assert d.veredicto is Veredicto.DEJAR
