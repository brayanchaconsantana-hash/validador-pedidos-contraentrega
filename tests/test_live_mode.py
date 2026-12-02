"""Modo live por integracion.

La regla: cerrado por defecto. Para que algo toque el mundo real hay que
nombrarlo en `NOVAMARKET_LIVE`. Un despliegue mal configurado se queda
mockeado, no mandando WhatsApps a clientes de verdad.
"""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from novamarket import config
from novamarket.tools import dropi as dropi_tool
from novamarket.tools import google_maps as maps_tool
from novamarket.tools import shopify as shopify_tool
from novamarket.tools import whatsapp as whatsapp_tool
from novamarket.tools.base import ExternalApiError

MODULOS_CON_SETTINGS = (maps_tool, shopify_tool, config)


def respuesta_ok(url: str, payload: dict | None = None) -> httpx.Response:
    """Respuesta con `request` adjunto: `raise_for_status()` lo necesita."""
    return httpx.Response(
        200,
        json=payload or {"status": "ZERO_RESULTS", "results": []},
        request=httpx.Request("GET", url),
    )


@pytest.fixture
def live(monkeypatch):
    """Activa integraciones concretas para un test."""

    def _set(*integraciones: str, **overrides):
        nuevo = replace(
            config.settings, live_integrations=frozenset(integraciones), **overrides
        )
        for modulo in MODULOS_CON_SETTINGS:
            monkeypatch.setattr(modulo, "settings", nuevo, raising=False)
        return nuevo

    return _set


# ---------------------------------------------------------------------------
# Por defecto no hay nada conectado
# ---------------------------------------------------------------------------
def test_por_defecto_todo_esta_mockeado() -> None:
    for integracion in config.INTEGRATIONS:
        assert config.settings.is_live(integracion) is False


def test_sin_live_la_geocodificacion_usa_el_mock(monkeypatch) -> None:
    def _no_llamar(*_a, **_k):
        raise AssertionError("no deberia salir a la red")

    monkeypatch.setattr(httpx, "get", _no_llamar)
    respuesta = maps_tool.geocode("Carrera 27 # 36-14, Apto 502, Bucaramanga, Santander, CO")
    assert respuesta["status"] == "OK"


# ---------------------------------------------------------------------------
# Geocodificacion real
# ---------------------------------------------------------------------------
def test_con_maps_live_sale_a_la_api_real(live, monkeypatch) -> None:
    live("maps", google_maps_api_key="clave-de-prueba")
    llamadas: list[dict] = []

    def _fake_get(url, params=None, timeout=None):
        llamadas.append({"url": url, "params": params, "timeout": timeout})
        return respuesta_ok(url)

    monkeypatch.setattr(httpx, "get", _fake_get)

    maps_tool.geocode("Calle 1 # 2-3, Bucaramanga, Santander, CO")

    assert llamadas[0]["url"] == maps_tool.GEOCODE_URL
    assert llamadas[0]["params"]["key"] == "clave-de-prueba"
    assert llamadas[0]["timeout"] == maps_tool.TIMEOUT_SECONDS


def test_la_busqueda_se_restringe_a_los_paises_habilitados(live, monkeypatch) -> None:
    """Sin esto, una direccion ambigua puede resolverse en otro pais."""
    live("maps", google_maps_api_key="clave", allowed_countries=("CO",))
    capturado: dict = {}

    def _fake_get(url, params=None, timeout=None):
        capturado.update(params)
        return respuesta_ok(url)

    monkeypatch.setattr(httpx, "get", _fake_get)
    maps_tool.geocode("Calle 1")
    assert capturado["components"] == "country:CO"


def test_maps_live_sin_clave_escala_en_vez_de_mockear(live) -> None:
    """Callarse y usar el mock seria peor: creerias que estas verificando."""
    live("maps", google_maps_api_key="")
    with pytest.raises(ExternalApiError, match="GOOGLE_MAPS_API_KEY"):
        maps_tool.geocode("Calle 1")


