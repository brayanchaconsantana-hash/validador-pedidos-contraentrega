"""Los avisos de escritorio no pueden costar una venta.

Misma regla que la consola: avisar es informativo, el pedido es la venta. Si
PowerShell no esta, si el toast falla o si el sistema no es Windows, el
pedido tiene que seguir su camino igual.

Aqui nunca se lanza un aviso real: se comprueba QUE se lanzaria y que los
fallos se tragan.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket import avisos


@pytest.fixture
def encendidos(monkeypatch):
    monkeypatch.setattr(avisos, "settings", replace(avisos.settings, desktop_alerts=True))


@pytest.fixture
def lanzados(monkeypatch):
    """Captura las llamadas a PowerShell sin ejecutar ninguna."""
    caja: list[dict] = []

    def _popen(cmd, **kw):
        caja.append({"cmd": cmd, "env": kw.get("env", {})})
        return object()

    monkeypatch.setattr(avisos.subprocess, "Popen", _popen)
    return caja


class Outcome:
    """Lo minimo que mira `por_pedido`."""

    def __init__(self, waiting_for=None, request=None, order_id="NM-1001"):
        self.waiting_for = waiting_for
        self.request = request
        self.order_id = order_id


# ---------------------------------------------------------------------------
# Cuando se avisa
# ---------------------------------------------------------------------------
def test_avisa_cuando_espera_a_una_persona(encendidos, lanzados) -> None:
    assert avisos.por_pedido(Outcome("HUMANO", {"question": "Apruebo o detengo?"})) is True
    assert len(lanzados) == 1
    assert lanzados[0]["env"]["NM_CUERPO"] == "Apruebo o detengo?"
    assert "NM-1001" in lanzados[0]["env"]["NM_TITULO"]


@pytest.mark.parametrize("espera", [None, "CLIENTE"])
def test_no_avisa_por_lo_que_no_necesita_a_nadie(encendidos, lanzados, espera) -> None:
    """Avisar de todo convierte los avisos en ruido, y el ruido se ignora."""
    assert avisos.por_pedido(Outcome(espera)) is False
    assert lanzados == []


def test_un_outcome_nulo_no_rompe(encendidos, lanzados) -> None:
    assert avisos.por_pedido(None) is False


def test_sin_pregunta_avisa_igual(encendidos, lanzados) -> None:
    """Mejor un aviso generico que ninguno."""
    assert avisos.por_pedido(Outcome("HUMANO", {})) is True
    assert lanzados[0]["env"]["NM_CUERPO"]


# ---------------------------------------------------------------------------
# Cuando NO se avisa
# ---------------------------------------------------------------------------
def test_apagado_por_configuracion_no_lanza_nada(monkeypatch, lanzados) -> None:
    monkeypatch.setattr(avisos, "settings", replace(avisos.settings, desktop_alerts=False))
    assert avisos.avisar("t", "c") is False
    assert lanzados == []


def test_fuera_de_windows_no_lanza_nada(encendidos, lanzados, monkeypatch) -> None:
    monkeypatch.setattr(avisos.sys, "platform", "linux")
    assert avisos.avisar("t", "c") is False
    assert lanzados == []


# ---------------------------------------------------------------------------
# Los fallos se tragan
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fallo", [FileNotFoundError("no hay powershell"), OSError("boom")])
def test_un_fallo_al_lanzar_no_propaga(encendidos, monkeypatch, fallo) -> None:
    def _revienta(*a, **kw):
        raise fallo

    monkeypatch.setattr(avisos.subprocess, "Popen", _revienta)
    assert avisos.avisar("t", "c") is False   # no levanta: devuelve False


def test_un_fallo_no_corta_el_pedido(encendidos, monkeypatch) -> None:
    """Lo que de verdad importa: el flujo sigue."""
    monkeypatch.setattr(
        avisos.subprocess, "Popen", lambda *a, **kw: (_ for _ in ()).throw(OSError("boom"))
    )
    assert avisos.por_pedido(Outcome("HUMANO", {"question": "x"})) is False


# ---------------------------------------------------------------------------
# El texto del cliente no se incrusta en el guion
# ---------------------------------------------------------------------------
def test_el_texto_viaja_por_el_entorno_no_en_el_comando(encendidos, lanzados) -> None:
    """Un nombre con comillas rompe el script; uno con `; Remove-Item` es peor."""
    peligroso = "'; Remove-Item C:\\ -Recurse; '"
    avisos.avisar("Novamarket", peligroso)

    lanzado = lanzados[0]
    assert lanzado["env"]["NM_CUERPO"] == peligroso
    assert peligroso not in " ".join(lanzado["cmd"]), "no puede acabar en la linea de comandos"


def test_el_guion_relee_la_coleccion_de_nodos() -> None:
    """Guardarla en una variable revienta con 'Coleccion modificada'.

    Es una coleccion viva: al anadirle el primer nodo se invalida. Paso al
    escribir esto, y sin este caso el proximo que lo 'simplifique' lo repite.
    """
    assert avisos._GUION.count("GetElementsByTagName('text')") == 2
