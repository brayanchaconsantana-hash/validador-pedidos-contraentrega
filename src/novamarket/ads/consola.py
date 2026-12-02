"""Como se ve un informe de publicidad en pantalla.

Separado de `analisis.py` a proposito: lo que decide apagar un anuncio no
tiene por que saber de colores ni de tablas. Ademas el panel web va a mostrar
lo mismo sin pasar por aqui.
"""

from __future__ import annotations

from rich.table import Table

from .. import console_ui
from ..console_ui import console
from .analisis import Informe
from .reglas import Veredicto

COLOR = {
    Veredicto.MATAR: "bold red",
    Veredicto.REVISAR: "bold yellow",
    Veredicto.DEJAR: "bold green",
    Veredicto.ESPERAR: "grey70",
}


def _plata(valor: float | None) -> str:
    if valor is None:
        return "-"
    return "${0:,.0f}".format(valor).replace(",", ".")


def mostrar(informe: Informe) -> None:
    console_ui.header(
        "PUBLICIDAD",
        "[grey70]Que anuncio se apaga y cual sigue, medido contra las ventas "
        "que pasaron las compuertas.[/]",
    )

    if not informe.analisis:
        console.print("\n[grey70]No hay conjuntos de anuncios que analizar.[/]\n")
        return

    # El motivo NO va como columna: con siete columnas se parte letra a letra
    # y no se lee. Va debajo, y solo el de los que hay que tocar.
    tabla = Table(header_style="bold blue", expand=False)
    tabla.add_column("Conjunto", overflow="fold", max_width=32)
    tabla.add_column("Gasto", justify="right")
    tabla.add_column("Meta dice", justify="right")
    tabla.add_column("Reales", justify="right")
    tabla.add_column("Costo real", justify="right")
    tabla.add_column("Veredicto")

    for a in informe.analisis:
        r, d = a.rendimiento, a.decision
        tabla.add_row(
            r.nombre,
            _plata(r.gasto),
            str(r.ventas_meta),
            str(r.ventas_confirmadas),
            _plata(d.costo_por_venta),
            "[{0}]{1}[/]".format(COLOR[d.veredicto], d.veredicto.value),
        )

    console.print()
    console.print(tabla)

    for a in informe.analisis:
        if a.decision.veredicto in (Veredicto.MATAR, Veredicto.REVISAR):
            console.print(
                "\n  [{0}]{1}[/]  {2}\n  [grey70]{3}[/]".format(
                    COLOR[a.decision.veredicto],
                    a.decision.veredicto.value,
                    a.rendimiento.nombre,
                    a.decision.detalle,
                )
            )

    # La comparacion que resume el sistema entero.
    aparente = informe.costo_aparente_por_venta
    real = informe.costo_real_por_venta
    console.print()
    console.print("  Gasto total:              {0}".format(_plata(informe.gasto_total)))
    console.print(
        "  Segun Meta te cuesta:     {0} por venta   [grey70]({1} compras)[/]".format(
            _plata(aparente), informe.ventas_segun_meta
        )
    )
    console.print(
        "  De verdad te cuesta:      [bold]{0} por venta[/]   [grey70]({1} entregables)[/]".format(
            _plata(real), informe.ventas_confirmadas
        )
    )
    if informe.umbrales is not None:
        console.print(
            "  Lo maximo que puedes pagar: {0}".format(
                _plata(informe.umbrales.margen_por_venta)
            )
        )

    if informe.ventas_sin_atribuir:
        console.print(
            "\n  [grey70]{0} venta(s) confirmada(s) llegaron sin decir de que anuncio.\n"
            "  No se le suman a ninguno: hacerlo lo haria ver rentable sin serlo.[/]".format(
                informe.ventas_sin_atribuir
            )
        )

    if informe.para_apagar:
        console.print(
            "\n[bold red]  Apagar {0} conjunto(s) deja de gastar {1}.[/]".format(
                len(informe.para_apagar), _plata(informe.gasto_que_se_detiene)
            )
        )
        console.print(
            "  [grey70]Nada se apaga solo: eso lo decides tu.[/]"
        )

    if informe.para_revisar:
        console.print(
            "\n[bold yellow]  {0} conjunto(s) con el margen justo. "
            "Vale la pena mirarlos.[/]".format(len(informe.para_revisar))
        )

    console.print()
