"""Cruzar el gasto de Meta con las ventas que los agentes verificaron.

Aqui se decide a que anuncio se le apunta cada venta. Un error de conteo
mueve la decision de apagar, asi que lo que no se sabe se cuenta aparte en
vez de repartirse.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket import runtime, simulator
from novamarket.ads.union import NO_ES_DE_META, SIN_ATRIBUIR, confirmadas_por_conjunto, contar
from novamarket.ads.union import Recuento
from novamarket.tools import shopify

CONJUNTO = "120210000000002"
OTRO_CONJUNTO = "120210000000009"


def con_utm(conjunto: str = CONJUNTO, fuente: str = "facebook") -> str:
    return (
        "https://novamarket.com/products/crispetera?utm_source={0}"
        "&utm_campaign=120210000000001&utm_content={1}".format(fuente, conjunto)
    )


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "ads.sqlite")
    )
    with runtime.Orchestrator() as o:
        yield o


def meter(orch, escenario: str, landing: str | None, respuestas=None):
    """Corre un pedido del simulador, opcionalmente con atribucion."""
    pedido = shopify.fetch_order(escenario)
    if landing is not None:
        pedido["landing_site"] = landing
    return simulator.process(orch, pedido, respuestas)


# ---------------------------------------------------------------------------
# Contar
# ---------------------------------------------------------------------------
def test_una_venta_confirmada_se_le_apunta_a_su_conjunto(orch) -> None:
    meter(orch, "NM-1001", con_utm())     # camino feliz: llega a Dropi

    recuentos = contar(orch)

    assert recuentos[CONJUNTO].confirmadas == 1
    assert recuentos[CONJUNTO].detenidas == 0


def test_un_pedido_detenido_no_cuenta_como_venta(orch) -> None:
    """El caso que justifica todo: entro el pedido, pero no se va a entregar."""
    meter(orch, "NM-1002", con_utm())     # direccion inexistente: se detiene

    recuentos = contar(orch)

    assert recuentos[CONJUNTO].confirmadas == 0
    assert recuentos[CONJUNTO].detenidas == 1
    assert recuentos[CONJUNTO].total == 1


def test_separa_los_conjuntos(orch) -> None:
    meter(orch, "NM-1001", con_utm(CONJUNTO))
    meter(orch, "NM-1002", con_utm(OTRO_CONJUNTO))

    recuentos = contar(orch)

    assert recuentos[CONJUNTO].confirmadas == 1
    assert recuentos[OTRO_CONJUNTO].detenidas == 1


def test_lo_que_no_trae_atribucion_va_aparte(orch) -> None:
    """No se le regala al anuncio que estuviera corriendo."""
    meter(orch, "NM-1001", None)

    recuentos = contar(orch)

    assert recuentos[SIN_ATRIBUIR].confirmadas == 1
    assert CONJUNTO not in recuentos


def test_lo_que_viene_de_otra_fuente_va_aparte(orch) -> None:
    """Una venta de Google no puede pagarle el sueldo a un anuncio de Meta."""
    meter(orch, "NM-1001", con_utm(fuente="google"))

    recuentos = contar(orch)

    assert recuentos[NO_ES_DE_META].confirmadas == 1
    assert CONJUNTO not in recuentos


def test_lo_que_sigue_en_curso_no_es_ni_lo_uno_ni_lo_otro(orch) -> None:
    """Esperando la respuesta del cliente todavia puede acabar de las dos formas."""
    pedido = shopify.fetch_order("NM-1001")
    pedido["landing_site"] = con_utm()
    orch.start_order(pedido)   # queda esperando al cliente

    recuentos = contar(orch)

    assert recuentos[CONJUNTO].en_curso == 1
    assert recuentos[CONJUNTO].confirmadas == 0
    assert recuentos[CONJUNTO].detenidas == 0


# ---------------------------------------------------------------------------
# La tasa de confirmacion
# ---------------------------------------------------------------------------
def test_la_tasa_mide_solo_lo_ya_resuelto() -> None:
    """Lo que sigue en curso haria ver peor a un anuncio nuevo."""
    r = Recuento("x", confirmadas=2, detenidas=2, en_curso=10)
    assert r.tasa_de_confirmacion == 0.5


def test_sin_nada_resuelto_la_tasa_no_se_sabe() -> None:
    assert Recuento("x", en_curso=5).tasa_de_confirmacion is None


def test_la_tasa_de_un_conjunto_real(orch) -> None:
    meter(orch, "NM-1001", con_utm())   # confirmada
    meter(orch, "NM-1002", con_utm())   # detenida

    assert contar(orch)[CONJUNTO].tasa_de_confirmacion == 0.5


# ---------------------------------------------------------------------------
# Lo que consume el Guardian
# ---------------------------------------------------------------------------
def test_el_resumen_para_el_guardian(orch) -> None:
    meter(orch, "NM-1001", con_utm())
    meter(orch, "NM-1002", con_utm())

    assert confirmadas_por_conjunto(orch)[CONJUNTO] == 1


def test_sin_pedidos_no_hay_nada_que_contar(orch) -> None:
    assert contar(orch) == {}
    assert confirmadas_por_conjunto(orch) == {}


# ---------------------------------------------------------------------------
# Se guardan los pedidos para poder auditarlo
# ---------------------------------------------------------------------------
def test_guarda_de_que_pedidos_salio_el_numero(orch) -> None:
    """Cuando un conteo no cuadre, hay que poder ver cuales fueron."""
    meter(orch, "NM-1001", con_utm())
    assert contar(orch)[CONJUNTO].pedidos == ["NM-1001"]
