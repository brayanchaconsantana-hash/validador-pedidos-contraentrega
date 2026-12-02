"""Persistencia y espera asincrona.

Lo que se prueba aqui es la afirmacion central de la arquitectura: un pedido
pausado esperando al cliente sobrevive a la muerte del proceso.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from novamarket.persistence import DONE, PENDING_CUSTOMER, PENDING_HUMAN
from novamarket.runtime import WAITING_CUSTOMER, WAITING_HUMAN, Clock, Orchestrator
from novamarket.state import HaltReason
from novamarket.tools import shopify, whatsapp

FIXED_NOW = datetime(2026, 9, 2, 12, 0, tzinfo=timezone.utc)
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db(tmp_path):
    return tmp_path / "persist.sqlite"


def new_orchestrator(db, start=FIXED_NOW) -> Orchestrator:
    return Orchestrator(db, clock=Clock(start))


# ---------------------------------------------------------------------------
# Sobrevivir al reinicio
# ---------------------------------------------------------------------------
def test_un_pedido_pausado_sobrevive_a_una_instancia_nueva(db) -> None:
    """Se arranca con un orquestador y se termina con otro distinto."""
    first = new_orchestrator(db)
    started = first.start_order(shopify.fetch_order("NM-1001"))
    assert started.waiting_for == WAITING_CUSTOMER
    first.close()  # el "proceso" muere aqui

    second = new_orchestrator(db)
    try:
        finished = second.deliver_customer_reply("+573114567890", "Si, confirmo")
        assert finished is not None
        assert finished.reached_dropi
        assert finished.thread_id == started.thread_id
    finally:
        second.close()


def test_la_bitacora_sobrevive_al_reinicio(db) -> None:
    """Los pasos escritos antes de la pausa siguen ahi despues."""
    first = new_orchestrator(db)
    first.start_order(shopify.fetch_order("NM-1001"))
    first.close()

    second = new_orchestrator(db)
    try:
        outcome = second.deliver_customer_reply("+573114567890", "Si, confirmo")
        agents = [entry["agent"] for entry in outcome.state["audit"]]
        assert agents[0] == "GERENTE"          # escrito en la primera instancia
        assert "VERIFICACION" in agents        # idem
        assert agents[-1] == "GERENTE"         # escrito en la segunda
    finally:
        second.close()


def test_no_se_reenvia_el_mensaje_al_reanudar(db, monkeypatch) -> None:
    """El motivo por el que enviar y esperar son dos nodos.

    Al reanudar, LangGraph re-ejecuta el nodo interrumpido desde su primera
    linea. Si el envio viviera ahi, el cliente recibiria el mensaje otra vez.
    """
    enviados: list[str] = []
    monkeypatch.setattr(
        whatsapp,
        "send_message",
        lambda phone, text: enviados.append(phone) or {"status": "sent"},
    )

    first = new_orchestrator(db)
    first.start_order(shopify.fetch_order("NM-1001"))
    first.close()
    assert len(enviados) == 1

    second = new_orchestrator(db)
    try:
        second.deliver_customer_reply("+573114567890", "Si, confirmo")
    finally:
        second.close()

    assert len(enviados) == 1, "el cliente recibio el mensaje mas de una vez"


# ---------------------------------------------------------------------------
# Idempotencia
# ---------------------------------------------------------------------------
def test_el_webhook_repetido_de_shopify_no_duplica_el_pedido(db) -> None:
    """Shopify reintenta sus webhooks; sin esto habria dos ordenes en Dropi."""
    orch = new_orchestrator(db)
    try:
        raw = shopify.fetch_order("NM-1001")
        first = orch.start_order(raw)
        second = orch.start_order(raw)

        assert second.thread_id == first.thread_id
        assert "idempotencia" in second.note
        assert len(orch.tracked()) == 1
    finally:
        orch.close()


def test_el_reintento_no_reenvia_el_whatsapp(db, monkeypatch) -> None:
    enviados: list[str] = []
    monkeypatch.setattr(
        whatsapp,
        "send_message",
        lambda phone, text: enviados.append(phone) or {"status": "sent"},
    )
    orch = new_orchestrator(db)
    try:
        raw = shopify.fetch_order("NM-1001")
        orch.start_order(raw)
        orch.start_order(raw)
        assert len(enviados) == 1
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# Enrutado de mensajes entrantes
# ---------------------------------------------------------------------------
def test_un_mensaje_de_numero_desconocido_no_despierta_nada(db) -> None:
    orch = new_orchestrator(db)
    try:
        orch.start_order(shopify.fetch_order("NM-1001"))
        assert orch.deliver_customer_reply("+573999999999", "Si") is None
    finally:
        orch.close()


def test_un_mensaje_despues_de_cerrado_no_reabre_el_pedido(db) -> None:
    orch = new_orchestrator(db)
    try:
        orch.start_order(shopify.fetch_order("NM-1001"))
        orch.deliver_customer_reply("+573114567890", "Si, confirmo")
        assert orch.deliver_customer_reply("+573114567890", "hola?") is None
    finally:
        orch.close()


def test_un_whatsapp_no_puede_responder_un_escalamiento_humano(db) -> None:
    """Las dos pausas son distintas y no deben cruzarse.

    NM-1007 queda esperando a una persona por una falla de Google Maps. Si un
    mensaje entrante pudiera reanudarlo, un "Si" del cliente estaria
    decidiendo en nombre del equipo, y ademas mataria el pedido: para un
    escalamiento de API, cualquier cosa que no sea "reintentar" lo detiene.
    """
    orch = new_orchestrator(db)
    try:
        pendiente = orch.start_order(shopify.fetch_order("NM-1007"))
        assert pendiente.waiting_for == WAITING_HUMAN

        assert orch.deliver_customer_reply("+573102223344", "Si, confirmo") is None

        fila = orch.registry.get_by_thread(pendiente.thread_id)
        assert fila.tracking == PENDING_HUMAN
        assert orch.snapshot(pendiente.thread_id).waiting_for == WAITING_HUMAN
    finally:
        orch.close()


def test_dos_pedidos_en_espera_no_se_confunden(db) -> None:
    orch = new_orchestrator(db)
    try:
        uno = orch.start_order(shopify.fetch_order("NM-1001"))
        otro = orch.start_order(shopify.fetch_order("NM-1005"))

        resuelto = orch.deliver_customer_reply("+573114567890", "Si, confirmo")
        assert resuelto.thread_id == uno.thread_id
        assert resuelto.reached_dropi

        sigue = orch.registry.get_by_thread(otro.thread_id)
        assert sigue.tracking == PENDING_CUSTOMER
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# Vencimiento de la ventana de espera
# ---------------------------------------------------------------------------
def test_la_espera_no_vence_antes_de_tiempo(db) -> None:
    orch = new_orchestrator(db)
    try:
        orch.start_order(shopify.fetch_order("NM-1005"))
        assert orch.sweep_timeouts() == []
        orch.clock.advance(hours=23)
        assert orch.sweep_timeouts() == []
    finally:
        orch.close()


def test_al_vencer_se_reintenta_y_luego_se_detiene(db) -> None:
    """Dos ventanas vencidas: se reescribe una vez y despues se corta."""
    orch = new_orchestrator(db)
    try:
        orch.start_order(shopify.fetch_order("NM-1005"))

        orch.clock.advance(hours=25)
        primero = orch.sweep_timeouts()
        assert len(primero) == 1
        assert primero[0].waiting_for == WAITING_CUSTOMER  # reintento
        assert primero[0].state["confirm_attempt"] == 2

        orch.clock.advance(hours=25)
        segundo = orch.sweep_timeouts()
        assert len(segundo) == 1
        assert segundo[0].halt_reason == HaltReason.CUSTOMER_NO_RESPONSE.value
        assert not segundo[0].reached_dropi
    finally:
        orch.close()


def test_el_barrido_no_toca_los_que_esperan_a_un_humano(db) -> None:
    """Un escalamiento humano no caduca solo: alguien tiene que responder."""
    orch = new_orchestrator(db)
    try:
        pendiente = orch.start_order(shopify.fetch_order("NM-1007"))
        orch.clock.advance(days=30)
        assert orch.sweep_timeouts() == []
        assert orch.registry.get_by_thread(pendiente.thread_id).tracking != DONE
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# La prueba de verdad: procesos distintos del sistema operativo
# ---------------------------------------------------------------------------
def test_sobrevive_a_procesos_distintos_del_sistema_operativo(tmp_path) -> None:
    """Arranca el pedido en un proceso y lo termina en otro.

    Entre los dos comandos no queda absolutamente nada en memoria: lo unico
    que los conecta es el archivo SQLite.
    """
    env = {
        **os.environ,
        "NOVAMARKET_DB": str(tmp_path / "cross.sqlite"),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "COLUMNS": "200",
    }

    def run_cli(*args: str) -> str:
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "main.py"), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(PROJECT_ROOT),
            timeout=180,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return proc.stdout

    arranque = run_cli("--order", "NM-1001")
    assert "ESPERANDO CLIENTE" in arranque
    assert "DROPI-" not in arranque

    bandeja = run_cli("--pending")
    assert "NM-1001" in bandeja

    respuesta = run_cli("--reply", "+573114567890", "Si, confirmo")
    assert "DROPI-" in respuesta
    assert "ENVIADO A DROPI" in respuesta