@pytest.mark.parametrize("status", [500, 503])
def test_un_error_http_de_google_se_convierte_en_escalamiento(live, monkeypatch, status) -> None:
    live("maps", google_maps_api_key="clave")

    def _fake_get(url, params=None, timeout=None):
        return httpx.Response(status, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", _fake_get)
    with pytest.raises(ExternalApiError) as error:
        maps_tool.geocode("Calle 1")
    assert str(status) in error.value.detail


def test_un_fallo_de_red_se_convierte_en_escalamiento(live, monkeypatch) -> None:
    live("maps", google_maps_api_key="clave")

    def _fake_get(url, params=None, timeout=None):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(httpx, "get", _fake_get)
    with pytest.raises(ExternalApiError, match="red"):
        maps_tool.geocode("Calle 1")


def test_la_clave_nunca_aparece_en_el_error(live, monkeypatch) -> None:
    live("maps", google_maps_api_key="CLAVE-SUPER-SECRETA")

    def _fake_get(url, params=None, timeout=None):
        raise httpx.ConnectTimeout("fallo con key=CLAVE-SUPER-SECRETA en la url")

    monkeypatch.setattr(httpx, "get", _fake_get)
    with pytest.raises(ExternalApiError) as error:
        maps_tool.geocode("Calle 1")
    assert "CLAVE-SUPER-SECRETA" not in str(error.value)


# ---------------------------------------------------------------------------
# Integraciones sin cliente real: se niegan en voz alta
# ---------------------------------------------------------------------------
def test_whatsapp_live_sin_credenciales_escala(live, monkeypatch) -> None:
    """WhatsApp ya tiene cliente real: se queja de lo que falta, no de existir."""
    nuevo = live("whatsapp")
    monkeypatch.setattr(whatsapp_tool, "settings", nuevo, raising=False)
    with pytest.raises(ExternalApiError, match="WHATSAPP_TOKEN"):
        whatsapp_tool.send_message("+573114567890", "hola")


# Dropi ya tiene cliente real: despacha por MCP, no por la API REST. La API
# exigia que la IP de esta maquina estuviera en una lista blanca que nunca
# autorizaron; el MCP mira el token. Estos casos cuidan que, al estar en
# vivo, el fallo sea explicito y accionable en vez de un despacho inventado.
def test_dropi_live_sin_articulos_no_despacha(live) -> None:
    live("dropi")
    with pytest.raises(ExternalApiError, match="no tiene articulos"):
        dropi_tool.create_order({"shopify_reference": "NM-1", "phone": "+57311"})


def test_dropi_live_escala_si_el_sku_no_esta_mapeado(live) -> None:
    """La regla de no inventar, aplicada al producto.

    Sin el puente SKU -> id de Dropi el sistema no sabe QUE despachar. Elegir
    "uno parecido" mandaria otra cosa a la casa del cliente, asi que se
    detiene y pide el dato.
    """
    live("dropi", dropi_sku_map={})
    payload = {
        "shopify_reference": "NM-1",
        "phone": "+57311",
        "products": [{"sku": "CIN-CRP-01", "price": 129900, "quantity": 1}],
    }
    with pytest.raises(ExternalApiError, match="DROPI_SKU_MAP"):
        dropi_tool.create_order(payload)


def test_dropi_live_sin_autorizacion_dice_como_arreglarlo(live) -> None:
    """Con el SKU mapeado pero sin token, el error ensena el comando exacto."""
    live("dropi", dropi_sku_map={"CIN-CRP-01": 1847013},
         dropi_mcp_client_id="", dropi_mcp_refresh_token="")
    payload = {
        "shopify_reference": "NM-1",
        "phone": "+57311",
        "type": "WITH COLLECTION",
        "products": [{"sku": "CIN-CRP-01", "price": 129900, "quantity": 1}],
    }
    with pytest.raises(ExternalApiError, match="autorizar-dropi"):
        dropi_tool.create_order(payload)


def test_shopify_write_live_se_niega_en_vez_de_fingir(live) -> None:
    live("shopify_write")
    decision = shopify_tool.Decision(order_id="NM-1", approved=False, halt_reason="X")
    with pytest.raises(ExternalApiError, match="shopify_write"):
        shopify_tool.apply_decision(decision)


# ---------------------------------------------------------------------------
# La herramienta de calibracion
# ---------------------------------------------------------------------------
def _resultado(location_type="ROOFTOP", city="Bucaramanga", country="CO", partial=False):
    resultado = {
        "formatted_address": "{0}, Colombia".format(city),
        "place_id": "p",
        "geometry": {"location": {}, "location_type": location_type},
        "address_components": [
            {"short_name": city, "long_name": city, "types": ["locality"]},
            {"short_name": country, "long_name": country, "types": ["country"]},
        ],
    }
    if partial:
        resultado["partial_match"] = True
    return {"status": "OK", "results": [resultado]}


def test_el_calibrador_se_niega_si_maps_no_esta_live(tmp_path, monkeypatch, capsys) -> None:
    """Contra el mock, el porcentaje que reporte no significaria nada."""
    import main as cli

    archivo = tmp_path / "direcciones.txt"
    archivo.write_text("Calle 1, Bucaramanga\n", encoding="utf-8")
    monkeypatch.setattr(cli, "settings", replace(config.settings, live_integrations=frozenset()))

    cli.cmd_calibrate(str(archivo))
    assert "NOVAMARKET_LIVE=maps" in capsys.readouterr().out


def test_el_calibrador_separa_aceptadas_revision_y_rechazadas(
    tmp_path, monkeypatch, capsys
) -> None:
    import main as cli

    archivo = tmp_path / "direcciones.txt"
    archivo.write_text(
        "# comentario que se ignora\n"
        "Buena, Bucaramanga, CO | Bucaramanga\n"
        "Con complemento, Bucaramanga, CO | Bucaramanga\n"
        "Imprecisa, Bucaramanga, CO | Bucaramanga\n"
        "Otra ciudad, CO | Medellin\n",
        encoding="utf-8",
    )

    nuevo = replace(
        config.settings,
        live_integrations=frozenset({"maps"}),
        google_maps_api_key="clave",
    )
    for modulo in (*MODULOS_CON_SETTINGS, cli):
        monkeypatch.setattr(modulo, "settings", nuevo, raising=False)

    respuestas = [
        _resultado("ROOFTOP"),
        _resultado("ROOFTOP", partial=True),          # -> a revision
        _resultado("APPROXIMATE"),                    # -> rechazo por precision
        _resultado("ROOFTOP", city="Bogota"),         # -> rechazo por ciudad
    ]
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, params=None, timeout=None: respuesta_ok(url, respuestas.pop(0)),
    )

    cli.cmd_calibrate(str(archivo))
    salida = capsys.readouterr().out

    assert "A REVISION" in salida
    assert "Aceptadas solas" in salida and "1 (25%)" in salida
    assert "A revision humana" in salida
    assert "DIRECCION_IMPRECISA" in salida
    assert "CIUDAD_NO_COINCIDE" in salida
    assert "COINCIDENCIA_PARCIAL" in salida
    # 2 de 4 rechazadas de plano: pasa del 30% y tiene que avisar.
    assert "Se rechaza el 50% de plano" in salida


