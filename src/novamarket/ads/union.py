"""Cruza el gasto de Meta con las ventas que los agentes verificaron.

Es la pieza que hace distinto a este sistema. Meta sabe cuanto se gasto y
cuanta gente hizo clic en comprar. Solo los agentes de pedidos saben cuales
de esas compras tenian direccion real y cliente que confirmo.

Cruzarlas da el unico numero que importa para decidir: **cuanto cuesta una
venta que de verdad se va a entregar**.

Una venta cuenta como confirmada cuando llego a Dropi, porque para llegar
tuvo que pasar las dos compuertas. No se cuenta por "el cliente dijo que si"
ni por "la direccion existe": las dos, que es justo lo que la compuerta ya
garantiza.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import atribucion as atrib

# Clave para agrupar lo que llego de Meta pero sin decir de que anuncio, y lo
# que no vino de Meta. Se cuentan aparte a proposito: mezclarlas con un
# conjunto concreto le adjudicaria ventas que quiza no trajo.
SIN_ATRIBUIR = "(sin atribuir)"
NO_ES_DE_META = "(no es de Meta)"


@dataclass
class Recuento:
    """Lo que trajo un conjunto de anuncios, segun los agentes."""

    conjunto_id: str
    confirmadas: int = 0
    detenidas: int = 0
    en_curso: int = 0
    pedidos: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.confirmadas + self.detenidas + self.en_curso

    @property
    def tasa_de_confirmacion(self) -> float | None:
        """De lo que ya se resolvio, que fraccion acabo en venta real.

        Lo que sigue en curso no cuenta: todavia puede acabar de las dos
        maneras, y meterlo abajo haria ver peor a un anuncio nuevo.
        """
        resueltas = self.confirmadas + self.detenidas
        if resueltas == 0:
            return None
        return self.confirmadas / resueltas


def _momento(valor: Any) -> datetime | None:
    if not valor:
        return None
    try:
        return datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None


def _dentro(cuando: Any, desde: datetime | None, hasta: datetime | None) -> bool:
    momento = _momento(cuando)
    if momento is None:
        # Sin fecha legible no se puede ubicar en la ventana. Se deja fuera:
        # contarlo seria atribuirle a un anuncio una venta de otro dia.
        return desde is None and hasta is None
    if desde is not None and momento < desde:
        return False
    if hasta is not None and momento > hasta:
        return False
    return True


def contar(orchestrator: Any, desde: datetime | None = None, hasta: datetime | None = None) -> dict[str, Recuento]:
    """Agrupa los pedidos por conjunto de anuncios.

    `orchestrator` es el de los pedidos: de ahi salen tanto la atribucion
    (que viaja en el pedido crudo de Shopify) como el resultado de las
    compuertas.
    """
    recuentos: dict[str, Recuento] = {}

    for fila in orchestrator.tracked():
        if not _dentro(fila.created_at, desde, hasta):
            continue

        estado = orchestrator.snapshot(fila.thread_id).state
        crudo = estado.get("raw_order") or {}

        atribucion = atrib.de_pedido(crudo)
        if atribucion is None:
            clave = SIN_ATRIBUIR
        elif not atribucion.es_de_meta:
            clave = NO_ES_DE_META
        elif atribucion.identifica_el_anuncio:
            clave = atribucion.conjunto_id
        else:
            clave = SIN_ATRIBUIR

        recuento = recuentos.setdefault(clave, Recuento(conjunto_id=clave))
        recuento.pedidos.append(fila.order_id)

        if (estado.get("dropi") or {}).get("dropi_order_id"):
            recuento.confirmadas += 1
        elif estado.get("halted"):
            recuento.detenidas += 1
        else:
            recuento.en_curso += 1

    return recuentos


def confirmadas_por_conjunto(
    orchestrator: Any, desde: datetime | None = None, hasta: datetime | None = None
) -> dict[str, int]:
    """Solo el numero que necesita el Guardian, por conjunto de anuncios."""
    return {
        clave: recuento.confirmadas
        for clave, recuento in contar(orchestrator, desde, hasta).items()
    }
