"""El Guardian: que anuncio se mata, cual sigue y cual hay que mirar.

REGLA DE ESTE MODULO: aqui no decide un modelo de lenguaje. Un umbral que
apaga o deja correr el dinero de alguien tiene que ser leible, discutible y
reproducible. Es la misma razon por la que las compuertas de los pedidos son
codigo y no una opinion.

LA ASIMETRIA QUE LO HACE SEGURO
-------------------------------
Pausar solo puede AHORRAR plata: si el Guardian se equivoca apagando, se
pierde una oportunidad. Subir un presupuesto o lanzar una campana GASTA. Por
eso aqui solo se decide apagar o dejar quieto; nada de lo que sale de este
modulo puede aumentar el gasto por su cuenta.

POR QUE "VENTAS CONFIRMADAS" Y NO "COMPRAS"
-------------------------------------------
En contra entrega, buena parte de las compras nunca se entregan: el cliente
no contesta, o la direccion no existe. Meta no distingue —para el todos son
compradores— y termina buscando mas gente igual.

Los agentes de pedidos SI distinguen. Este modulo juzga contra las ventas que
pasaron las dos compuertas: direccion verificada y cliente que dijo que si.
Un anuncio que trae muchas compras y pocas confirmadas esta trayendo gente
que no paga, y aqui se ve.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Veredicto(str, Enum):
    DEJAR = "DEJAR"        # va bien, no se toca
    MATAR = "MATAR"        # apagar: esta perdiendo plata
    REVISAR = "REVISAR"    # limite: que lo mire una persona
    ESPERAR = "ESPERAR"    # todavia no hay con que juzgar


@dataclass(frozen=True)
class Rendimiento:
    """Lo que se sabe de un conjunto de anuncios en una ventana de tiempo."""

    id: str
    nombre: str
    gasto: float               # lo gastado en la ventana, en la moneda de la cuenta
    ventas_meta: int           # lo que Meta cuenta como compras
    ventas_confirmadas: int    # las que pasaron las dos compuertas
    dias_activo: int
    activo: bool = True


@dataclass(frozen=True)
class Decision:
    veredicto: Veredicto
    motivo: str
    detalle: str
    # Cuanto cuesta cada venta que de verdad se va a entregar. `None` cuando
    # no hay ninguna: dividir por cero no es "infinito", es "no se sabe".
    costo_por_venta: float | None = None

    @property
    def apaga(self) -> bool:
        return self.veredicto is Veredicto.MATAR


@dataclass(frozen=True)
class Umbrales:
    """Los numeros que deciden. Todos discutibles, ninguno escondido.

    `margen_por_venta` es lo que te queda de una venta entregada: precio menos
    costo del producto menos flete. Es el techo de lo que puede costar
    conseguirla; por encima de eso cada venta te empobrece.
    """

    margen_por_venta: float
    # Cuanto puede gastar sin UNA sola venta confirmada antes de apagarse.
    tope_sin_venta: float
    # No se juzga antes de esto: los primeros dias de una campana son ruido,
    # y matarla ahi es tirar la plata del aprendizaje sin quedarse con lo
    # aprendido.
    dias_minimos: int = 2
    gasto_minimo: float = 0.0
    # Fraccion del margen a partir de la cual se pide una mirada humana.
    # 0.7 = cuando cada venta ya se come el 70% de lo que deja.
    umbral_revisar: float = 0.7

    def __post_init__(self) -> None:
        if self.margen_por_venta <= 0:
            raise ValueError("el margen por venta tiene que ser positivo")
        if self.tope_sin_venta <= 0:
            raise ValueError("el tope sin venta tiene que ser positivo")
        if not 0 < self.umbral_revisar <= 1:
            raise ValueError("umbral_revisar va entre 0 y 1")


def umbrales_actuales() -> Umbrales:
    """Los umbrales configurados. Se leen en cada llamada, no al importar.

    Asi cambiar un numero en el `.env` y reiniciar basta para que el Guardian
    decida distinto, sin tocar codigo. Y los tests pueden sustituir
    `settings` sin pelearse con un valor congelado al importar el modulo.
    """
    from ..config import settings

    return Umbrales(
        margen_por_venta=settings.ads_margen_por_venta,
        tope_sin_venta=settings.ads_tope_sin_venta,
        dias_minimos=settings.ads_dias_minimos,
        gasto_minimo=settings.ads_gasto_minimo,
        umbral_revisar=settings.ads_umbral_revisar,
    )


def costo_por_venta(gasto: float, ventas: int) -> float | None:
    """Cuanto costo cada venta confirmada. `None` si no hubo ninguna."""
    if ventas <= 0:
        return None
    return gasto / ventas


def brecha_de_confirmacion(r: Rendimiento) -> float | None:
    """Que fraccion de las compras de Meta acabaron siendo ventas reales.

    1.0 = todas se confirmaron. 0.2 = de cada cinco compras, una sirve.
    `None` si Meta no reporto ninguna compra todavia.

    Este numero es el que nadie mas puede calcular sin los agentes, y es el
    que explica por que una campana "rentable" segun Meta puede estar
    perdiendo plata.
    """
    if r.ventas_meta <= 0:
        return None
    return r.ventas_confirmadas / r.ventas_meta


def evaluar(r: Rendimiento, u: Umbrales) -> Decision:
    """Que hacer con este conjunto de anuncios.

    EL ORDEN DE LAS COMPROBACIONES IMPORTA, y esta elegido a proposito:

    1. Lo que ya esta apagado no se vuelve a juzgar.
    2. Lo que todavia no tiene datos se deja crecer. Juzgar antes de tiempo
       apaga campanas que apenas estaban arrancando.
    3. Gastar sin NINGUNA venta confirmada se corta primero, porque ahi no
       hay costo por venta que calcular: no hay ventas.
    4. Solo entonces se compara el costo contra el margen.
    """
    if not r.activo:
        return Decision(Veredicto.DEJAR, "YA_APAGADO", "No esta corriendo.")

    if r.dias_activo < u.dias_minimos or r.gasto < u.gasto_minimo:
        return Decision(
            Veredicto.ESPERAR,
            "SIN_DATOS_SUFICIENTES",
            "Lleva {0} dia(s) y {1:,.0f} gastados. Se juzga desde {2} dia(s) "
            "y {3:,.0f}.".format(r.dias_activo, r.gasto, u.dias_minimos, u.gasto_minimo),
        )

    cpv = costo_por_venta(r.gasto, r.ventas_confirmadas)

    if cpv is None:
        if r.gasto >= u.tope_sin_venta:
            return Decision(
                Veredicto.MATAR,
                "SIN_VENTAS_CONFIRMADAS",
                "Gasto {0:,.0f} sin una sola venta confirmada (Meta reporta "
                "{1}). El tope era {2:,.0f}.".format(
                    r.gasto, r.ventas_meta, u.tope_sin_venta
                ),
            )
        return Decision(
            Veredicto.ESPERAR,
            "SIN_VENTAS_TODAVIA",
            "Sin ventas confirmadas, pero solo lleva {0:,.0f} de los {1:,.0f} "
            "que se le dan de margen.".format(r.gasto, u.tope_sin_venta),
        )

    if cpv > u.margen_por_venta:
        return Decision(
            Veredicto.MATAR,
            "CUESTA_MAS_DE_LO_QUE_DEJA",
            "Cada venta confirmada cuesta {0:,.0f} y deja {1:,.0f}. "
            "Pierdes {2:,.0f} por venta.".format(
                cpv, u.margen_por_venta, cpv - u.margen_por_venta
            ),
            cpv,
        )

    if cpv > u.margen_por_venta * u.umbral_revisar:
        return Decision(
            Veredicto.REVISAR,
            "MARGEN_JUSTO",
            "Cada venta cuesta {0:,.0f} de los {1:,.0f} que deja. Queda poco "
            "colchon: cualquier devolucion lo vuelve perdida.".format(
                cpv, u.margen_por_venta
            ),
            cpv,
        )

    return Decision(
        Veredicto.DEJAR,
        "RENTABLE",
        "Cada venta cuesta {0:,.0f} y deja {1:,.0f}. Ganas {2:,.0f} por "
        "venta.".format(cpv, u.margen_por_venta, u.margen_por_venta - cpv),
        cpv,
    )
