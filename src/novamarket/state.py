"""Estado compartido del grafo y vocabulario del dominio.

`OrderState` es la unica estructura que viaja entre agentes. Cada agente lee
lo que necesita y devuelve solo las claves que modifica; LangGraph hace el
merge. `audit` es append-only (reducer `operator.add`) para conservar la
trazabilidad completa de la decision.
"""

from __future__ import annotations

import operator
from enum import Enum
from typing import Annotated, Any, TypedDict

# Valor con el que el barrido de vencimientos reanuda un pedido cuyo cliente
# nunca contesto. Es un centinela interno, no un mensaje del cliente.
TIMEOUT_SENTINEL = "__SIN_RESPUESTA__"


class OrderStatus(str, Enum):
    """Estado del pedido tal como se muestra en consola."""

    RECEIVED = "RECIBIDO"
    VALIDATING_DATA = "VALIDANDO_DATOS"
    VERIFYING_ADDRESS = "VERIFICANDO_DIRECCION"
    ADDRESS_VERIFIED = "DIRECCION_VERIFICADA"
    CONTACTING_CUSTOMER = "CONTACTANDO_CLIENTE"
    AWAITING_CUSTOMER = "ESPERANDO_CLIENTE"
    CUSTOMER_CONFIRMED = "CLIENTE_CONFIRMO"
    PUSHING_TO_DROPI = "ENVIANDO_A_DROPI"
    SENT_TO_DROPI = "ENVIADO_A_DROPI"
    NEEDS_HUMAN = "REQUIERE_HUMANO"
    HALTED = "DETENIDO"


class HaltReason(str, Enum):
    """Motivo por el cual un pedido NO llega a Dropi."""

    INCOMPLETE_ORDER_DATA = "DATOS_INCOMPLETOS"
    ADDRESS_NOT_FOUND = "DIRECCION_INEXISTENTE"
    ADDRESS_IMPRECISE = "DIRECCION_IMPRECISA"
    ADDRESS_PARTIAL_MATCH = "DIRECCION_COINCIDENCIA_PARCIAL"
    ADDRESS_COUNTRY_NOT_ALLOWED = "PAIS_NO_HABILITADO"
    ADDRESS_CITY_MISMATCH = "CIUDAD_NO_COINCIDE"
    CUSTOMER_DECLINED = "CLIENTE_RECHAZO"
    CUSTOMER_NO_RESPONSE = "CLIENTE_NO_RESPONDIO"
    CUSTOMER_AMBIGUOUS = "RESPUESTA_AMBIGUA"
    DROPI_REJECTED = "DROPI_RECHAZO"
    HUMAN_ABORTED = "DETENIDO_POR_HUMANO"


class HumanRequestKind(str, Enum):
    """Tipo de escalamiento al humano (Human-in-the-Loop)."""

    MISSING_FIELD = "DATO_FALTANTE"
    API_FAILURE = "FALLA_DE_API"
    LOGIC_EXCEPTION = "EXCEPCION_LOGICA"


class ApproveAction(str, Enum):
    """Que compuerta abre un "aprobar" en un escalamiento concreto.

    Va dentro de la peticion al humano. Sin esto el Gerente tendria que
    adivinar, y aprobar una direccion dudosa podria acabar dando por
    confirmado al cliente, que es justo lo que no puede pasar.
    """

    ACCEPT_ADDRESS = "ACEPTAR_DIRECCION"
    CONFIRM_CUSTOMER = "CONFIRMAR_CLIENTE"


class WaitKind(str, Enum):
    """Pausas que NO resuelve una persona sino un evento externo."""

    CUSTOMER_REPLY = "ESPERANDO_RESPUESTA_CLIENTE"


#: Pausas que si resuelve una persona del equipo.
HUMAN_KINDS = frozenset(k.value for k in HumanRequestKind)


class OrderState(TypedDict, total=False):
    """Estado que fluye por el grafo."""

    # Entrada cruda tal como llega del webhook de Shopify.
    raw_order: dict[str, Any]
    # Pedido normalizado por el Gerente.
    order: dict[str, Any]

    status: str

    # Salidas de cada agente especializado.
    geo: dict[str, Any]          # Agente de Verificacion
    contact: dict[str, Any]      # Agente Concierge
    dropi: dict[str, Any]        # Agente Logistico

    # Compuertas duras.
    address_verified: bool
    customer_confirmed: bool

    # Conversacion de WhatsApp. Sobrevive a los reinicios del proceso porque
    # viaja en el estado, no en variables locales del agente.
    confirm_attempt: int         # mensajes enviados hasta ahora
    silent_replies: int          # cuantas veces vencio la espera
    retry_contact: bool          # hay que reenviar y volver a esperar
    # Por que se vuelve a escribir: "silencio" o "ambiguo". Decide QUE mensaje
    # sale. Sin esto, al que no contesto le llegaba "no entendimos tu
    # respuesta", que es una disculpa por algo que el cliente nunca hizo.
    reask_reason: str

    # Terminacion.
    halted: bool
    halt_reason: str
    halt_detail: str

    # Human-in-the-Loop.
    human_request: dict[str, Any] | None
    resume_to: str | None

    # Bitacora append-only.
    audit: Annotated[list[dict[str, Any]], operator.add]
