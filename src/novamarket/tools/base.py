"""Errores comunes de la capa de herramientas (integraciones externas)."""

from __future__ import annotations

import time
from typing import Any, Callable, TypeVar

T = TypeVar("T")


class ExternalApiError(RuntimeError):
    """Falla de una API externa.

    Cuando un agente la captura NO debe asumir un valor por defecto: debe
    escalar a un humano. Es la regla Human-in-the-Loop del CLAUDE.md.

    `transient` distingue lo que se cura solo de lo que no:

        transient=True   timeout, corte de red, HTTP 5xx, limite de cuota
        transient=False  credencial invalida, HTTP 4xx, peticion mal formada

    Reintentar un 401 solo gasta tiempo: la credencial no va a arreglarse
    sola. Reintentar un timeout evita despertar a alguien de madrugada por
    un parpadeo de red.
    """

    def __init__(self, service: str, detail: str, transient: bool = False) -> None:
        super().__init__("[{0}] {1}".format(service, detail))
        self.service = service
        self.detail = detail
        self.transient = transient
        #: Cuantas veces se intento antes de rendirse. Lo llena `retry_call`.
        self.attempts = 1


def retry_call(
    operacion: Callable[[], T],
    *,
    intentos: int | None = None,
    dormir: Callable[[float], Any] = time.sleep,
) -> T:
    """Ejecuta `operacion` reintentando solo los fallos pasajeros.

    Espera creciente entre intentos (0.5s, 1s, 2s...) para no golpear un
    servicio que ya esta en problemas.

    OJO con el presupuesto de tiempo: Shopify corta el webhook a los 5
    segundos. Con los valores por defecto (3 intentos, base 0.5s) el peor
    caso agrega 1.5s de espera, que cabe. Subir esos numeros puede hacer que
    Shopify de la entrega por fallida y reintente el webhook completo.
    """
    from ..config import settings

    total = intentos if intentos is not None else settings.api_max_attempts
    total = max(1, total)

    for numero in range(1, total + 1):
        try:
            return operacion()
        except ExternalApiError as exc:
            exc.attempts = numero
            if not exc.transient or numero == total:
                raise
            dormir(settings.api_retry_base_seconds * (2 ** (numero - 1)))

    raise AssertionError("inalcanzable")  # pragma: no cover


def refuse_if_live(integration: str, service: str) -> None:
    """Impide fingir que una integracion sin cliente real esta conectada.

    Si alguien pone `whatsapp` en NOVAMARKET_LIVE, tiene que enterarse de que
    todavia no hay cliente real. Seguir usando el mock en silencio seria peor:
    creeria que le esta escribiendo a clientes de verdad.
    """
    from ..config import settings

    if settings.is_live(integration):
        raise ExternalApiError(
            service,
            "'{0}' esta en NOVAMARKET_LIVE pero el cliente real aun no esta "
            "implementado. Quitalo de la lista para seguir con el mock.".format(integration),
        )