def test_el_calibrador_no_alarma_cuando_casi_todo_pasa(tmp_path, monkeypatch, capsys) -> None:
    """Una que va a revision no es una venta perdida: es una decision aplazada."""
    import main as cli

    archivo = tmp_path / "direcciones.txt"
    archivo.write_text("Una, CO | Bucaramanga\nOtra, CO | Bucaramanga\n", encoding="utf-8")

    nuevo = replace(
        config.settings, live_integrations=frozenset({"maps"}), google_maps_api_key="clave"
    )
    for modulo in (*MODULOS_CON_SETTINGS, cli):
        monkeypatch.setattr(modulo, "settings", nuevo, raising=False)

    respuestas = [_resultado("ROOFTOP"), _resultado("ROOFTOP", partial=True)]
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, params=None, timeout=None: respuesta_ok(url, respuestas.pop(0)),
    )

    cli.cmd_calibrate(str(archivo))
    salida = capsys.readouterr().out
    assert "El 100% sigue adelante" in salida
    assert "Se rechaza" not in salida


# ---------------------------------------------------------------------------
# Guardar la clave en .env
# ---------------------------------------------------------------------------
ENV_DE_EJEMPLO = """\
# Configuracion local.

# PASO 1: pega aqui tu clave.
# Queda algo asi:  GOOGLE_MAPS_API_KEY=AIzaSyD-ejemplo
GOOGLE_MAPS_API_KEY=

NOVAMARKET_LIVE=maps
"""


