"""La consola no puede costar una venta.

Un `✓` mando abajo el primer pedido que entro por el servidor de webhooks:
el terminal de Windows no sabia escribirlo, el `UnicodeEncodeError` subio por
todo el grafo y Shopify recibio un 500. El pedido se perdio por un adorno.

Estos casos fijan la regla: imprimir es informativo, procesar es la venta.
"""

from __future__ import annotations

import io
from contextlib import contextmanager
from dataclasses import replace

import pytest
from novamarket import console_ui, runtime, simulator
from novamarket.tools import shopify


class ConsolaCp1252(io.TextIOBase):
    """Salida que solo sabe escribir cp1252, como el terminal de Windows.

    `io.StringIO` no sirve para esto: acepta cualquier caracter, asi que un
    test escrito contra el pasaria mientras el fallo real sigue vivo.
    """

    encoding = "cp1252"

    def __init__(self) -> None:
        self.escrito: list[str] = []

    def write(self, texto: str) -> int:
        texto.encode("cp1252")   # levanta igual que el terminal de verdad
        self.escrito.append(texto)
        return len(texto)

    @property
    def texto(self) -> str:
        return "".join(self.escrito)


class ConsolaRota(io.TextIOBase):
    """Salida que falla siempre, como una tuberia cerrada."""

    encoding = "utf-8"

    def write(self, texto: str) -> int:
        raise OSError("tuberia cerrada")


@contextmanager
def _salida(sustituta):
    """Cambia la salida de la consola y la devuelve a su comportamiento normal.

    Se guarda y restaura `console._file`, no `console.file`: el getter resuelve
    `sys.stdout` en el momento de leerlo, asi que restaurar lo leido dejaria la
    consola clavada al buffer de captura de ESTE test y los siguientes
    escribirian en el vacio.
    """
    anterior = console_ui.console._file
    console_ui.console._file = sustituta
    try:
        yield sustituta
    finally:
        console_ui.console._file = anterior


@pytest.fixture
def cp1252():
    with _salida(ConsolaCp1252()) as salida:
        yield salida


@pytest.fixture
def rota():
    with _salida(ConsolaRota()):
        yield


# ---------------------------------------------------------------------------
# El sintoma exacto que se vio en produccion
# ---------------------------------------------------------------------------
def test_el_visto_bueno_no_revienta_en_cp1252(cp1252) -> None:
    console_ui.step("GERENTE", "Pedido recibido", "ok")
    assert "OK" in cp1252.texto, "deberia degradar el simbolo, no desaparecer"


@pytest.mark.parametrize("kind", ["info", "ok", "fail", "warn", "wait"])
def test_ningun_icono_revienta_en_cp1252(cp1252, kind) -> None:
    console_ui.step("VERIFICACION", "un paso", kind)
    assert cp1252.texto.strip(), "la linea tiene que salir igual"


def test_un_nombre_ilegible_para_el_terminal_no_corta(cp1252) -> None:
    """Un cliente de otro alfabeto no puede tumbar su propio pedido."""
    console_ui.step("CONCIERGE", "Cliente 顧客 en Bogota", "info")
    assert "Bogota" in cp1252.texto


def test_las_demas_salidas_tampoco_revientan(cp1252) -> None:
    console_ui.header("PRUEBA ✓", "sub")
    console_ui.verdict(True, "titulo ✓", "detalle ✓")
    console_ui.payload("A Dropi ✓", {"dir": "Calle 36 ✓"})
    console_ui.audit_table([{"agent": "GERENTE", "status": "OK ✓", "detail": "hecho ✓"}])


# ---------------------------------------------------------------------------
# Ultimo recurso
# ---------------------------------------------------------------------------
def test_una_salida_rota_no_propaga(rota) -> None:
    """Si ni el texto plano se puede escribir, se calla; no se rompe."""
    console_ui.step("LOGISTICA", "algo", "ok")
    console_ui.verdict(False, "t", "d")


# ---------------------------------------------------------------------------
# Lo que de verdad importa: el pedido llega igual
# ---------------------------------------------------------------------------
def test_un_pedido_completo_llega_a_dropi_con_la_consola_pobre(
    tmp_path, monkeypatch, cp1252
) -> None:
    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "cp1252.sqlite")
    )
    with runtime.Orchestrator() as orch:
        outcome = simulator.process(orch, shopify.fetch_order("NM-1001"))
    assert outcome.reached_dropi, "el pedido tiene que despacharse igual"
