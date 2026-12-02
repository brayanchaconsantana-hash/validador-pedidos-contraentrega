"""Junta las tres piezas y produce el veredicto de cada conjunto de anuncios.

    gasto de Meta  +  ventas que pasaron las compuertas  ->  que se apaga

DE DONDE SALEN LOS DATOS DE META
--------------------------------
`analizar` recibe las filas ya leidas, no va a buscarlas. Es a proposito:

  - Hoy no hay token de la API de Meta en esta maquina, asi que las trae
    alguien de fuera. La logica no tiene por que enterarse.
  - Los tests pueden probar el comportamiento con cifras exactas sin red.
  - El dia que haya token, se enchufa un lector y nada de esto cambia.

Es la misma costura que separa a los agentes de pedidos de Google o de Dropi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .reglas import Decision, Rendimiento, Umbrales, Veredicto, brecha_de_confirmacion, evaluar
from .union import SIN_ATRIBUIR


@dataclass
class Analisis:
    """Un conjunto de anuncios, con lo que se sabe y lo que se decidio."""

    rendimiento: Rendimiento
    decision: Decision

    @property
    def tasa_de_confirmacion(self) -> float | None:
        return brecha_de_confirmacion(self.rendimiento)


@dataclass
class Informe:
    """El resultado completo, listo para mostrar o para aplicar."""

    analisis: list[Analisis] = field(default_factory=list)
    # Ventas confirmadas que ningun anuncio reclamo. No son un error: pueden
    # venir de busquedas, del voz a voz o de una URL sin UTM. Se muestran
    # aparte para que nadie se las adjudique.
    ventas_sin_atribuir: int = 0
    umbrales: Umbrales | None = None

    @property
    def gasto_total(self) -> float:
        return sum(a.rendimiento.gasto for a in self.analisis)

    @property
    def ventas_confirmadas(self) -> int:
        return sum(a.rendimiento.ventas_confirmadas for a in self.analisis)

    @property
    def ventas_segun_meta(self) -> int:
        return sum(a.rendimiento.ventas_meta for a in self.analisis)

    @property
    def costo_real_por_venta(self) -> float | None:
        """Lo que de verdad cuesta cada venta entregable, en toda la cuenta."""
        if self.ventas_confirmadas <= 0:
            return None
        return self.gasto_total / self.ventas_confirmadas

    @property
    def costo_aparente_por_venta(self) -> float | None:
        """Lo que Meta te haria creer que cuesta.

        Se calcula solo para poder ensenar la diferencia con el real. Nunca
        se decide con este numero.
        """
        if self.ventas_segun_meta <= 0:
            return None
        return self.gasto_total / self.ventas_segun_meta

    def por_veredicto(self, veredicto: Veredicto) -> list[Analisis]:
        return [a for a in self.analisis if a.decision.veredicto is veredicto]

    @property
    def para_apagar(self) -> list[Analisis]:
        return self.por_veredicto(Veredicto.MATAR)

    @property
    def para_revisar(self) -> list[Analisis]:
        return self.por_veredicto(Veredicto.REVISAR)

    @property
    def gasto_que_se_detiene(self) -> float:
        """Cuanto gasto diario deja de correr si se aplica lo que dice apagar."""
        return sum(a.rendimiento.gasto for a in self.para_apagar)


def analizar(
    filas_de_meta: list[dict[str, Any]],
    confirmadas_por_conjunto: dict[str, int],
    umbrales: Umbrales,
) -> Informe:
    """Cruza y decide.

    `filas_de_meta` son conjuntos de anuncios con su gasto y sus compras.
    `confirmadas_por_conjunto` sale de `union.confirmadas_por_conjunto`.

    Un conjunto del que Meta informa pero que no aparece en las confirmadas
    cuenta como CERO ventas, no como "sin datos": gasto y no trajo nada
    entregable, que es exactamente lo que hay que ver.
    """
    informe = Informe(umbrales=umbrales)

    for fila in filas_de_meta:
        conjunto_id = str(fila.get("id") or "")
        rendimiento = Rendimiento(
            id=conjunto_id,
            nombre=str(fila.get("nombre") or conjunto_id),
            gasto=float(fila.get("gasto") or 0),
            ventas_meta=int(fila.get("ventas_meta") or 0),
            ventas_confirmadas=int(confirmadas_por_conjunto.get(conjunto_id, 0)),
            dias_activo=int(fila.get("dias_activo") or 0),
            activo=bool(fila.get("activo", True)),
        )
        informe.analisis.append(Analisis(rendimiento, evaluar(rendimiento, umbrales)))

    informe.ventas_sin_atribuir = int(confirmadas_por_conjunto.get(SIN_ATRIBUIR, 0))
    return informe