def test_la_clave_se_escribe_en_la_linea_correcta(tmp_path) -> None:
    """La trampa: hay un comentario que MENCIONA la variable.

    Un reemplazo ingenuo pisaria el comentario y dejaria la asignacion real
    vacia, con lo que la clave parece guardada y no lo esta.
    """
    import main as cli

    env = tmp_path / ".env"
    env.write_text(ENV_DE_EJEMPLO, encoding="utf-8")

    cli.write_env_key(env, "GOOGLE_MAPS_API_KEY", "AIzaSyNUEVA")

    lineas = env.read_text(encoding="utf-8").splitlines()
    assert "GOOGLE_MAPS_API_KEY=AIzaSyNUEVA" in lineas
    assert "# Queda algo asi:  GOOGLE_MAPS_API_KEY=AIzaSyD-ejemplo" in lineas
    assert lineas.count("GOOGLE_MAPS_API_KEY=AIzaSyNUEVA") == 1


def test_guardar_la_clave_no_borra_el_resto(tmp_path) -> None:
    import main as cli

    env = tmp_path / ".env"
    env.write_text(ENV_DE_EJEMPLO, encoding="utf-8")
    cli.write_env_key(env, "GOOGLE_MAPS_API_KEY", "AIzaSyNUEVA")
    contenido = env.read_text(encoding="utf-8")
    assert "NOVAMARKET_LIVE=maps" in contenido
    assert "# Configuracion local." in contenido


def test_si_la_variable_no_existe_se_agrega(tmp_path) -> None:
    import main as cli

    env = tmp_path / ".env"
    env.write_text("NOVAMARKET_LIVE=maps\n", encoding="utf-8")
    cli.write_env_key(env, "GOOGLE_MAPS_API_KEY", "AIzaSyNUEVA")
    assert "GOOGLE_MAPS_API_KEY=AIzaSyNUEVA" in env.read_text(encoding="utf-8")


def test_si_el_archivo_no_existe_se_crea(tmp_path) -> None:
    import main as cli

    env = tmp_path / ".env"
    cli.write_env_key(env, "GOOGLE_MAPS_API_KEY", "AIzaSyNUEVA")
    assert env.read_text(encoding="utf-8").strip() == "GOOGLE_MAPS_API_KEY=AIzaSyNUEVA"


def test_reemplazar_dos_veces_no_duplica_la_linea(tmp_path) -> None:
    import main as cli

    env = tmp_path / ".env"
    env.write_text(ENV_DE_EJEMPLO, encoding="utf-8")
    cli.write_env_key(env, "GOOGLE_MAPS_API_KEY", "AIzaSyUNA")
    cli.write_env_key(env, "GOOGLE_MAPS_API_KEY", "AIzaSyOTRA")
    lineas = env.read_text(encoding="utf-8").splitlines()
    assert sum(1 for l in lineas if l.startswith("GOOGLE_MAPS_API_KEY=")) == 1
    assert "GOOGLE_MAPS_API_KEY=AIzaSyOTRA" in lineas


