"""Simulador de eventos externos, solo para el demo y los tests.

Hace de webhook de WhatsApp y de cron de vencimientos, para poder recorrer el
flujo completo sin levantar un servidor ni esperar 24 horas reales. Nada de
produccion depende de este modulo.
"""

from __future__ import annotations

from .config import settings
from .runtime import WAITING_CUSTOMER, Clock, Orchestrator, Outcome
from .tools import whatsapp

MAX_EVENTS = 12  # cota de seguridad: ningun pedido deberia necesitar tantos


def drive(
    orchestrator: Orchestrator,
    outcome: Outcome,
    human_answers: list[str] | None = None,
) -> Outcome:
    """Empuja un pedido hasta que termine o quede esperando a una persona.

    - Si espera al cliente, entrega la respuesta del guion; si el guion dice
      silencio, adelanta el reloj y dispara el barrido de vencimientos.
    - Si espera a un humano, usa la siguiente respuesta de `human_answers`.
      Sin respuestas disponibles, devuelve el pedido pendiente: es
      exactamente lo que pasa cuando nadie esta de guardia.
    """
    answers = list(human_answers or [])

    for _ in range(MAX_EVENTS):
        if not outcome.is_pending:
            return outcome

        if outcome.waiting_for == WAITING_CUSTOMER:
            request = outcome.request or {}
            phone = request.get("phone", "")
            reply = whatsapp.simulate_inbound(phone, int(request.get("attempt", 1)))

            if reply is None:
                # El cliente no contesta: se deja vencer la ventana.
                if isinstance(orchestrator.clock, Clock):
                    orchestrator.clock.advance(hours=settings.customer_reply_timeout_hours + 1)
                swept = {o.thread_id: o for o in orchestrator.sweep_timeouts()}
                nxt = swept.get(outcome.thread_id)
                if nxt is None:
                    return outcome
                outcome = nxt
            else:
                nxt = orchestrator.deliver_customer_reply(phone, reply)
                if nxt is None:
                    return outcome
                outcome = nxt
            continue

        if not answers:
            return outcome
        outcome = orchestrator.resolve_human(outcome.thread_id, answers.pop(0))

    return outcome


def process(
    orchestrator: Orchestrator,
    raw_order: dict,
    human_answers: list[str] | None = None,
) -> Outcome:
    """Arranca un pedido y lo lleva hasta donde pueda llegar solo."""
    return drive(orchestrator, orchestrator.start_order(raw_order), human_answers)
