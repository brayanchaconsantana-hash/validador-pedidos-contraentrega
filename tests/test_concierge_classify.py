"""Clasificacion de la respuesta del cliente.

Es el punto mas delicado del sistema: un falso positivo aqui despacha
mercancia contra entrega que nadie pidio.
"""

from __future__ import annotations

import pytest

from novamarket.agents.concierge import AMBIGUOUS, CONFIRMED, DECLINED, classify_reply

CONFIRMACIONES = [
    "Si",
    "si",
    "Sí",
    "SI",
    "Siii, todo correcto, confirmo el pedido",
    "Si, confirmo. Ahi estare pendiente",
    "Confirmado",
    "Confirmo",
    "Dale listo",
    "ok",
    "Okay",
    "De acuerdo",
    "correcto",
    "perfecto",
    "acepto",
    "Claro que si",
    "afirmativo",
    "exacto, esa es mi direccion",
]

RECHAZOS = [
    "No",
    "no",
    "No gracias",
    "No, yo no confirmo nada, jamas pedi eso",
    "yo no pedi eso",
    "cancelar",
    "Cancelen por favor",
    "quiero anular el pedido",
    "nunca hice ese pedido",
    "esto es un fraude",
    "es una estafa",
    "negativo",
    "se equivocaron de numero",
]

AMBIGUAS = [
    "",
    "   ",
    "mmm dejame ver",
    "es que no se, tal vez manana",
    "quizas",
    "no estoy seguro",
    "creo que si pero espera",
    "hola",
    "cuanto cuesta?",
    "lo pienso y te digo despues",
    "mas tarde te confirmo",
]


@pytest.mark.parametrize("reply", CONFIRMACIONES)
def test_confirmaciones_explicitas(reply: str) -> None:
    verdict, _ = classify_reply(reply)
    assert verdict == CONFIRMED, "deberia aprobarse: {0!r}".format(reply)


@pytest.mark.parametrize("reply", RECHAZOS)
def test_rechazos_explicitos(reply: str) -> None:
    verdict, _ = classify_reply(reply)
    assert verdict == DECLINED, "deberia rechazarse: {0!r}".format(reply)


@pytest.mark.parametrize("reply", AMBIGUAS)
def test_respuestas_ambiguas(reply: str) -> None:
    verdict, _ = classify_reply(reply)
    assert verdict == AMBIGUOUS, "deberia quedar ambigua: {0!r}".format(reply)


def test_negacion_gana_sobre_la_palabra_confirmo() -> None:
    """La trampa clasica: la frase de rechazo contiene la palabra 'confirmo'.

    Un matcher por substring aprobaria este pedido.
    """
    reply = "No, yo no confirmo nada, jamas pedi eso"
    assert "confirmo" in reply.lower()
    assert classify_reply(reply)[0] == DECLINED


def test_pedir_cambio_de_direccion_no_es_confirmacion() -> None:
    """Lo que se verifico fue la direccion anterior, no la nueva."""
    for reply in (
        "si pero cambien la direccion",
        "confirmo, pero envienlo a otra direccion",
        "listo, cambien la direccion por favor",
    ):
        assert classify_reply(reply)[0] == AMBIGUOUS, reply


def test_incertidumbre_nunca_es_un_si() -> None:
    """'No se' contiene una negacion, pero es duda, no rechazo."""
    verdict, motive = classify_reply("es que no se, tal vez manana")
    assert verdict == AMBIGUOUS
    assert "duda" in motive


@pytest.mark.parametrize("reply", RECHAZOS + AMBIGUAS)
def test_invariante_nada_dudoso_se_aprueba(reply: str) -> None:
    """Invariante central: solo un si explicito produce CONFIRMADO."""
    assert classify_reply(reply)[0] != CONFIRMED


def test_las_tildes_no_cambian_el_veredicto() -> None:
    assert classify_reply("Sí")[0] == classify_reply("Si")[0] == CONFIRMED
    assert classify_reply("No, jamás pedí eso")[0] == DECLINED


# Frases donde un patron aparece DENTRO de otra palabra. Solo la coincidencia
# por palabra completa las clasifica bien; buscar por substring las invierte.
TRAMPAS_DE_SUBSTRING = [
    ("confirmo, mi nombre es Laura", CONFIRMED, "'nombre' contiene 'no'"),
    ("si, el telefono es correcto", CONFIRMED, "'telefono' contiene 'no'"),
    ("necesito pensarlo", AMBIGUOUS, "'necesito' contiene 'si'"),
    ("asi no era lo que pedi", DECLINED, "'asi' contiene 'si'"),
    ("solo aclaro que no pedi eso", DECLINED, "'aclaro' contiene 'claro'"),
    ("no me sirve, es un abono equivocado", DECLINED, "'abono' contiene 'no'"),
]


@pytest.mark.parametrize(("reply", "expected", "por_que"), TRAMPAS_DE_SUBSTRING)
def test_se_busca_por_palabra_completa(reply: str, expected: str, por_que: str) -> None:
    assert classify_reply(reply)[0] == expected, "{0!r}: {1}".format(reply, por_que)
