"""Impresion paso a paso del estado del pedido en consola.

REGLA DE ESTE MODULO: nada de lo que hay aqui puede tumbar un pedido.

La consola es informativa; el pedido es la venta. Un terminal que no sabe
escribir un simbolo, una tuberia cerrada o un nombre con caracteres raros
tienen que degradar lo que se ve, nunca interrumpir el procesamiento. Por eso
todo lo que imprime pasa por `_safe_print`, que traga sus propias
excepciones.

Esto no es teorico: un `✓` mando abajo el primer pedido que entro por el
servidor de webhooks en Windows, con un `UnicodeEncodeError` que subio por
todo el grafo hasta devolverle 500 a Shopify.
"""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.json import JSON
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

console = Console()

# Todo texto que venga de un pedido, de Google o del cliente se escapa antes de
# imprimirse: un "[ROOFTOP]" o un "[/]" en una direccion romperia el markup de
# rich. Solo el markup que escribimos nosotros llega sin escapar.

AGENT_STYLE = {
    "GERENTE": "bold magenta",
    "VERIFICACION": "bold cyan",
    "CONCIERGE": "bold green",
    "LOGISTICA": "bold yellow",
    "HUMANO": "bold red",
}

_ICON = {"info": "•", "ok": "✓", "fail": "✗", "warn": "!", "wait": "…"}
# Para terminales que no saben escribir los de arriba (Windows con cp1252 es
# el caso comun). Se ve mas pobre, pero se ve.
_ICON_ASCII = {"info": "-", "ok": "OK", "fail": "X", "warn": "!", "wait": "..."}


# ---------------------------------------------------------------------------
# Salvaguardas
# ---------------------------------------------------------------------------
def _encoding() -> str | None:
    """Codificacion de la salida actual, o None si no la declara.

    Se consulta en cada llamada a proposito: `console.file` es dinamico, y en
    los tests `capsys` sustituye la salida por otra con otra codificacion.
    """
    return getattr(getattr(console, "file", None), "encoding", None)


def _encodable(texto: str) -> bool:
    codificacion = _encoding()
    if not codificacion:
        return True
    try:
        texto.encode(codificacion)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def _writable(texto: str) -> str:
    """Cambia por '?' lo que la salida no sepa escribir.

    Un cliente que se llame con caracteres que el terminal no soporta no
    puede costar una venta: se degrada el texto, no se pierde el pedido.
    """
    if _encodable(texto):
        return texto
    codificacion = _encoding() or "utf-8"
    return texto.encode(codificacion, errors="replace").decode(codificacion, errors="replace")


def _icon(kind: str) -> str:
    simbolo = _ICON.get(kind, _ICON["info"])
    return simbolo if _encodable(simbolo) else _ICON_ASCII.get(kind, "-")


def _safe_print(renderable: Any, plano: str = "") -> None:
    """Imprime sin poder propagar una excepcion a quien lo llamo.

    Si `rich` falla —codificacion, ancho, tuberia cerrada— se reintenta en
    texto plano ASCII. Si eso tambien falla, se calla: ningun pedido se
    pierde por no poder dibujarse.
    """
    try:
        console.print(renderable)
        return
    except Exception:  # noqa: BLE001 - a proposito: la consola no puede romper nada
        pass
    if not plano:
        return
    try:
        print(plano.encode("ascii", errors="replace").decode("ascii"))
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# Salidas
# ---------------------------------------------------------------------------
def header(title: str, subtitle: str = "") -> None:
    """`subtitle` admite markup a proposito; `title` es texto plano."""
    _safe_print("")
    _safe_print(
        Panel.fit(f"[bold white]{escape(_writable(title))}[/]\n{subtitle}", border_style="blue"),
        title,
    )


def step(agent: str, message: str, kind: str = "info") -> None:
    """Una linea de bitacora atribuida a un agente."""
    style = AGENT_STYLE.get(agent, "white")
    color = {"ok": "green", "fail": "red", "warn": "yellow", "wait": "cyan"}.get(kind, "white")
    _safe_print(
        f"  [{style}]{agent:<13}[/] [{color}]{_icon(kind)}[/] {escape(_writable(message))}",
        "  {0:<13} {1} {2}".format(agent, _ICON_ASCII.get(kind, "-"), message),
    )


def payload(title: str, data: Any) -> None:
    _safe_print(
        Panel(JSON.from_data(data), title=_writable(title), border_style="grey42", expand=False),
        "{0}\n{1}".format(title, json.dumps(data, indent=2, ensure_ascii=True, default=str)),
    )


def audit_table(entries: list[dict[str, Any]]) -> None:
    table = Table(title="Bitacora de auditoria", header_style="bold blue", expand=False)
    table.add_column("#", justify="right", style="grey62")
    table.add_column("Agente")
    table.add_column("Estado")
    table.add_column("Detalle", overflow="fold")
    for i, e in enumerate(entries, 1):
        table.add_row(
            str(i),
            f"[{AGENT_STYLE.get(e['agent'], 'white')}]{escape(_writable(e['agent']))}[/]",
            escape(_writable(e.get("status", ""))),
            escape(_writable(e.get("detail", ""))),
        )
    _safe_print(
        table,
        "\n".join(
            "{0}. {1} | {2} | {3}".format(i, e["agent"], e.get("status", ""), e.get("detail", ""))
            for i, e in enumerate(entries, 1)
        ),
    )


def verdict(approved: bool, title: str, detail: str) -> None:
    style = "bold green" if approved else "bold red"
    label = "PEDIDO ENVIADO A DROPI" if approved else "PEDIDO DETENIDO"
    _safe_print(
        Panel(
            f"[{style}]{label}[/]\n{escape(_writable(title))}\n"
            f"[grey70]{escape(_writable(detail))}[/]",
            border_style=style,
        ),
        "{0}\n{1}\n{2}".format(label, title, detail),
    )
