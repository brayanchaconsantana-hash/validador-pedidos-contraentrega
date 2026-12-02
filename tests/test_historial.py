"""Historial y detalle: poder ver que hizo cada agente, despues de los hechos.

La bitacora vive dentro del estado del pedido. Sin estos comandos no habia
forma de consultarla, y sin eso no se le puede responder a un cliente que
reclame por que no le llego su pedido.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket import runtime, simulator
from novamarket.tools import shopify


@pytest.fixture
def cli(tmp_path, monkeypatch):
    import main as modulo

    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "hist.sqlite")
    )
    return modulo


@pytest.fixture
def salida(capsys):
    """Devuelve SOLO lo que imprime el comando, no el rastro de los agentes.

    Al correr un pedido, los agentes escriben en consola. Sin descartar eso
    antes, un test podria pasar por lo que imprimio el agente y no por lo que
    muestra el comando que se esta probando.
    """

    def _leer(comando, *args):
        capsys.readouterr()
        comando(*args)
        return capsys.readouterr().out

    return _leer


def correr(order_id: str, respuestas=None):
    with runtime.Orchestrator() as orch:
        return simulator.process(orch, shopify.fetch_order(order_id), respuestas)


# ---------------------------------------------------------------------------
# Historial
# ---------------------------------------------------------------------------
def test_sin_pedidos_lo_dice(cli, salida) -> None:
    assert "Todavia no ha entrado ningun pedido" in salida(cli.cmd_historial, 50)


def test_muestra_los_despachados_y_los_detenidos(cli, salida) -> None:
    correr("NM-1001")   # llega a Dropi
    correr("NM-1002")   # se detiene
    texto = salida(cli.cmd_historial, 50)

    assert "NM-1001" in texto and "A DROPI" in texto
    assert "NM-1002" in texto and "DETENIDO" in texto
    assert "DIRECCION_INEXISTENTE" in texto


def test_distingue_lo_que_sigue_esperando(cli, salida) -> None:
    correr("NM-1007")   # falla la API: queda esperando a una persona
    texto = salida(cli.cmd_historial, 50)
    assert "ESPERA HUMANO" in texto


def test_el_limite_recorta_los_mas_viejos(cli, salida) -> None:
    for pedido in ("NM-1001", "NM-1002", "NM-1003"):
        correr(pedido)
    texto = salida(cli.cmd_historial, 2)
    assert "NM-1003" in texto
    assert "NM-1001" not in texto, "el limite deja los mas recientes"


# ---------------------------------------------------------------------------
# Detalle
# ---------------------------------------------------------------------------
def test_el_detalle_muestra_lo_que_hizo_cada_agente(cli, salida) -> None:
    correr("NM-1001")
    texto = salida(cli.cmd_detalle, "NM-1001")

    for agente in ("GERENTE", "VERIFICACION", "CONCIERGE", "LOGISTICA"):
        assert agente in texto, "falta {0} en la bitacora".format(agente)
    assert "A DROPI" in texto


def test_el_detalle_de_un_despachado_muestra_lo_enviado_a_dropi(cli, salida) -> None:
    """Es la prueba de que se despacho, y con que datos exactos."""
    correr("NM-1001")
    texto = salida(cli.cmd_detalle, "NM-1001")
    assert "Lo que se envio a Dropi" in texto
    assert "city_id" in texto


def test_el_detalle_de_un_detenido_explica_el_motivo(cli, salida) -> None:
    correr("NM-1008")
    texto = salida(cli.cmd_detalle, "NM-1008")
    assert "CIUDAD_NO_COINCIDE" in texto
    assert "Medellin" in texto and "Bogota" in texto


def test_el_detalle_dice_como_seguir_si_espera_al_cliente(cli, salida) -> None:
    with runtime.Orchestrator() as orch:
        orch.start_order(shopify.fetch_order("NM-1001"))
    assert "--copiar NM-1001" in salida(cli.cmd_detalle, "NM-1001")


def test_el_detalle_dice_como_seguir_si_espera_a_una_persona(cli, salida) -> None:
    correr("NM-1007")
    assert "--human" in salida(cli.cmd_detalle, "NM-1007")


def test_un_pedido_inexistente(cli, salida) -> None:
    assert "No encuentro el pedido" in salida(cli.cmd_detalle, "NO-EXISTE")


def test_acepta_el_thread_id(cli, salida) -> None:
    outcome = correr("NM-1001")
    assert "GERENTE" in salida(cli.cmd_detalle, outcome.thread_id)
