"""Cliente MCP de Dropi: el camino que esquiva el bloqueo por IP.

Durante semanas el despacho real estuvo detenido esperando que Dropi
autorizara la IP de esta maquina en su API REST. El 7 de octubre de 2026
publicaron un servidor MCP que **no mira la IP, mira el token**, y cuyo
servidor de autorizacion acepta registro dinamico de clientes. Es decir: este
programa puede sacar su propia credencial sin que nadie apruebe nada.

Los datos salieron de los metadatos publicos del propio servidor:

    https://mcp.dropi.co/.well-known/oauth-protected-resource
    https://integrations.dropi.co/bff/.well-known/oauth-authorization-server

De ahi que las URLs esten escritas aqui y no inventadas.

**Como se consigue el permiso.** Una sola vez, a mano:

    python main.py --autorizar-dropi

Eso registra el cliente, abre el navegador para que una persona apruebe en su
cuenta de Dropi, y guarda el `refresh_token` en el `.env`. De ahi en adelante
el programa renueva el acceso solo. El `refresh_token` es la credencial de
verdad: quien lo tenga opera la cuenta de Dropi. Vive en el `.env`, que esta
en `.gitignore`, y no se imprime en ningun log.

**Por que PKCE y cliente publico.** El servidor declara
`token_endpoint_auth_methods_supported: ["none"]`: no entrega secreto de
cliente. La seguridad la da PKCE (S256) mas el hecho de que el
`redirect_uri` sea `127.0.0.1`. Un cliente publico es lo correcto aqui; meter
un "secreto" inventado solo daria una falsa sensacion de seguridad.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from typing import Any
from urllib.parse import urlencode

from .base import ExternalApiError

SERVICE = "Dropi MCP"

MCP_URL = "https://mcp.dropi.co/mcp"
METADATA_URL = "https://integrations.dropi.co/bff/.well-known/oauth-authorization-server"
REDIRECT_URI = "http://127.0.0.1:8765/callback"
SCOPE = "mcp"

TIMEOUT_SECONDS = 30.0
#: Margen antes de que caduque el access token. Renovar justo en el limite
#: deja pedidos a medio crear cuando el reloj va un segundo adelantado.
MARGEN_RENOVACION = 60


# ---------------------------------------------------------------------------
# Descubrimiento
# ---------------------------------------------------------------------------
_metadatos: dict[str, Any] = {}


def descubrir() -> dict[str, Any]:
    """Lee los endpoints del servidor de autorizacion.

    No se escriben a mano a proposito: si Dropi los mueve, esto lo sigue sin
    que haya que tocar codigo.
    """
    global _metadatos
    if _metadatos:
        return _metadatos

    import httpx

    try:
        respuesta = httpx.get(METADATA_URL, timeout=TIMEOUT_SECONDS)
        respuesta.raise_for_status()
        _metadatos = respuesta.json()
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            SERVICE,
            "no se pudieron leer los metadatos OAuth: {0}".format(type(exc).__name__),
            transient=True,
        ) from exc
    return _metadatos


# ---------------------------------------------------------------------------
# Registro y autorizacion (se corren una sola vez, desde el CLI)
# ---------------------------------------------------------------------------
def registrar_cliente(nombre: str = "Veltrovo Agentes") -> str:
    """Registra este programa ante Dropi y devuelve el `client_id`.

    Es registro dinamico (RFC 7591): no hace falta que nadie de Dropi cree la
    aplicacion a mano. El `client_id` no es secreto; el permiso real lo da el
    paso siguiente, cuando una persona aprueba en su cuenta.
    """
    import httpx

    cuerpo = {
        "client_name": nombre,
        "redirect_uris": [REDIRECT_URI],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": SCOPE,
    }
    try:
        respuesta = httpx.post(
            descubrir()["registration_endpoint"], json=cuerpo, timeout=TIMEOUT_SECONDS
        )
        respuesta.raise_for_status()
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            SERVICE, "fallo el registro del cliente: {0}".format(type(exc).__name__)
        ) from exc

    client_id = (respuesta.json() or {}).get("client_id", "")
    if not client_id:
        raise ExternalApiError(SERVICE, "Dropi no devolvio client_id al registrar")
    return client_id


def generar_pkce() -> tuple[str, str]:
    """Devuelve (verifier, challenge) para PKCE S256."""
    verifier = base64.urlsafe_b64encode(os.urandom(64)).decode().rstrip("=")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


def url_de_autorizacion(client_id: str, challenge: str, estado: str) -> str:
    """Arma la URL que la persona abre para aprobar el acceso."""
    parametros = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "state": estado,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return "{0}?{1}".format(descubrir()["authorization_endpoint"], urlencode(parametros))


def canjear_codigo(client_id: str, codigo: str, verifier: str) -> dict[str, Any]:
    """Cambia el codigo de autorizacion por tokens."""
    return _pedir_token(
        {
            "grant_type": "authorization_code",
            "code": codigo,
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "code_verifier": verifier,
        }
    )


def refrescar(client_id: str, refresh_token: str) -> dict[str, Any]:
    """Renueva el acceso con el refresh token."""
    return _pedir_token(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
    )


def _pedir_token(datos: dict[str, str]) -> dict[str, Any]:
    """Llama al endpoint de token. El cuerpo NUNCA se registra en un log."""
    import httpx

    try:
        respuesta = httpx.post(
            descubrir()["token_endpoint"],
            data=datos,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=TIMEOUT_SECONDS,
        )
        respuesta.raise_for_status()
    except httpx.HTTPStatusError as exc:
        codigo = exc.response.status_code
        # Un refresh token revocado o vencido da 400/401 y no se cura solo:
        # hay que volver a correr --autorizar-dropi.
        raise ExternalApiError(
            SERVICE,
            "el servidor de tokens respondio HTTP {0}".format(codigo),
            transient=codigo >= 500,
        ) from exc
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            SERVICE, "fallo de red pidiendo token: {0}".format(type(exc).__name__), transient=True
        ) from exc
    return respuesta.json() or {}


# ---------------------------------------------------------------------------
# Acceso vigente
# ---------------------------------------------------------------------------
#: Token en memoria. No se persiste: dura minutos y guardarlo en disco solo
#: multiplicaria los sitios de donde se puede filtrar.
_acceso: dict[str, Any] = {"token": "", "vence": 0.0}


def _access_token() -> str:
    """Devuelve un access token vigente, renovandolo si hace falta."""
    from ..config import settings

    if _acceso["token"] and time.time() < _acceso["vence"] - MARGEN_RENOVACION:
        return str(_acceso["token"])

    if not settings.dropi_mcp_client_id or not settings.dropi_mcp_refresh_token:
        raise ExternalApiError(
            SERVICE,
            "falta la autorizacion de Dropi. Corre: python main.py --autorizar-dropi",
        )

    datos = refrescar(settings.dropi_mcp_client_id, settings.dropi_mcp_refresh_token)
    token = datos.get("access_token", "")
    if not token:
        raise ExternalApiError(SERVICE, "Dropi no devolvio access_token al renovar")

    _acceso["token"] = token
    _acceso["vence"] = time.time() + float(datos.get("expires_in", 3600) or 3600)
    return token


def olvidar_acceso() -> None:
    """Borra el token en memoria. Util en pruebas y tras un 401."""
    _acceso["token"] = ""
    _acceso["vence"] = 0.0


# ---------------------------------------------------------------------------
# Protocolo MCP
# ---------------------------------------------------------------------------
_sesion: dict[str, str] = {"id": ""}


def _parsear(texto: str) -> dict[str, Any]:
    """Entiende tanto JSON plano como un flujo SSE.

    El transporte HTTP de MCP puede responder `text/event-stream` aunque la
    peticion sea una sola. Tratar eso como JSON revienta con un error de
    parseo que no dice nada util.
    """
    texto = texto.strip()
    if not texto:
        return {}
    if not texto.startswith("event:") and not texto.startswith("data:"):
        return json.loads(texto)

    for linea in texto.splitlines():
        if linea.startswith("data:"):
            carga = linea[5:].strip()
            if carga and carga != "[DONE]":
                return json.loads(carga)
    return {}


def _rpc(metodo: str, parametros: dict[str, Any] | None = None) -> dict[str, Any]:
    """Una llamada JSON-RPC al servidor MCP."""
    import httpx

    cabeceras = {
        "Authorization": "Bearer {0}".format(_access_token()),
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-06-18",
    }
    if _sesion["id"]:
        cabeceras["Mcp-Session-Id"] = _sesion["id"]

    cuerpo = {"jsonrpc": "2.0", "id": secrets.randbelow(10**9), "method": metodo}
    if parametros is not None:
        cuerpo["params"] = parametros

    try:
        respuesta = httpx.post(MCP_URL, json=cuerpo, headers=cabeceras, timeout=TIMEOUT_SECONDS)
        if respuesta.status_code == 401:
            # El token se vencio antes de lo anunciado: se olvida para que el
            # proximo intento lo renueve. Es pasajero.
            olvidar_acceso()
            raise ExternalApiError(SERVICE, "autorizacion rechazada (401)", transient=True)
        respuesta.raise_for_status()
    except httpx.HTTPStatusError as exc:
        codigo = exc.response.status_code
        raise ExternalApiError(
            SERVICE, "HTTP {0}".format(codigo), transient=codigo >= 500 or codigo == 429
        ) from exc
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            SERVICE, "fallo de red: {0}".format(type(exc).__name__), transient=True
        ) from exc

    nueva_sesion = respuesta.headers.get("mcp-session-id")
    if nueva_sesion:
        _sesion["id"] = nueva_sesion

    datos = _parsear(respuesta.text)
    if "error" in datos:
        detalle = (datos["error"] or {}).get("message", "error sin detalle")
        raise ExternalApiError(SERVICE, str(detalle))
    return datos.get("result") or {}


def _asegurar_sesion() -> None:
    """Hace el `initialize` del protocolo si aun no se ha hecho."""
    if _sesion["id"]:
        return
    _rpc(
        "initialize",
        {
            "protocolVersion": "2026-06-18",
            "capabilities": {},
            "clientInfo": {"name": "novamarket-agents", "version": "1.0"},
        },
    )


def llamar_herramienta(nombre: str, argumentos: dict[str, Any]) -> Any:
    """Invoca una herramienta del MCP y devuelve su contenido ya desempacado.

    MCP envuelve el resultado en una lista de bloques de contenido. El
    llamador no deberia tener que saber eso.
    """
    _asegurar_sesion()
    resultado = _rpc("tools/call", {"name": nombre, "arguments": argumentos})

    if resultado.get("isError"):
        texto = " ".join(
            bloque.get("text", "") for bloque in (resultado.get("content") or [])
        ).strip()
        raise ExternalApiError(SERVICE, texto or "la herramienta {0} fallo".format(nombre))

    if "structuredContent" in resultado:
        return resultado["structuredContent"]

    bloques = resultado.get("content") or []
    textos = [b.get("text", "") for b in bloques if b.get("type") == "text"]
    unido = "\n".join(t for t in textos if t).strip()
    try:
        return json.loads(unido)
    except (ValueError, TypeError):
        return unido


def herramientas_disponibles() -> list[str]:
    """Nombres de las herramientas que expone el servidor. Util para
    diagnosticar cuando Dropi cambia algo."""
    _asegurar_sesion()
    return [t.get("name", "") for t in (_rpc("tools/list").get("tools") or [])]