def test_del_portapapeles_se_toma_la_primera_linea_util() -> None:
    """Get-Clipboard devuelve saltos de linea y a veces espacios."""
    import main as cli

    assert cli.pick_key_from_text("AIzaSyABC\r\n") == "AIzaSyABC"
    assert cli.pick_key_from_text("\n\n  AIzaSyABC  \n") == "AIzaSyABC"
    assert cli.pick_key_from_text("") == ""
    assert cli.pick_key_from_text("\n \n") == ""


def test_el_demo_se_simula_aunque_maps_este_en_vivo(live, monkeypatch) -> None:
    """El demo son escenarios guionados: en vivo probarian otra cosa.

    NM-1007 simula una caida de Google; contra la API real geocodifica bien y
    el escenario deja de significar lo que dice su etiqueta. Ademas gastaria
    llamadas de verdad en cada corrida.
    """
    import main as cli

    nuevo = live("maps", google_maps_api_key="clave")
    monkeypatch.setattr(cli, "settings", nuevo, raising=False)

    def _no_llamar(*_a, **_k):
        raise AssertionError("el demo no debe salir a la red")

    monkeypatch.setattr(httpx, "get", _no_llamar)

    with cli.all_mocked() as simulado:
        assert simulado.is_live("maps") is False
        # Y el geocoder responde desde los mocks, sin tocar httpx.
        assert maps_tool.geocode("Calle Falsa 123, Springfield, Santander, CO")["status"] == (
            "ZERO_RESULTS"
        )

    # Al salir del bloque, la configuracion real vuelve intacta.
    assert maps_tool.settings.is_live("maps") is True


def test_una_integracion_se_activa_solo_con_todas_sus_variables(tmp_path, monkeypatch) -> None:
    """Dejarla en vivo a medias haria fallar cada llamada."""
    import main as cli

    env = tmp_path / ".env"
    env.write_text("GOOGLE_MAPS_API_KEY=\nNOVAMARKET_LIVE=\n", encoding="utf-8")
    monkeypatch.setattr(cli, "ENV_PATH", env)
    monkeypatch.setattr(cli, "settings", replace(config.settings, live_integrations=frozenset()))
    monkeypatch.setattr(cli, "read_clipboard", lambda: "")
    monkeypatch.setattr("getpass.getpass", lambda _p: "TOKEN-LARGO-DE-META-123456")

    # Con solo el token, whatsapp NO se activa: falta el numero.
    cli.cmd_set_secret("whatsapp-token")
    assert "NOVAMARKET_LIVE=" in env.read_text(encoding="utf-8")
    assert "NOVAMARKET_LIVE=whatsapp" not in env.read_text(encoding="utf-8")

    # Al llegar el numero, se activa sola.
    monkeypatch.setattr("getpass.getpass", lambda _p: "123456789")
    cli.cmd_set_secret("whatsapp-numero")
    assert "NOVAMARKET_LIVE=whatsapp" in env.read_text(encoding="utf-8")


def test_cada_secreto_exige_su_propio_largo_minimo(tmp_path, monkeypatch, capsys) -> None:
    """Un nombre de plantilla es corto; un token de Meta, no."""
    import main as cli

    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "ENV_PATH", env)
    monkeypatch.setattr(cli, "read_clipboard", lambda: "")

    monkeypatch.setattr("getpass.getpass", lambda _p: "corto")
    cli.cmd_set_secret("whatsapp-token")          # exige 20
    assert "demasiado corto" in capsys.readouterr().out

    monkeypatch.setattr("getpass.getpass", lambda _p: "hello_world")
    cli.cmd_set_secret("whatsapp-plantilla")      # exige 3
    assert "WHATSAPP_TEMPLATE=hello_world" in env.read_text(encoding="utf-8")


def test_activar_maps_no_activa_las_demas(live) -> None:
    """El interruptor es por integracion, no un modo global."""
    nuevo = live("maps", google_maps_api_key="clave")
    assert nuevo.is_live("maps") is True
    assert nuevo.is_live("whatsapp") is False
    assert nuevo.is_live("dropi") is False
    assert nuevo.is_live("shopify_write") is False
