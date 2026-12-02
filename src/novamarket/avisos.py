"""Avisos en el escritorio cuando un pedido necesita a una persona.

Sin esto el sistema espera callado a que alguien abra la bandeja. Un pedido
que queda esperando una decision a las nueve de la noche se queda ahi hasta
que a alguien se le ocurra mirar, y el cliente que confirmo y no ve
movimiento en dos dias se arrepiente.

MISMA REGLA QUE LA CONSOLA: avisar es informativo, el pedido es la venta.
Nada de este modulo puede propagar una excepcion. Si PowerShell no esta, si
el toast falla, si el sonido no suena: el pedido sigue su camino igual.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from .config import settings

# El toast necesita un AppUserModelID ya registrado en Windows. Se usa el de
# PowerShell porque siempre existe; registrar uno propio obligaria a instalar
# un acceso directo en el menu de inicio para ganar solo el icono.
_APPID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"

# `GetElementsByTagName` devuelve una coleccion VIVA: guardarla en una
# variable y luego indexarla revienta con "Coleccion modificada" en cuanto se
# le anade el primer nodo. Por eso se vuelve a pedir en cada linea.
_GUION = """
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
$p = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$p.GetElementsByTagName('text').Item(0).AppendChild($p.CreateTextNode($env:NM_TITULO)) | Out-Null
$p.GetElementsByTagName('text').Item(1).AppendChild($p.CreateTextNode($env:NM_CUERPO)) | Out-Null
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:NM_APPID).Show([Windows.UI.Notifications.ToastNotification]::new($p))
[System.Media.SystemSounds]::Exclamation.Play()
Start-Sleep -Milliseconds 400
"""


def avisar(titulo: str, cuerpo: str) -> bool:
    """Muestra un aviso con sonido. Devuelve si se llego a lanzar.

    El texto viaja por variables de entorno y no incrustado en el guion: un
    nombre de cliente con una comilla romperia el script, y uno con un
    `; Remove-Item` seria peor que romperlo.
    """
    if not settings.desktop_alerts or not sys.platform.startswith("win"):
        return False
    try:
        entorno = {"NM_TITULO": titulo, "NM_CUERPO": cuerpo, "NM_APPID": _APPID}
        subprocess.Popen(  # noqa: S603 - sin shell, sin texto del usuario en el comando
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _GUION,
            ],
            env={**_entorno_base(), **entorno},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception:  # noqa: BLE001 - a proposito: avisar no puede tumbar un pedido
        return False


def _entorno_base() -> dict[str, str]:
    import os

    return dict(os.environ)


def por_pedido(outcome: Any) -> bool:
    """Avisa si ESTE pedido quedo esperando a una persona.

    Solo por lo que necesita accion humana. Avisar de cada pedido que entra
    convertiria los avisos en ruido, y el ruido se ignora.
    """
    if outcome is None or getattr(outcome, "waiting_for", None) != "HUMANO":
        return False
    peticion = getattr(outcome, "request", None) or {}
    return avisar(
        "{0}: pedido {1}".format(settings.nombre_comercial, getattr(outcome, "order_id", "")),
        peticion.get("question") or "Un pedido necesita tu decision.",
    )
