"""Configuracion de pytest: hace importable `novamarket` y aisla los tests.

IMPORTANTE: estas variables se fijan ANTES de importar nada de `novamarket`,
porque `config.py` llama a `load_dotenv()` al importarse.

`load_dotenv()` no pisa lo que ya esta en el entorno, asi que fijarlas aqui
hace que el `.env` del desarrollador quede ignorado durante los tests. Sin
esto, la suite depende de la maquina: basta con que alguien ponga
`NOVAMARKET_LIVE=maps` en su `.env` para que 47 tests empiecen a fallar por
motivos que no tienen nada que ver con el codigo.
"""

import os
import sys
from pathlib import Path

_DEFAULTS = {
    # Ninguna integracion habla con el mundo real durante los tests.
    "NOVAMARKET_LIVE": "",
    "GOOGLE_MAPS_API_KEY": "",
    # Reglas de negocio en sus valores por defecto.
    "NOVAMARKET_MAX_CONFIRM_ATTEMPTS": "2",
    "NOVAMARKET_REPLY_TIMEOUT_HOURS": "24",
    "NOVAMARKET_ALLOWED_COUNTRIES": "CO",
    "NOVAMARKET_PARTIAL_MATCH": "revisar",
    "NOVAMARKET_COUNTRY_CODE": "57",
    "NOVAMARKET_CANCELAR_DETENIDOS": "false",
    # Sin esto, cada escenario que escala a un humano lanza un aviso real:
    # PowerShell abriendose decenas de veces y el escritorio lleno de toasts.
    "NOVAMARKET_AVISOS": "false",
    # El panel apagado por defecto: cada test que lo necesite pone su clave.
    "NOVAMARKET_PANEL_TOKEN": "",
    "NOVAMARKET_SWEEP_INTERVAL": "300",
    # Se reintenta igual que en produccion, pero sin esperas: si no, cada
    # escenario con una API caida sumaria segundos a la suite.
    "NOVAMARKET_REINTENTOS": "3",
    "NOVAMARKET_REINTENTO_BASE": "0",
    # Cada test inyecta los secretos que necesita.
    "SHOPIFY_WEBHOOK_SECRET": "",
    "WHATSAPP_APP_SECRET": "",
    "WHATSAPP_VERIFY_TOKEN": "",
}
os.environ.update(_DEFAULTS)

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import pytest  # noqa: E402

from novamarket.config import settings  # noqa: E402
from novamarket.mocks import shopify_admin  # noqa: E402


def test_config_aislada_del_env_del_desarrollador() -> None:
    """Guardia: si esto falla, la suite esta leyendo el .env real."""
    assert settings.live_integrations == frozenset()
    assert settings.cancel_halted_orders is False
    assert settings.desktop_alerts is False, "los tests no pueden lanzar avisos reales"
    assert settings.panel_token == ""


@pytest.fixture(autouse=True)
def _consola_ancha():
    """Ancho fijo para la consola durante los tests.

    `rich` recorta el contenido de las tablas segun el ancho del terminal. Sin
    fijarlo, un test que busca un texto en una tabla pasa o falla segun donde
    se ejecute, que es exactamente el tipo de fragilidad que hace que una
    suite deje de creerse.
    """
    from novamarket import console_ui

    anterior = console_ui.console.width
    console_ui.console.width = 200
    yield
    console_ui.console.width = anterior


@pytest.fixture(autouse=True)
def _reset_shopify_writeback():
    """La tienda simulada es estado global: se limpia entre casos."""
    shopify_admin.reset()
    yield
    shopify_admin.reset()
