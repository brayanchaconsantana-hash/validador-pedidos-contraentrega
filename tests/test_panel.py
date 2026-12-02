"""Panel de control: acceso y operacion.

El panel se sirve por el mismo tunel publico que los webhooks, y muestra
nombres, telefonos y direcciones de clientes. Todo lo que hay aqui existe
para que eso no quede a la vista de cualquiera.

La otra mitad de estos casos protege una regla de diseno: registrar la
respuesta del cliente es un campo de texto que pasa por el clasificador del
Concierge, no un boton de "confirmo". Si el panel pudiera confirmar por su
cuenta, la compuerta de Cero Ventas Ficticias la abriria el operador.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from novamarket import panel, runtime
from novamarket.config import settings
from novamarket.tools import shopify
from novamarket.webhooks import create_app

CLAVE = "clave-de-prueba-larga-y-fea"


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime, "settings", replace(runtime.settings, db_path=tmp_path / "panel.sqlite")
    )
    with runtime.Orchestrator() as o:
        yield o


@pytest.fixture
def con_clave(monkeypatch):
    """Panel encendido, con clave conocida."""
    monkeypatch.setattr(panel, "settings", replace(panel.settings, panel_token=CLAVE))


@pytest.fixture
def cliente(orch, con_clave):
    return TestClient(create_app(orch), follow_redirects=False)


@pytest.fixture
def dentro(cliente):
    """Un cliente HTTP que ya tiene la cookie puesta."""
    cliente.cookies.set(panel.COOKIE, CLAVE)
    return cliente


def un_pedido_esperando(orch):
    """Deja un pedido esperando la respuesta del cliente."""
    pedido = shopify.fetch_order("NM-1001")
    return orch.start_order(pedido), pedido


# ---------------------------------------------------------------------------
# Sin clave configurada, el panel no existe
# ---------------------------------------------------------------------------
def test_sin_clave_el_panel_esta_apagado(orch, monkeypatch) -> None:
    """Falla cerrado, igual que los webhooks sin secreto."""
    monkeypatch.setattr(panel, "settings", replace(panel.settings, panel_token=""))
    respuesta = TestClient(create_app(orch)).get("/panel")
    assert respuesta.status_code == 503
    assert "apagado" in respuesta.text.lower()


def test_sin_clave_configurada_nada_autoriza(monkeypatch) -> None:
    monkeypatch.setattr(panel, "settings", replace(panel.settings, panel_token=""))
    assert panel.autorizado("") is False
    assert panel.autorizado(None) is False
    assert panel.autorizado("lo-que-sea") is False


# ---------------------------------------------------------------------------
# Acceso
# ---------------------------------------------------------------------------
def test_la_clave_correcta_deja_la_cookie(cliente) -> None:
    respuesta = cliente.get("/panel", params={"k": CLAVE})
    assert respuesta.status_code == 303
    assert panel.COOKIE in respuesta.cookies


def test_con_la_cookie_se_ve_el_panel(dentro) -> None:
    respuesta = dentro.get("/panel")
    assert respuesta.status_code == 200
    assert settings.nombre_comercial in respuesta.text


@pytest.mark.parametrize("mala", ["", "otra-cosa", CLAVE + "x", CLAVE[:-1]])
def test_una_clave_equivocada_no_entra(cliente, mala) -> None:
    assert cliente.get("/panel", params={"k": mala}).status_code == 401


def test_una_cookie_equivocada_no_entra(cliente) -> None:
    cliente.cookies.set(panel.COOKIE, "falsa")
    assert cliente.get("/panel").status_code == 401


def test_la_raiz_lleva_al_panel(cliente) -> None:
    respuesta = cliente.get("/")
    assert respuesta.status_code in (302, 303, 307)
    assert "/panel" in respuesta.headers["location"]


# ---------------------------------------------------------------------------
# Los datos no se filtran sin clave
# ---------------------------------------------------------------------------
def test_los_datos_exigen_clave(cliente, orch) -> None:
    un_pedido_esperando(orch)
    respuesta = cliente.get("/panel/datos")
    assert respuesta.status_code == 401
    assert "NM-1001" not in respuesta.text, "no puede filtrar el pedido en el error"


def test_sin_clave_no_se_ve_ningun_telefono(cliente, orch) -> None:
    """El caso que importa: datos de clientes en una direccion publica."""
    _, pedido = un_pedido_esperando(orch)
    cuerpo = cliente.get("/panel/datos").text
    assert pedido["customer"]["phone"] not in cuerpo


# ---------------------------------------------------------------------------
# Las acciones no se ejecutan sin clave
# ---------------------------------------------------------------------------
def test_sin_clave_no_se_puede_responder_por_el_cliente(cliente, orch) -> None:
    """Lo grave no es el 401: es que NO cambie el estado del pedido."""
    outcome, pedido = un_pedido_esperando(orch)
    telefono = (outcome.request or {}).get("phone") or pedido["customer"]["phone"]

    respuesta = cliente.post(
        "/panel/responder", json={"telefono": telefono, "texto": "Si, confirmo"}
    )

    assert respuesta.status_code == 401
    despues = orch.snapshot(outcome.thread_id)
    assert despues.state.get("customer_confirmed") is not True
    assert not despues.reached_dropi


def test_sin_clave_no_se_puede_decidir(cliente, orch) -> None:
    outcome, _ = un_pedido_esperando(orch)
    respuesta = cliente.post(
        "/panel/decidir", json={"thread_id": outcome.thread_id, "respuesta": "aprobar"}
    )
    assert respuesta.status_code == 401


# ---------------------------------------------------------------------------
# Operar con clave
# ---------------------------------------------------------------------------
def test_los_datos_traen_lo_que_espera_al_cliente(dentro, orch) -> None:
    un_pedido_esperando(orch)
    datos = dentro.get("/panel/datos").json()

    assert len(datos["esperando"]) == 1
    fila = datos["esperando"][0]
    assert fila["order_id"] == "NM-1001"
    assert "Queremos confirmar tu pedido" in fila["mensaje"]
    assert fila["wa"].startswith("https://wa.me/")


def test_registrar_la_respuesta_despacha_el_pedido(dentro, orch) -> None:
    outcome, pedido = un_pedido_esperando(orch)
    telefono = (outcome.request or {}).get("phone") or pedido["customer"]["phone"]

    respuesta = dentro.post(
        "/panel/responder", json={"telefono": telefono, "texto": "Si, confirmo"}
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["dropi"], "tenia que llegar a Dropi"


def test_una_respuesta_confusa_no_confirma(dentro, orch) -> None:
    """El clasificador sigue mandando: el panel no puede confirmar por su cuenta."""
    outcome, pedido = un_pedido_esperando(orch)
    telefono = (outcome.request or {}).get("phone") or pedido["customer"]["phone"]

    dentro.post("/panel/responder", json={"telefono": telefono, "texto": "mmm no se"})

    despues = orch.snapshot(outcome.thread_id)
    assert despues.state.get("customer_confirmed") is not True
    assert not despues.reached_dropi


def test_un_texto_vacio_se_rechaza(dentro, orch) -> None:
    outcome, pedido = un_pedido_esperando(orch)
    telefono = (outcome.request or {}).get("phone") or pedido["customer"]["phone"]
    assert (
        dentro.post("/panel/responder", json={"telefono": telefono, "texto": "   "}).status_code
        == 400
    )


def test_un_numero_desconocido_no_despierta_nada(dentro, orch) -> None:
    un_pedido_esperando(orch)
    respuesta = dentro.post(
        "/panel/responder", json={"telefono": "+573009998877", "texto": "Si"}
    )
    assert respuesta.status_code == 404


def test_un_pedido_inexistente_al_decidir(dentro) -> None:
    respuesta = dentro.post(
        "/panel/decidir", json={"thread_id": "ord-no-existe", "respuesta": "aprobar"}
    )
    assert respuesta.status_code == 404


# ---------------------------------------------------------------------------
# El enlace de WhatsApp
# ---------------------------------------------------------------------------
def test_el_enlace_lleva_el_mensaje_escrito() -> None:
    enlace = panel.enlace_whatsapp("+57 313 424 7539", "Hola Brayan! Confirmas?")
    assert enlace.startswith("https://wa.me/573134247539?text=")
    assert "Confirmas" in enlace


def test_el_enlace_limpia_el_formato_del_numero() -> None:
    """Shopify entrega los telefonos con espacios, guiones y parentesis."""
    for escrito in ("+57 313 424 7539", "(313) 424-7539 ext", "57-313-424-7539"):
        assert "3134247539" in panel.enlace_whatsapp(escrito, "x")


def test_sin_telefono_no_hay_enlace() -> None:
    assert panel.enlace_whatsapp("", "hola") == ""
    assert panel.enlace_whatsapp("sin digitos", "hola") == ""
