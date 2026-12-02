"""La bandeja del equipo.

Es la pantalla de trabajo diario cuando WhatsApp se maneja a mano: dice a
quien hay que escribirle, con que texto, y que hacer con la respuesta.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket import runtime
from novamarket.config import settings
from novamarket.tools import shopify

# La marca se compara contra lo configurado, no contra un nombre escrito en
# estos casos. El negocio ya se llamo Novamarket y hoy se llama Veltrovo; si
# el nombre vive en el test, hay que tocarlo en cada cambio de marca, que es
# justo el descuido por el que un cliente acaba recibiendo dos nombres.
MARCA = settings.nombre_comercial


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """El CLI apuntando a una base de datos propia."""
    import main as modulo

    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "bandeja.sqlite")
    )
    return modulo


def arrancar(cli, order_id: str):
    with runtime.Orchestrator() as orchestrator:
        return orchestrator.start_order(shopify.fetch_order(order_id))


# ---------------------------------------------------------------------------
# El mensaje que toca enviar
# ---------------------------------------------------------------------------
def test_el_primer_intento_muestra_el_mensaje_de_confirmacion(cli) -> None:
    outcome = arrancar(cli, "NM-1001")
    texto = cli.pending_message(outcome.state)
    assert MARCA in texto
    # La direccion que escribio el cliente, completa: es la que reconoce y la
    # que recibe el domiciliario. La de Google puede venir recortada.
    assert "Carrera 27 # 36-14" in texto
    assert "Apto 502" in texto
    assert "SI" in texto and "NO" in texto


def test_el_segundo_intento_muestra_la_repregunta(cli) -> None:
    outcome = arrancar(cli, "NM-1001")
    estado = dict(outcome.state)
    estado["confirm_attempt"] = 2
    assert "no logramos entender" in cli.pending_message(estado)


def test_el_mensaje_se_reconstruye_no_se_guarda(cli) -> None:
    """Asi la bandeja siempre muestra lo que enviaria el Concierge hoy.

    Una copia guardada se desactualizaria si cambia la plantilla.
    """
    outcome = arrancar(cli, "NM-1001")
    assert "mensaje" not in outcome.state, "el texto no vive en el estado"
    assert cli.pending_message(outcome.state)


# ---------------------------------------------------------------------------
# La bandeja
# ---------------------------------------------------------------------------
def test_la_bandeja_vacia_lo_dice(cli, capsys) -> None:
    cli.cmd_bandeja()
    assert "Nada pendiente" in capsys.readouterr().out


def test_muestra_a_quien_escribirle_y_con_que(cli, capsys) -> None:
    arrancar(cli, "NM-1001")
    cli.cmd_bandeja()
    salida = capsys.readouterr().out

    assert "ESPERANDO RESPUESTA DEL CLIENTE" in salida
    assert "NM-1001" in salida
    assert "+573114567890" in salida
    assert "Carrera 27 # 36-14" in salida      # el mensaje, listo para copiar
    assert "--reply" in salida                 # y como registrar la respuesta


def test_separa_lo_que_espera_a_una_persona(cli, capsys) -> None:
    """NM-1007 se cae por la API: eso lo decide alguien, no el cliente."""
    arrancar(cli, "NM-1007")
    cli.cmd_bandeja()
    salida = capsys.readouterr().out

    assert "REQUIEREN TU DECISION" in salida
    assert "reintentar" in salida and "detener" in salida
    assert "--human" in salida


def test_lo_urgente_va_primero(cli, capsys) -> None:
    """Lo que bloquea es lo que espera a una persona, no al cliente."""
    arrancar(cli, "NM-1001")   # espera al cliente
    arrancar(cli, "NM-1007")   # espera a una persona
    cli.cmd_bandeja()
    salida = capsys.readouterr().out
    assert salida.index("REQUIEREN TU DECISION") < salida.index("ESPERANDO RESPUESTA")


def test_un_pedido_cerrado_no_aparece(cli, capsys) -> None:
    arrancar(cli, "NM-1002")   # se detiene por direccion inexistente
    cli.cmd_bandeja()
    assert "Nada pendiente" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Copiar el mensaje
# ---------------------------------------------------------------------------
def test_copiar_pone_el_mensaje_en_el_portapapeles(cli, monkeypatch, capsys) -> None:
    copiado: list[str] = []
    monkeypatch.setattr(cli, "write_clipboard", lambda texto: copiado.append(texto) or True)

    arrancar(cli, "NM-1001")
    cli.cmd_copiar("NM-1001")

    assert "Carrera 27 # 36-14" in copiado[0]
    assert "Mensaje copiado" in capsys.readouterr().out


def test_si_el_portapapeles_falla_lo_muestra_en_pantalla(cli, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "write_clipboard", lambda texto: False)
    arrancar(cli, "NM-1001")
    cli.cmd_copiar("NM-1001")
    salida = capsys.readouterr().out
    assert "Copialo a mano" in salida
    assert MARCA in salida


def test_copiar_un_pedido_que_no_existe(cli, capsys) -> None:
    cli.cmd_copiar("NO-EXISTE")
    assert "No encuentro el pedido" in capsys.readouterr().out


def test_copiar_un_pedido_que_no_espera_al_cliente(cli, capsys) -> None:
    arrancar(cli, "NM-1007")
    cli.cmd_copiar("NM-1007")
    assert "no esta esperando al cliente" in capsys.readouterr().out


def test_copiar_acepta_el_thread_id(cli, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "write_clipboard", lambda texto: True)
    outcome = arrancar(cli, "NM-1001")
    cli.cmd_copiar(outcome.thread_id)
    assert "Mensaje copiado" in capsys.readouterr().out
