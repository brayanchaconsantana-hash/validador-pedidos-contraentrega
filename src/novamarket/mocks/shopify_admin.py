"""Estado simulado de la Admin API de Shopify para la escritura de vuelta.

Guarda lo que se le habria hecho a cada pedido, para poder verificarlo sin
tocar una tienda real. `MOCK_WRITEBACK_FAILURES` permite simular la caida de
la API en pedidos concretos.
"""

from __future__ import annotations

from typing import Any

#: order_id -> {"tags": [...], "notes": [...], "cancelled": bool}
WRITEBACK_LOG: dict[str, dict[str, Any]] = {}

#: order_id -> mensaje de error. Si el id esta aqui, la llamada falla.
MOCK_WRITEBACK_FAILURES: dict[str, str] = {}


def reset() -> None:
    """Limpia el estado simulado. Lo usan los tests entre casos."""
    WRITEBACK_LOG.clear()
    MOCK_WRITEBACK_FAILURES.clear()


def record(order_id: str) -> dict[str, Any]:
    return WRITEBACK_LOG.setdefault(
        order_id, {"tags": [], "notes": [], "cancelled": False, "cancel_reason": None}
    )
