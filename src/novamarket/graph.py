"""Cableado del equipo: la maquina de estados que ejecuta el Gerente.

    START
      |
      v
  [ intake ]  ---- dato faltante ------> [ human_review ]
      |                                        ^  |
      | datos completos                        |  | reanuda
      v                                        |  v
  [ verify_address ] -- API caida --------> ----+
      |          \
      |           `-- direccion invalida --> [ halt ]  (FIN)
      | direccion real y precisa
      v
  [ concierge_send ]  <--------------------.
      |   (envia el WhatsApp)              | reintento
      v                                    |
  [ concierge_await ] ---- ambiguo --------'
      |          \
      |           `-- "no" / silencio -----> [ halt ]  (FIN)
      |           `-- ambiguo agotado -----> [ human_review ]
      | "si" explicito
      v
  [ push_to_dropi ] -- API caida ---------> [ human_review ]
      |
      v
  [ finish ]  (FIN)

Dos pausas distintas, resueltas por actores distintos:

  * `concierge_await` se congela con `interrupt()` esperando un mensaje
    entrante de WhatsApp. Lo despierta el webhook, o el barrido de
    vencimientos con el centinela `TIMEOUT_SENTINEL`.
  * `human_review` se congela esperando a una persona del equipo.

En ambos casos el proceso puede morirse: el estado esta en el checkpointer.

Ningun LLM decide el ruteo: lo deciden `_router` y `_route_after_await`.
"""

from __future__ import annotations

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from .agents.concierge import await_reply, send_confirmation
from .agents.logistics import push_to_dropi
from .agents.manager import finish_node, halt_node, human_review, intake
from .agents.verification import verify_address
from .state import OrderState

HALT = "halt"
HUMAN = "human_review"
SEND = "concierge_send"
AWAIT = "concierge_await"
DROPI = "push_to_dropi"

# Nodos a los que el humano puede devolver el flujo tras un escalamiento.
RESUMABLE = ("intake", "verify_address", SEND, AWAIT, DROPI)


def _router(ok_node: str):
    """Ruteo determinista comun a los nodos de trabajo.

    Prioridad: un corte gana sobre un escalamiento, y un escalamiento gana
    sobre continuar. Nunca se avanza con una duda sin resolver.
    """

    def route(state: OrderState) -> str:
        if state.get("halted"):
            return HALT
        if state.get("human_request"):
            return HUMAN
        return ok_node

    return route


def _route_after_await(state: OrderState) -> str:
    """Igual que `_router`, mas la rama de reintento del Concierge."""
    if state.get("halted"):
        return HALT
    if state.get("human_request"):
        return HUMAN
    if state.get("retry_contact"):
        return SEND
    return DROPI


def _route_after_human(state: OrderState) -> str:
    """Devuelve el flujo al nodo que escalo, o lo cierra si el humano aborto."""
    if state.get("halted"):
        return HALT
    target = state.get("resume_to")
    return target if target in RESUMABLE else HALT


def build_graph(checkpointer: BaseCheckpointSaver | None = None):
    """Compila el grafo.

    El checkpointer es obligatorio para `interrupt()`. Por defecto usa
    `MemorySaver`, que sirve para tests unitarios pero NO para produccion:
    un pedido pausado no sobrevive al reinicio. La aplicacion real inyecta
    aqui el `SqliteSaver` (o `PostgresSaver`) desde `persistence.py`.
    """
    builder = StateGraph(OrderState)

    builder.add_node("intake", intake)
    builder.add_node("verify_address", verify_address)
    builder.add_node(SEND, send_confirmation)
    builder.add_node(AWAIT, await_reply)
    builder.add_node(DROPI, push_to_dropi)
    builder.add_node(HUMAN, human_review)
    builder.add_node(HALT, halt_node)
    builder.add_node("finish", finish_node)

    builder.add_edge(START, "intake")

    for node, ok_node in (
        ("intake", "verify_address"),
        ("verify_address", SEND),
        (SEND, AWAIT),
        (DROPI, "finish"),
    ):
        builder.add_conditional_edges(
            node,
            _router(ok_node),
            {ok_node: ok_node, HUMAN: HUMAN, HALT: HALT},
        )

    builder.add_conditional_edges(
        AWAIT,
        _route_after_await,
        {DROPI: DROPI, SEND: SEND, HUMAN: HUMAN, HALT: HALT},
    )

    builder.add_conditional_edges(
        HUMAN,
        _route_after_human,
        {**{n: n for n in RESUMABLE}, HALT: HALT},
    )

    builder.add_edge(HALT, END)
    builder.add_edge("finish", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())
