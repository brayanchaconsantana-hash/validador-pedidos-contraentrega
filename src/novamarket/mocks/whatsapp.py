"""Conversaciones simuladas de WhatsApp, indexadas por telefono.

Cada valor es la lista de respuestas del cliente en orden: la primera al
mensaje de confirmacion, la segunda a la repregunta por ambiguedad, etc.
`None` representa "el cliente no contesto dentro de la ventana de espera".
"""

from __future__ import annotations

MOCK_REPLIES: dict[str, list[str | None]] = {
    # NM-1001 - confirmacion limpia.
    "+573114567890": ["Si, confirmo. Ahi estare pendiente"],
    # NM-1002 / NM-1003 - nunca llegan aqui: se cortan en geocoding.
    "+573001112233": ["Si"],
    "+573125558899": ["Si claro"],
    # NM-1004 - rechazo explicito. Ojo: la frase contiene "confirmo".
    # Es la trampa que revienta cualquier matcher por substring.
    "+573159990001": ["No, yo no confirmo nada, jamas pedi eso"],
    # NM-1005 - silencio total en los dos intentos.
    "+573007774455": [None, None],
    # NM-1006 - telefono aportado por el humano durante el HITL.
    "+573998887766": ["Siii, todo correcto, confirmo el pedido"],
    # NM-1007 - responderia bien, pero el corte ocurre antes por la falla de API.
    "+573102223344": ["Confirmado"],
    # NM-1008 - ambiguo dos veces: jamas debe interpretarse como un "Si".
    "+573014448899": ["mmm dejame ver", "es que no se, tal vez manana"],
    # NM-1009 - confirma, pero solo llega a preguntarsele si un humano
    # aprobo antes la direccion marcada con partial_match.
    "+573151112233": ["Si, confirmo"],
}

# Numeros cuyo envio falla: fuerzan Human-in-the-Loop.
MOCK_SEND_FAILURE: dict[str, str] = {}
