"""Helpers compartidos por los agentes: bitacora, cortes y escalamientos."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .. import console_ui
from ..state import HaltReason, HumanRequestKind, OrderStatus


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def emit(agent: str, status: str, detail: str, kind: str = "info") -> dict[str, Any]:
    """Imprime un paso en consola y devuelve su entrada de auditoria."""
    console_ui.step(agent, detail, kind)
    return {"agent": agent, "status": status, "detail": detail, "at": now_iso()}


def halt(agent: str, reason: HaltReason, detail: str) -> dict[str, Any]:
    """Corta el pedido. El grafo ya no puede llegar a Dropi."""
    return {
        "status": OrderStatus.HALTED.value,
        "halted": True,
        "halt_reason": reason.value,
        "halt_detail": detail,
        "human_request": None,
        "audit": [emit(agent, OrderStatus.HALTED.value, "DETENIDO ({0}): {1}".format(reason.value, detail), "fail")],
    }


def escalate(
    agent: str,
    kind: HumanRequestKind,
    question: str,
    resume_to: str,
    *,
    field: str | None = None,
    options: list[str] | None = None,
    context: dict[str, Any] | None = None,
    approve_action: str | None = None,
) -> dict[str, Any]:
    """Detiene la ejecucion y le pregunta al humano.

    Regla del CLAUDE.md: ante una API caida, un dato faltante o una
    excepcion logica no resoluble, NO se asume ni se inventa nada.

    `approve_action` declara QUE compuerta abre un "aprobar" en este
    escalamiento concreto. Sin eso, el Gerente tendria que adivinarlo, y una
    aprobacion de direccion podria acabar dando por confirmado al cliente.
    """
    return {
        "status": OrderStatus.NEEDS_HUMAN.value,
        "human_request": {
            "kind": kind.value,
            "agent": agent,
            "question": question,
            "field": field,
            "options": options or [],
            "context": context or {},
            "approve_action": approve_action,
        },
        "resume_to": resume_to,
        "audit": [
            emit(
                agent,
                OrderStatus.NEEDS_HUMAN.value,
                "ESCALADO A HUMANO ({0}): {1}".format(kind.value, question),
                "warn",
            )
        ],
    }
