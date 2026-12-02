"""Un pedido marcado pero nunca procesado tiene que poder recuperarse.

`start_order` marca el pedido en el registro ANTES de procesarlo, para que un
reintento de Shopify no cree una segunda orden en Dropi. Pero si el
procesamiento se cae despues de esa marca, el pedido queda reclamado y sin
hacer: Shopify reintenta, el sistema contesta "ese ya lo vi", y la venta
desaparece sin que nadie se entere.

Paso de verdad: un UnicodeEncodeError al pintar un simbolo en consola tumbo el
primer pedido que entro por el servidor de webhooks. Ver
`test_consola_no_tumba_pedidos.py` para la otra mitad del arreglo.

La regla que fijan estos casos:
  - bitacora vacia  -> nunca corrio  -> se reanuda
  - bitacora con algo -> alcanzo a moverse -> NO se repite (pudo llegar a Dropi)
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from novamarket import runtime
from novamarket.tools import shopify


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "huerfano.sqlite")
    )
    with runtime.Orchestrator() as o:
        yield o


def reclamo_huerfano(orch, order_id: str) -> str:
    """Deja el pedido marcado como recibido, sin procesarlo.

    Es exactamente el estado en que queda tras una caida entre `create` y
    `_advance`.
    """
    thread_id = "ord-{0}-huerfano".format(order_id)
    orch.registry.create(order_id, thread_id, "+573001234567", orch.clock())
    return thread_id


# ---------------------------------------------------------------------------
def test_un_reclamo_huerfano_se_procesa_al_reintentar(orch) -> None:
    pedido = shopify.fetch_order("NM-1001")
    reclamo_huerfano(orch, str(pedido["id"]))

    outcome = orch.start_order(pedido)

    assert outcome.state.get("audit"), "el pedido tiene que correr, no ignorarse"
    assert outcome.reached_dropi or outcome.is_pending, "tiene que avanzar de verdad"


def test_se_reanuda_sobre_el_mismo_thread(orch) -> None:
    """Sobre uno nuevo se perderia lo ya hecho y se podria duplicar."""
    pedido = shopify.fetch_order("NM-1001")
    thread_id = reclamo_huerfano(orch, str(pedido["id"]))

    assert orch.start_order(pedido).thread_id == thread_id


def test_un_pedido_ya_procesado_sigue_siendo_duplicado(orch) -> None:
    """La proteccion contra despachar dos veces no se puede haber roto."""
    pedido = shopify.fetch_order("NM-1001")
    primero = orch.start_order(pedido)
    assert primero.state.get("audit")

    segundo = orch.start_order(pedido)

    assert segundo.thread_id == primero.thread_id
    assert "duplicado" in segundo.note
    assert len(segundo.state["audit"]) == len(primero.state["audit"]), "no debe volver a correr"


def test_un_pedido_a_medias_no_se_repite(orch) -> None:
    """Con bitacora no vacia pudo haber llegado a Dropi: no se toca."""
    pedido = shopify.fetch_order("NM-1002")   # se detiene por direccion
    primero = orch.start_order(pedido)
    assert primero.state.get("audit")

    segundo = orch.start_order(pedido)

    assert "duplicado" in segundo.note
    assert len(segundo.state["audit"]) == len(primero.state["audit"])
