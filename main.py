#!/usr/bin/env python
"""Punto de entrada de Novamarket AI Agents.

DEMO (base de datos aparte, simula al cliente y el paso del tiempo):

  python main.py                      corre los 8 escenarios y resume
  python main.py --list               lista los escenarios disponibles

USO REAL (base de datos persistente, cada comando es un proceso distinto):

  python main.py --order NM-1001              arranca el pedido y sale
  python main.py --pending                    que hay esperando y por que
  python main.py --reply +573114567890 "Si"   entra un WhatsApp -> reanuda
  python main.py --human <thread_id> "detener"  responde un escalamiento
  python main.py --sweep                      vence las esperas cumplidas
  python main.py --reset                      borra la base de datos

Los comandos de uso real son procesos independientes: entre uno y otro no
queda nada en memoria. Que el pedido siga vivo lo garantiza el checkpointer.
"""

from __future__ import annotations

import argparse
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from rich.panel import Panel  # noqa: E402
from rich.table import Table  # noqa: E402

from novamarket import console_ui, simulator  # noqa: E402
from novamarket.config import INTEGRATIONS, PROJECT_ROOT, settings  # noqa: E402
from novamarket.mocks import shopify_admin  # noqa: E402
from novamarket.runtime import (  # noqa: E402
    WAITING_CUSTOMER,
    Clock,
    Orchestrator,
    Outcome,
    parse_iso,
)
from novamarket.tools import shopify  # noqa: E402
from novamarket.tools.base import ExternalApiError  # noqa: E402
from novamarket.utils import to_local  # noqa: E402

console = console_ui.console

DEMO_DB = PROJECT_ROOT / "demo.sqlite"

# NM-1006 escala por telefono faltante: el "humano" aporta este numero.
DEMO_HUMAN_ANSWERS = {
    "NM-1006": ["+573998887766"],   # falta el telefono: el humano lo aporta
    "NM-1009": ["aprobar"],         # partial_match: el humano aprueba la direccion
}


# ---------------------------------------------------------------------------
# Presentacion
# ---------------------------------------------------------------------------
def describe(outcome: Outcome) -> tuple[str, str, str]:
    """Reduce un `Outcome` a (resultado, detalle, estilo)."""
    if outcome.reached_dropi:
        return "ENVIADO A DROPI", outcome.dropi_order_id or "", "bold green"
    if outcome.waiting_for == WAITING_CUSTOMER:
        request = outcome.request or {}
        return (
            "ESPERANDO CLIENTE",
            "intento {0}, vence en {1}h".format(
                request.get("attempt", "?"), request.get("timeout_hours", "?")
            ),
            "bold cyan",
        )
    if outcome.is_pending:
        return "ESPERANDO HUMANO", (outcome.request or {}).get("kind", ""), "bold yellow"
    return "DETENIDO", outcome.halt_reason or "", "bold red"


def show_pause(outcome: Outcome) -> None:
    """Explica en consola donde quedo el pedido y como se reanuda."""
    result, detail, style = describe(outcome)
    console.print()
    if outcome.waiting_for == WAITING_CUSTOMER:
        request = outcome.request or {}
        console_ui.payload("PAUSADO - esperando al cliente", request)
        console.print(
            "  [grey70]El proceso puede terminar. Para despertarlo:[/]\n"
            '  [bold]python main.py --reply {0} "Si, confirmo"[/]'.format(request.get("phone", ""))
        )
    elif outcome.is_pending:
        console_ui.payload("PAUSADO - esperando a una persona", outcome.request or {})
        console.print(
            "  [grey70]Para responder:[/]\n"
            '  [bold]python main.py --human {0} "<respuesta>"[/]'.format(outcome.thread_id)
        )
    if outcome.shopify_sync is not None:
        sync = outcome.shopify_sync
        if sync.get("ok"):
            console_ui.step(
                "GERENTE",
                "Shopify actualizado: {0}{1}".format(
                    ", ".join(sync.get("tags", [])),
                    " + CANCELADO" if sync.get("cancelled") else "",
                ),
                "ok",
            )
        else:
            console_ui.step(
                "GERENTE",
                "No se pudo escribir en Shopify ({0}). Queda pendiente de reintento.".format(
                    sync.get("error", "?")
                ),
                "warn",
            )
    console.print("\n  [bold]{0}[/] [{1}]{2}[/] {3}\n".format(outcome.order_id, style, result, detail))


def summary_table(outcomes: list[Outcome], scenarios: dict[str, str]) -> None:
    table = Table(title="RESUMEN DE LA CORRIDA", header_style="bold blue")
    table.add_column("Pedido")
    table.add_column("Resultado")
    table.add_column("Motivo / Orden Dropi", overflow="fold")
    table.add_column("Escenario", overflow="fold", style="grey62")
    for outcome in outcomes:
        result, detail, style = describe(outcome)
        table.add_row(
            outcome.order_id,
            "[{0}]{1}[/]".format(style, result),
            detail,
            scenarios.get(outcome.order_id, ""),
        )
    console.print()
    console.print(table)


def writeback_table() -> None:
    """Lo que quedo escrito en la tienda de Shopify."""
    if not shopify_admin.WRITEBACK_LOG:
        return
    table = Table(title="RASTRO DEJADO EN SHOPIFY", header_style="bold blue")
    table.add_column("Pedido")
    table.add_column("Etiquetas", overflow="fold")
    table.add_column("Cancelado")
    table.add_column("Nota", overflow="fold", style="grey62")
    for order_id, record in shopify_admin.WRITEBACK_LOG.items():
        table.add_row(
            order_id,
            ", ".join(record["tags"]),
            "sí" if record["cancelled"] else "no",
            record["notes"][-1] if record["notes"] else "",
        )
    console.print()
    console.print(table)


def pending_table(orchestrator: Orchestrator) -> None:
    rows = orchestrator.pending()
    if not rows:
        console.print("\n[grey70]No hay pedidos pendientes.[/]\n")
        return
    table = Table(title="PEDIDOS PENDIENTES", header_style="bold blue")
    table.add_column("Pedido")
    table.add_column("Esperando")
    table.add_column("Vence")
    table.add_column("Detalle", overflow="fold")
    table.add_column("thread_id", style="grey62")
    for row in rows:
        table.add_row(
            row.order_id,
            row.tracking,
            to_local(row.deadline, settings.timezone_name) or "-",
            row.detail,
            row.thread_id,
        )
    console.print()
    console.print(table)


# ---------------------------------------------------------------------------
# Comandos
# ---------------------------------------------------------------------------
@contextmanager
def all_mocked():
    """Fuerza el modo simulado mientras dure el bloque.

    El demo son escenarios guionados: la caida de Google en NM-1007, el
    ZERO_RESULTS de NM-1002 o el partial_match de NM-1009 solo existen en los
    mocks. Con `maps` en vivo, el demo gasta llamadas reales y comprueba algo
    distinto de lo que dice la etiqueta de cada escenario.
    """
    from dataclasses import replace

    from novamarket import config as config_mod
    from novamarket.tools import google_maps as maps_tool

    originales = {config_mod: config_mod.settings, maps_tool: maps_tool.settings}
    simulado = replace(config_mod.settings, live_integrations=frozenset())
    try:
        for modulo in originales:
            modulo.settings = simulado
        yield simulado
    finally:
        for modulo, valor in originales.items():
            modulo.settings = valor


def cmd_demo() -> None:
    if settings.live_integrations:
        console.print(
            "\n[grey70]Nota: {0} esta en modo real, pero el demo lo simula igualmente.\n"
            "Son escenarios guionados; en vivo no probarian lo que dicen probar.[/]".format(
                ", ".join(sorted(settings.live_integrations))
            )
        )
    console_ui.header(
        "NOVAMARKET AI AGENTS",
        "[grey70]Equipo: Gerente · Verificacion · Concierge · Logistica\n"
        "Politica: Cero Ventas Ficticias — mocks, orquestacion determinista,\n"
        "estado persistente y espera asincrona del cliente[/]",
    )
    DEMO_DB.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        DEMO_DB.with_name(DEMO_DB.name + suffix).unlink(missing_ok=True)

    scenarios = {raw["id"]: raw.get("_scenario", "") for raw in shopify.list_orders()}
    outcomes: list[Outcome] = []

    with all_mocked(), Orchestrator(DEMO_DB, clock=Clock()) as orchestrator:
        for raw in shopify.list_orders():
            console_ui.header(
                "PEDIDO {0}".format(raw["id"]),
                "[grey70]Escenario: {0}[/]".format(raw.get("_scenario", "-")),
            )
            outcome = simulator.process(orchestrator, raw, DEMO_HUMAN_ANSWERS.get(raw["id"]))
            outcomes.append(outcome)
            if outcome.state.get("audit"):
                console_ui.audit_table(outcome.state["audit"])
            if outcome.is_pending:
                show_pause(outcome)

        summary_table(outcomes, scenarios)
        writeback_table()
        despachados = sum(1 for o in outcomes if o.reached_dropi)
        console.print(
            "\n[bold]{0} de {1} pedidos llegaron a Dropi.[/] "
            "[grey70]Los demas se detuvieron o esperan decision humana.[/]\n".format(
                despachados, len(outcomes)
            )
        )


def cmd_list() -> None:
    table = Table(title="Escenarios simulados de Shopify", header_style="bold blue")
    table.add_column("Pedido")
    table.add_column("Cliente")
    table.add_column("Ciudad")
    table.add_column("Escenario", overflow="fold")
    for raw in shopify.list_orders():
        customer = raw.get("customer") or {}
        ship = raw.get("shipping_address") or {}
        table.add_row(
            raw["id"],
            "{0} {1}".format(customer.get("first_name", ""), customer.get("last_name", "")).strip(),
            ship.get("city", ""),
            raw.get("_scenario", ""),
        )
    console.print(table)


def cmd_order(order_id: str) -> None:
    with Orchestrator() as orchestrator:
        console_ui.header("PEDIDO {0}".format(order_id), "[grey70]Base de datos persistente[/]")
        outcome = orchestrator.start_order(shopify.fetch_order(order_id))
        if outcome.note:
            console.print("  [yellow]{0}[/]".format(outcome.note))
        if outcome.state.get("audit"):
            console_ui.audit_table(outcome.state["audit"])
        show_pause(outcome)


def cmd_reply(phone: str, text: str) -> None:
    with Orchestrator() as orchestrator:
        console_ui.header("MENSAJE ENTRANTE DE WHATSAPP", "[grey70]{0}: {1}[/]".format(phone, text))
        outcome = orchestrator.deliver_customer_reply(phone, text)
        if outcome is None:
            console.print(
                "\n[bold red]Ningun pedido esta esperando respuesta de {0}.[/]"
                "\n[grey70]El mensaje se ignora: no despierta nada.[/]\n".format(phone)
            )
            return
        if outcome.state.get("audit"):
            console_ui.audit_table(outcome.state["audit"])
        show_pause(outcome)


def cmd_human(thread_id: str, answer: str) -> None:
    with Orchestrator() as orchestrator:
        console_ui.header("RESPUESTA HUMANA", "[grey70]{0}: {1}[/]".format(thread_id, answer))
        outcome = orchestrator.resolve_human(thread_id, answer)
        if outcome.state.get("audit"):
            console_ui.audit_table(outcome.state["audit"])
        show_pause(outcome)


def cmd_sweep(interval: int = 0) -> None:
    """Una pasada, o un bucle si se pide un intervalo.

    Solo hace falta si el servidor de webhooks NO esta corriendo: cuando lo
    esta, el barrido ya va dentro de el, bajo el mismo candado. Correr los dos
    contra el mismo SQLite es pedir que se pisen.
    """
    import time

    with Orchestrator() as orchestrator:
        console_ui.header(
            "BARRIDO DE VENCIMIENTOS",
            "[grey70]Ventana: {0}h{1}[/]".format(
                settings.customer_reply_timeout_hours,
                " · cada {0}s (Ctrl+C para parar)".format(interval) if interval else "",
            ),
        )
        while True:
            outcomes = orchestrator.sweep_timeouts()
            if outcomes:
                for outcome in outcomes:
                    show_pause(outcome)
            elif not interval:
                console.print("\n[grey70]Ninguna espera ha vencido todavia.[/]\n")
            if not interval:
                return
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                console.print("\n[grey70]Barrido detenido.[/]\n")
                return


def write_clipboard(texto: str) -> bool:
    """Deja un texto en el portapapeles de Windows."""
    import subprocess

    try:
        proceso = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "$input | Set-Clipboard"],
            input=texto,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proceso.returncode == 0


def pending_message(state: dict) -> str:
    """El mensaje de WhatsApp que toca enviarle al cliente ahora mismo.

    Se reconstruye desde el estado en vez de guardarlo: asi la bandeja
    siempre muestra exactamente lo que enviaria el Concierge, sin una copia
    que se pueda desactualizar.
    """
    from novamarket.tools import whatsapp

    return whatsapp.message_for_state(state)


def _buscar_thread(orchestrator: Orchestrator, identificador: str):
    """Acepta el id del pedido o el thread_id."""
    fila = orchestrator.registry.get_by_order(identificador)
    if fila is None:
        fila = orchestrator.registry.get_by_thread(identificador)
    return fila


def cmd_copiar(identificador: str) -> None:
    """Deja en el portapapeles el mensaje que hay que enviarle a ese cliente."""
    with Orchestrator() as orchestrator:
        fila = _buscar_thread(orchestrator, identificador)
        if fila is None:
            console.print("\n[bold red]No encuentro el pedido {0}.[/]\n".format(identificador))
            return

        outcome = orchestrator.snapshot(fila.thread_id)
        if outcome.waiting_for != WAITING_CUSTOMER:
            console.print(
                "\n[bold yellow]Ese pedido no esta esperando al cliente.[/]\n"
                "[grey70]Estado: {0}[/]\n".format(outcome.status)
            )
            return

        texto = pending_message(outcome.state)
        telefono = (outcome.request or {}).get("phone", "")
        if write_clipboard(texto):
            console.print(
                "\n[bold green]Mensaje copiado.[/] Pegalo en WhatsApp a [bold]{0}[/].\n".format(
                    telefono
                )
            )
        else:
            console.print("\n[grey70]No pude usar el portapapeles. Copialo a mano:[/]\n")
            console.print(Panel(texto, border_style="grey42", expand=False))


#: Los datos que hacen falta, en el orden en que conviene conseguirlos.
#: (secreto, para que sirve, donde se saca)
PASOS = [
    (
        "whatsapp-token",
        "Token de acceso de Meta",
        "developers.facebook.com > tu app > WhatsApp > Configuracion de la API.\n"
        "  Boton 'Generar token'. Es largo (200+ caracteres) y dura 24h.",
    ),
    (
        "whatsapp-numero",
        "Identificador del numero de telefono",
        "En esa MISMA pantalla, debajo del token: 'Identificador del numero\n"
        "  de telefono'. Son puros digitos.",
    ),
    (
        "whatsapp-plantilla",
        "Plantilla de WhatsApp",
        "Para la primera prueba escribe: hello_world\n"
        "  Viene aprobada de fabrica y sirve para comprobar la conexion.",
    ),
    (
        "tienda",
        "Dominio de tu tienda Shopify",
        "Es: tu-tienda.myshopify.com",
    ),
    (
        "shopify-token",
        "Token de lectura de Shopify",
        "admin.shopify.com > Configuracion > Apps > Desarrollar apps >\n"
        "  crear app con permiso read_orders > Instalar. Empieza por shpat_.",
    ),
]


def _estado_integraciones() -> list[tuple[str, bool, list[str]]]:
    """Para cada integracion: si esta lista y que variables le faltan."""
    filas = []
    for integracion, requeridas in ACTIVACIONES.items():
        ausentes = [var for var in requeridas if not _leer_env(var)]
        filas.append((integracion, not ausentes, ausentes))
    maps_ok = bool(_leer_env("GOOGLE_MAPS_API_KEY"))
    filas.insert(0, ("maps", maps_ok, [] if maps_ok else ["GOOGLE_MAPS_API_KEY"]))
    return filas


def cmd_estado() -> None:
    """Que esta configurado y que falta."""
    console_ui.header("ESTADO DE LA CONFIGURACION", "")
    tabla = Table(header_style="bold blue")
    tabla.add_column("Integracion")
    tabla.add_column("Configurada")
    tabla.add_column("En vivo")
    tabla.add_column("Que falta", overflow="fold")

    for integracion, lista, faltan in _estado_integraciones():
        tabla.add_row(
            integracion,
            "[bold green]si[/]" if lista else "[bold red]no[/]",
            "[bold green]si[/]" if settings.is_live(integracion) else "[grey70]mock[/]",
            ", ".join(faltan),
        )
    console.print(tabla)
    console.print(
        "\n[grey70]Para completar lo que falte:[/] [bold]python main.py --configurar[/]\n"
    )


def cmd_configurar() -> None:
    """Asistente: pide cada dato, lo valida y activa lo que corresponda.

    Existe para no tener que recordar cinco nombres de `--set-secret` ni en
    que pantalla se saca cada cosa. Salta lo que ya esta puesto.
    """
    console_ui.header(
        "ASISTENTE DE CONFIGURACION",
        "[grey70]Te pido los datos uno por uno. Enter en blanco para saltar\n"
        "cualquiera y seguir con el resto. Ctrl+C para salir.[/]",
    )

    for nombre, titulo, donde in PASOS:
        variable = SECRETOS[nombre][0]
        if _leer_env(variable):
            console_ui.step("GERENTE", "{0}: ya esta puesto, lo salto.".format(titulo), "ok")
            continue

        console.print("\n[bold]{0}[/]".format(titulo))
        console.print("[grey70]  Donde: {0}[/]".format(donde))
        try:
            seguir = input("  Lo tienes a mano? (s = si / Enter = saltar): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[grey70]Asistente cancelado.[/]\n")
            return
        if not seguir.startswith("s"):
            console_ui.step("GERENTE", "Saltado. Puedes volver cuando lo tengas.", "warn")
            continue
        cmd_set_secret(nombre)

    console.print()
    cmd_estado()


def cmd_probar_whatsapp(numero: str) -> None:
    """Manda un WhatsApp real y dice exactamente que respondio Meta."""
    from novamarket.tools import whatsapp

    console_ui.header("PRUEBA DE WHATSAPP", "[grey70]Enviando a {0}[/]".format(numero))

    if not settings.is_live("whatsapp"):
        console.print(
            "\n[bold yellow]WhatsApp esta en modo simulado.[/]\n"
            "[grey70]No saldria nada de verdad. Corre primero:\n"
            "  python main.py --configurar[/]\n"
        )
        return

    texto = "Prueba de Novamarket. Si te llego esto, la conexion funciona."
    try:
        respuesta = whatsapp.send_message(numero, texto)
    except ExternalApiError as exc:
        console.print(
            "\n[bold red]Meta rechazo el envio.[/]\n[grey70]{0}[/]\n\n"
            "[grey70]Lo mas comun:\n"
            "  · El token vencio (duran 24h) -> genera otro y vuelve a guardarlo\n"
            "  · El numero destino no esta registrado como destinatario de prueba\n"
            "  · La plantilla no existe en ese idioma -> prueba hello_world[/]\n".format(
                exc.detail
            )
        )
        return

    console.print(
        "\n[bold green]Enviado.[/] [grey70]Meta acepto el mensaje.[/]\n"
        "[grey70]Respuesta: {0}[/]\n\n"
        "Revisa tu celular. Si no llega en un minuto, casi siempre es que ese\n"
        "numero no esta agregado como destinatario de prueba en Meta.\n".format(respuesta)
    )


def _resultado_corto(outcome: Outcome) -> tuple[str, str]:
    """Como resumir en una linea donde quedo un pedido."""
    if outcome.reached_dropi:
        return "[bold green]A DROPI[/]", outcome.dropi_order_id or ""
    if outcome.waiting_for == WAITING_CUSTOMER:
        return "[bold cyan]ESPERA CLIENTE[/]", ""
    if outcome.waiting_for:
        return "[bold yellow]ESPERA HUMANO[/]", ""
    return "[bold red]DETENIDO[/]", outcome.halt_reason or ""


def cmd_historial(limite: int) -> None:
    """Todos los pedidos que han pasado por el sistema y como terminaron."""
    with Orchestrator() as orchestrator:
        filas = orchestrator.tracked()[-limite:]
        console_ui.header(
            "HISTORIAL DE PEDIDOS",
            "[grey70]{0} pedido(s){1}[/]".format(
                len(filas), " (ultimos {0})".format(limite) if len(filas) == limite else ""
            ),
        )
        if not filas:
            console.print("\n[grey70]Todavia no ha entrado ningun pedido.[/]\n")
            return

        tabla = Table(header_style="bold blue")
        tabla.add_column("Pedido")
        tabla.add_column("Entro")
        tabla.add_column("Resultado")
        tabla.add_column("Detalle", overflow="fold")
        tabla.add_column("Ver el paso a paso", style="grey62", overflow="fold")

        for fila in filas:
            outcome = orchestrator.snapshot(fila.thread_id)
            estado, detalle = _resultado_corto(outcome)
            tabla.add_row(
                fila.order_id,
                to_local(fila.created_at, settings.timezone_name),
                estado,
                detalle or fila.detail,
                "--detalle {0}".format(fila.order_id),
            )
        console.print(tabla)
        console.print(
            "\n[grey70]Para ver que hizo cada agente en un pedido:[/]\n"
            "  [bold]python main.py --detalle <pedido>[/]\n"
        )


def cmd_detalle(identificador: str) -> None:
    """El paso a paso completo de un pedido: que hizo cada agente y por que."""
    with Orchestrator() as orchestrator:
        fila = _buscar_thread(orchestrator, identificador)
        if fila is None:
            console.print("\n[bold red]No encuentro el pedido {0}.[/]\n".format(identificador))
            return

        outcome = orchestrator.snapshot(fila.thread_id)
        orden = outcome.state.get("order") or {}
        estado, detalle = _resultado_corto(outcome)

        console_ui.header(
            "PEDIDO {0}".format(fila.order_id),
            "[grey70]{0} · {1} · ${2}\nEntro el {3}[/]".format(
                orden.get("customer_name") or "(sin nombre)",
                orden.get("city") or "",
                orden.get("total") or "?",
                to_local(fila.created_at, settings.timezone_name),
            ),
        )

        bitacora = outcome.state.get("audit") or []
        if bitacora:
            console_ui.audit_table(bitacora)
        else:
            console.print("[grey70]Sin movimientos registrados.[/]")

        console.print("\n  Resultado: {0}  {1}\n".format(estado, detalle))

        # Lo que se le mando a Dropi, que es la prueba de que se despacho.
        payload = (outcome.state.get("dropi") or {}).get("payload")
        if payload:
            console_ui.payload("Lo que se envio a Dropi", payload)

        if outcome.waiting_for == WAITING_CUSTOMER:
            console.print(
                "[grey70]  Esperando respuesta. Copiar el mensaje:[/] "
                "python main.py --copiar {0}\n".format(fila.order_id)
            )
        elif outcome.waiting_for:
            console.print(
                "[grey70]  Esperando tu decision:[/] "
                'python main.py --human {0} "<respuesta>"\n'.format(fila.thread_id)
            )


def cmd_bandeja() -> None:
    """Lo que espera intervencion humana, con lo necesario para resolverlo."""
    with Orchestrator() as orchestrator:
        pendientes = orchestrator.pending()
        console_ui.header(
            "BANDEJA DEL EQUIPO",
            "[grey70]{0} pedido(s) esperando[/]".format(len(pendientes)),
        )
        if not pendientes:
            console.print("\n[bold green]Nada pendiente.[/] [grey70]Todo al dia.[/]\n")
            return

        ahora = orchestrator.clock()
        clientes: list[tuple] = []
        humanos: list[tuple] = []
        for fila in pendientes:
            outcome = orchestrator.snapshot(fila.thread_id)
            (clientes if outcome.waiting_for == WAITING_CUSTOMER else humanos).append(
                (fila, outcome)
            )

        # --- Lo que espera a una persona: es lo que bloquea de verdad ------
        if humanos:
            console.print("\n[bold red]REQUIEREN TU DECISION[/]\n")
            for fila, outcome in humanos:
                peticion = outcome.request or {}
                orden = outcome.state.get("order") or {}
                opciones = peticion.get("options") or []
                cuerpo = "[bold]{0}[/]  ·  {1}\n\n{2}".format(
                    fila.order_id,
                    orden.get("customer_name") or "(sin nombre)",
                    peticion.get("question", ""),
                )
                if opciones:
                    cuerpo += "\n\n[grey70]Responde con:[/] {0}".format(" / ".join(opciones))
                cuerpo += "\n[grey70]  python main.py --human {0} \"<respuesta>\"[/]".format(
                    fila.thread_id
                )
                console.print(Panel(cuerpo, border_style="red", expand=False))

        # --- Lo que espera al cliente: aqui va el trabajo diario ----------
        if clientes:
            console.print("\n[bold cyan]ESPERANDO RESPUESTA DEL CLIENTE[/]\n")
            for fila, outcome in clientes:
                orden = outcome.state.get("order") or {}
                telefono = (outcome.request or {}).get("phone", "")
                intento = (outcome.request or {}).get("attempt", 1)
                vence = parse_iso(fila.deadline)
                restante = ""
                if vence is not None:
                    horas = (vence - ahora.replace(tzinfo=vence.tzinfo)).total_seconds() / 3600
                    restante = (
                        " · vence en {0:.0f}h ({1})".format(
                            horas, to_local(fila.deadline, settings.timezone_name)
                        )
                        if horas > 0
                        else " · [bold red]YA VENCIO[/]"
                    )
                console.print(
                    "  [bold]{0}[/]  {1}  ·  [bold]{2}[/]  · intento {3}{4}".format(
                        fila.order_id,
                        orden.get("customer_name") or "(sin nombre)",
                        telefono,
                        intento,
                        restante,
                    )
                )
                console.print(
                    Panel(
                        pending_message(outcome.state),
                        title="mensaje a enviar",
                        border_style="grey42",
                        expand=False,
                    )
                )
                console.print(
                    "  [grey70]Copiarlo:[/]  python main.py --copiar {0}\n"
                    "  [grey70]Cuando responda:[/]  python main.py --reply \"{1}\" \"su respuesta\"\n".format(
                        fila.order_id, telefono
                    )
                )


def cmd_backfill(limite: int, dias: int | None, aplicar: bool) -> None:
    """Red de seguridad: rescata pedidos que nunca entraron por webhook."""
    with Orchestrator() as orchestrator:
        console_ui.header(
            "RED DE SEGURIDAD",
            "[grey70]Buscando pedidos de Shopify que nunca entraron al sistema"
            "{0}[/]".format("" if aplicar else " · modo informe, no se procesa nada"),
        )
        try:
            informe = orchestrator.backfill(limit=limite, max_age_days=dias, apply=aplicar)
        except ExternalApiError as exc:
            console.print(
                "\n[bold red]No se pudo leer los pedidos de Shopify.[/]\n"
                "[grey70]{0}[/]\n".format(exc.detail)
            )
            return

        resumen = Table(header_style="bold blue")
        resumen.add_column("Revisados en Shopify", justify="right")
        resumen.add_column("Ya conocidos", justify="right")
        resumen.add_column("Cancelados", justify="right")
        resumen.add_column("Muy viejos", justify="right")
        resumen.add_column("SE ESCAPARON", justify="right")
        resumen.add_row(
            str(informe.reviewed),
            str(informe.already_known),
            str(informe.cancelled),
            "{0} (>{1}d)".format(informe.too_old, informe.max_age_days),
            "[bold yellow]{0}[/]".format(informe.missing),
        )
        console.print(resumen)

        if not informe.missing:
            console.print(
                "\n[bold green]Ningun pedido se quedo sin procesar.[/] "
                "[grey70]El webhook los recibio todos.[/]\n"
            )
            return

        detalle = Table(title="Pedidos que se escaparon", header_style="bold blue")
        detalle.add_column("Pedido")
        detalle.add_column("Fecha")
        detalle.add_column("Cliente", overflow="fold")
        detalle.add_column("Ciudad")
        for raw in informe.candidates:
            orden = shopify.normalize_order(raw)
            detalle.add_row(
                str(raw.get("name") or orden["order_id"]),
                str(raw.get("created_at", ""))[:10],
                orden["customer_name"] or "(sin nombre)",
                orden["city"] or "(sin ciudad)",
            )
        console.print()
        console.print(detalle)

        if not aplicar:
            console.print(
                "\n[bold yellow]No se proceso nada todavia.[/]\n"
                "[grey70]Procesar un pedido le escribe al cliente por WhatsApp. Revisa la\n"
                "lista de arriba y, si esta bien, vuelve a correr agregando [bold]--aplicar[/]:\n\n"
                "  python main.py --backfill --aplicar\n[/]"
            )
            return

        console.print()
        for outcome in informe.processed:
            show_pause(outcome)


def cmd_sync_retry() -> None:
    """Reintenta las escrituras a Shopify que quedaron pendientes."""
    with Orchestrator() as orchestrator:
        console_ui.header("REINTENTO DE ESCRITURA EN SHOPIFY", "")
        pendientes = orchestrator.pending_sync()
        if not pendientes:
            console.print("\n[grey70]No hay escrituras pendientes.[/]\n")
            return
        for resultado in orchestrator.retry_shopify_sync():
            ok = resultado["estado"] == "aplicado"
            console_ui.step(
                "GERENTE",
                "{0}: {1}{2}".format(
                    resultado["order_id"],
                    resultado["estado"],
                    "" if ok else " ({0})".format(resultado.get("error", "")),
                ),
                "ok" if ok else "fail",
            )
        console.print()


def cmd_pending() -> None:
    with Orchestrator() as orchestrator:
        pending_table(orchestrator)


def cmd_serve(host: str, port: int) -> None:
    """Levanta el servidor de webhooks."""
    import uvicorn  # import perezoso: el resto del CLI no lo necesita

    from novamarket.webhooks import create_app

    faltantes = [
        nombre
        for nombre, valor in (
            ("SHOPIFY_WEBHOOK_SECRET", settings.shopify_webhook_secret),
            ("WHATSAPP_APP_SECRET", settings.whatsapp_app_secret),
            ("WHATSAPP_VERIFY_TOKEN", settings.whatsapp_verify_token),
        )
        if not valor
    ]
    console_ui.header(
        "SERVIDOR DE WEBHOOKS",
        "[grey70]http://{0}:{1}\n"
        "  POST /webhooks/shopify/orders-create\n"
        "  GET  /webhooks/whatsapp   (verificacion de Meta)\n"
        "  POST /webhooks/whatsapp   (mensajes entrantes)[/]".format(host, port),
    )
    if faltantes:
        console.print(
            "\n[bold yellow]Faltan secretos: {0}[/]\n"
            "[grey70]Esos endpoints responderan 503 hasta configurarlos en .env. "
            "No se procesa nada que no se pueda verificar.[/]\n".format(", ".join(faltantes))
        )

    # Se imprime SIEMPRE: antes de apuntarle una tienda real hay que poder ver
    # de un vistazo que esta conectado al mundo y que sigue mockeado.
    estado = "  ".join(
        "[{0}]{1}={2}[/]".format(
            "bold red" if settings.is_live(nombre) else "green",
            nombre,
            "LIVE" if settings.is_live(nombre) else "mock",
        )
        for nombre in INTEGRATIONS
    )
    console.print("\n  Integraciones:  {0}\n".format(estado))
    uvicorn.run(create_app(), host=host, port=port, log_level="info")


ENV_PATH = PROJECT_ROOT / ".env"


def write_env_key(path: Path, variable: str, value: str) -> str:
    """Escribe `variable=value` en un archivo .env conservando el resto.

    Solo toca la linea que asigna esa variable, nunca los comentarios que la
    mencionan: en el .env de ejemplo hay un `# Queda algo asi: VAR=AIza...`
    que un reemplazo ingenuo pisaria dejando la configuracion rota.
    """
    linea = "{0}={1}".format(variable, value)
    prefijo = "{0}=".format(variable)

    lineas = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for i, actual in enumerate(lineas):
        if actual.startswith(prefijo):  # sin lstrip: un "#" delante es comentario
            lineas[i] = linea
            break
    else:
        lineas.append(linea)

    path.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    return linea


def pick_key_from_text(texto: str) -> str:
    """Primera linea con contenido de un texto pegado.

    `Get-Clipboard` puede devolver varias lineas y un salto al final; la clave
    es la primera que traiga algo.
    """
    for linea in (texto or "").splitlines():
        candidato = linea.strip()
        if candidato:
            return candidato
    return ""


# Senales de que lo copiado es una instruccion de consola y no un secreto.
# Pasa de verdad, y es culpa del propio flujo: al usuario se le da un comando
# para que lo copie y lo ejecute, y ese comando lee el portapapeles. El
# comando pisa al secreto que acababa de copiar, y sin esto la herramienta le
# ofrece guardar su propia linea de invocacion como si fuera la llave.
_PINTA_DE_COMANDO = (
    "python", "main.py", "--set-", "cd ", ".venv", "powershell", "&&", "; ",
)


def parece_comando(texto: str) -> bool:
    bajo = texto.lower()
    return any(pista in bajo for pista in _PINTA_DE_COMANDO)


def read_clipboard() -> str:
    """Lee el portapapeles de Windows. Cadena vacia si no se puede."""
    import subprocess

    try:
        proceso = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proceso.returncode != 0:
        return ""
    return pick_key_from_text(proceso.stdout)


def cmd_set_key() -> None:
    """Guarda la clave en .env sin que tenga que pasar por el chat.

    Primero intenta leerla del portapapeles: pegar en una consola de Windows
    mientras se pide una contrasena no funciona con Ctrl+V (la consola inserta
    el codigo de la tecla, no el texto), y ese fallo es silencioso.
    """
    import getpass

    console_ui.header(
        "GUARDAR LA CLAVE DE GOOGLE MAPS",
        "[grey70]Se guarda en .env, que esta en .gitignore.[/]",
    )

    clave = ""
    del_portapapeles = read_clipboard()

    if del_portapapeles.startswith("AIza"):
        console.print(
            "  En el portapapeles hay una clave de [bold]{0} caracteres[/] que empieza "
            "por [bold]{1}...[/]".format(len(del_portapapeles), del_portapapeles[:6])
        )
        try:
            respuesta = input("  La guardo? (s/n): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            respuesta = "n"
        if respuesta.startswith("s"):
            clave = del_portapapeles

    if not clave:
        if del_portapapeles and not del_portapapeles.startswith("AIza"):
            console.print(
                "  [grey70]El portapapeles no tiene una clave de Google "
                "(no empieza por 'AIza').[/]"
            )
        console.print(
            "\n  [grey70]Escribela a mano. No se vera en pantalla: es normal.\n"
            "  En la consola de Windows, Ctrl+V NO pega aqui; usa clic derecho.[/]"
        )
        try:
            clave = getpass.getpass("  Clave: ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[grey70]Cancelado. No se guardo nada.[/]\n")
            return

    if not clave:
        console.print("\n[bold red]No se recibio nada.[/] [grey70]No se guardo nada.[/]\n")
        return
    if len(clave) < 20 or not clave.startswith("AIza"):
        console.print(
            "\n[bold red]Eso no parece una clave de Google.[/]\n"
            "[grey70]Son unos 39 caracteres y empiezan por 'AIza'. Lo recibido tiene {0}.\n"
            "No se guardo nada: mejor eso que dejarte una clave rota creyendo que "
            "quedo bien.[/]\n".format(len(clave))
        )
        return

    write_env_key(ENV_PATH, "GOOGLE_MAPS_API_KEY", clave)
    # Se activa aqui y no antes: `NOVAMARKET_LIVE=maps` sin clave deja el
    # sistema pidiendole a Google con las manos vacias, y todo escala a un
    # humano. Las dos cosas van juntas o no van.
    write_env_key(ENV_PATH, "NOVAMARKET_LIVE", "maps")
    console.print(
        "\n[bold green]Guardada[/] en .env ({0} caracteres, empieza por {1}...).\n"
        "[grey70]Ese archivo esta en .gitignore: no sale de tu computador.\n"
        "Tambien active NOVAMARKET_LIVE=maps: la geocodificacion ya es real y\n"
        "todo lo demas sigue simulado.[/]\n\n"
        "Ahora corre:\n"
        "  [bold]python main.py --calibrar docs/direcciones-formatos-colombia.txt[/]\n".format(
            len(clave), clave[:6]
        )
    )


#: Secretos que se pueden guardar con `--set-secret <nombre>`.
#: nombre -> (variable de entorno, para que sirve, largo minimo aceptable)
SECRETOS = {
    "shopify": (
        "SHOPIFY_WEBHOOK_SECRET",
        "clave de firma de los webhooks (Shopify > Configuracion > Notificaciones)",
        8,
    ),
    "tienda": (
        "SHOPIFY_STORE_DOMAIN",
        "dominio de tu tienda, tipo tu-tienda.myshopify.com",
        8,
    ),
    "shopify-token": (
        "SHOPIFY_ADMIN_TOKEN",
        "token de la app privada de Shopify con permiso read_orders (empieza por shpat_)",
        8,
    ),
    "whatsapp-token": (
        "WHATSAPP_TOKEN",
        "token de acceso de la app de Meta (WhatsApp > Configuracion de la API)",
        20,
    ),
    "whatsapp-numero": (
        "WHATSAPP_PHONE_NUMBER_ID",
        "identificador del numero de telefono, en esa misma pantalla de Meta",
        5,
    ),
    "whatsapp-plantilla": (
        "WHATSAPP_TEMPLATE",
        "nombre de la plantilla aprobada; 'hello_world' sirve para la primera prueba",
        3,
    ),
    "whatsapp-firma": (
        "WHATSAPP_APP_SECRET",
        "clave secreta de la app de Meta, para verificar los webhooks entrantes",
        8,
    ),
    "verify": (
        "WHATSAPP_VERIFY_TOKEN",
        "token de verificacion que inventas tu para el handshake de Meta",
        8,
    ),
    "dropi": (
        "DROPI_INTEGRATION_KEY",
        "llave de integracion de Dropi (Mis Integraciones > el ojo azul de tu tienda)",
        20,
    ),
    "meta": (
        "META_TOKEN",
        "token de usuario del sistema de Meta, con permiso ads_read (no vence)",
        30,
    ),
}

#: Una integracion se activa sola cuando estan TODAS sus variables. Dejarla
#: en vivo a medias solo produce fallos en cada llamada.
ACTIVACIONES = {
    "shopify_read": ("SHOPIFY_STORE_DOMAIN", "SHOPIFY_ADMIN_TOKEN"),
    "whatsapp": ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID"),
}


def _leer_env(variable: str) -> str:
    """Lee una variable directo del archivo .env, sin depender del proceso."""
    if not ENV_PATH.exists():
        return ""
    prefijo = "{0}=".format(variable)
    for linea in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if linea.startswith(prefijo):
            return linea[len(prefijo) :].strip().strip('"').strip("'")
    return ""


def cmd_set_secret(nombre: str) -> None:
    """Guarda un secreto de webhook en .env, leyendolo del portapapeles.

    Mismo motivo que `--set-key`: pegar en una consola de Windows mientras se
    pide una contrasena no funciona con Ctrl+V, y falla en silencio.
    """
    import getpass

    if nombre not in SECRETOS:
        console.print(
            "\n[bold red]Secreto desconocido: {0}[/]\n"
            "[grey70]Validos: {1}[/]\n".format(nombre, ", ".join(SECRETOS))
        )
        return

    variable, descripcion, minimo = SECRETOS[nombre]
    console_ui.header("GUARDAR {0}".format(variable), "[grey70]{0}[/]".format(descripcion))

    valor = ""
    del_portapapeles = read_clipboard()
    if del_portapapeles and parece_comando(del_portapapeles):
        console.print(
            "\n  [bold yellow]En el portapapeles hay un comando, no un secreto.[/]\n"
            "  [grey70]Seguramente copiaste la linea para ejecutar esto, y eso piso\n"
            "  lo que tenias copiado antes. Vuelve a copiar el secreto y pegalo\n"
            "  abajo con CLIC DERECHO (Ctrl+V no funciona en la consola de\n"
            "  Windows).[/]"
        )
        del_portapapeles = ""
    if len(del_portapapeles) >= minimo:
        console.print(
            "  En el portapapeles hay algo de [bold]{0} caracteres[/] que empieza "
            "por [bold]{1}...[/]".format(len(del_portapapeles), del_portapapeles[:4])
        )
        try:
            if input("  Lo guardo? (s/n): ").strip().lower().startswith("s"):
                valor = del_portapapeles
        except (EOFError, KeyboardInterrupt):
            pass

    if not valor:
        console.print(
            "\n  [grey70]Escribelo a mano. No se vera en pantalla.\n"
            "  En la consola de Windows usa clic derecho para pegar, no Ctrl+V.[/]"
        )
        try:
            valor = getpass.getpass("  Valor: ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[grey70]Cancelado.[/]\n")
            return

    if len(valor) < minimo:
        console.print(
            "\n[bold red]Eso parece demasiado corto ({0} caracteres, se esperan al menos "
            "{1}).[/]\n[grey70]No se guardo nada. Mejor eso que dejarte una credencial "
            "rota creyendo que quedo bien.[/]\n".format(len(valor), minimo)
        )
        return

    # El mismo guardia, pero sobre el valor FINAL. Revisarlo solo al leer el
    # portapapeles no basta: pegando con clic derecho en el prompt manual, el
    # comando entra igual y se guarda como si fuera la llave. Paso asi, y la
    # credencial rota se descubre horas despues, al fallar la API.
    if parece_comando(valor):
        console.print(
            "\n[bold red]Eso es un comando, no un secreto.[/]\n"
            "[grey70]Empieza por: {0}...\n\n"
            "Vuelve a copiar el secreto de su pagina y corre esto otra vez con\n"
            "la flecha arriba del teclado, para no volver a pisarlo.[/]\n".format(valor[:24])
        )
        return

    write_env_key(ENV_PATH, variable, valor)
    mensaje = "\n[bold green]Guardado[/] {0} en .env ({1} caracteres).\n".format(
        variable, len(valor)
    )

    # Se activa la integracion solo cuando estan TODAS sus variables: dejarla
    # en vivo a medias haria fallar cada llamada.
    activada = None
    faltantes: list[str] = []
    for integracion, requeridas in ACTIVACIONES.items():
        if variable not in requeridas:
            continue
        ausentes = [var for var in requeridas if not _leer_env(var)]
        if ausentes:
            faltantes = ausentes
        elif not settings.is_live(integracion):
            activas = set(settings.live_integrations) | {integracion}
            write_env_key(ENV_PATH, "NOVAMARKET_LIVE", ",".join(sorted(activas)))
            activada = integracion

    if activada == "shopify_read":
        mensaje += (
            "[grey70]Ya estan el dominio y el token: active shopify_read.\n"
            "Prueba con: [bold]python main.py --backfill[/][/]\n"
        )
    elif activada == "whatsapp":
        mensaje += (
            "[bold green]WhatsApp queda en vivo.[/] [grey70]Los mensajes salen de verdad.\n"
            "Reinicia el servidor si lo tienes corriendo.[/]\n"
        )
    elif faltantes:
        mensaje += "[grey70]Falta {0}. Guardalo y la integracion se activa sola.[/]\n".format(
            " y ".join(faltantes)
        )
    else:
        mensaje += "[grey70]Reinicia el servidor para que lo tome.[/]\n"

    console.print(mensaje)


def cmd_calibrate(path: str) -> None:
    """Mide el umbral de precision contra direcciones reales.

    Antes de confiar en la compuerta hay que saber cuantas de TUS direcciones
    la pasan. En Colombia las direcciones se escriben de muchas formas y
    Google no siempre devuelve ROOFTOP aunque la casa exista. Si esta
    herramienta dice que solo pasa el 40%, el problema no son los clientes:
    es el umbral, y hay que ajustarlo con datos, no a ojo.

    Formato del archivo: una direccion por linea. Opcionalmente la ciudad
    declarada despues de una barra vertical, para medir tambien ese cruce:

        Carrera 27 # 36-14, Bucaramanga, Santander, CO | Bucaramanga
    """
    from collections import Counter

    from novamarket.agents import verification
    from novamarket.tools import google_maps as gmaps
    from novamarket.tools.base import ExternalApiError

    archivo = Path(path)
    if not archivo.exists():
        console.print("\n[bold red]No existe el archivo {0}[/]\n".format(path))
        return
    if not settings.is_live("maps"):
        console.print(
            "\n[bold red]Esto necesita geocodificacion real.[/]\n"
            "[grey70]Pon NOVAMARKET_LIVE=maps y GOOGLE_MAPS_API_KEY en .env. "
            "Contra el mock, el resultado no significa nada.[/]\n"
        )
        return

    lineas = [
        linea.strip()
        for linea in archivo.read_text(encoding="utf-8").splitlines()
        if linea.strip() and not linea.startswith("#")
    ]
    console_ui.header(
        "CALIBRACION DEL UMBRAL",
        "[grey70]{0} direcciones · exigiendo {1}[/]".format(
            len(lineas), " o ".join(settings.accepted_location_types)
        ),
    )

    tabla = Table(header_style="bold blue")
    tabla.add_column("Direccion", overflow="fold", max_width=44)
    tabla.add_column("Precision")
    tabla.add_column("Resultado")
    tabla.add_column("Motivo", overflow="fold")

    precisiones: Counter[str] = Counter()
    motivos: Counter[str] = Counter()
    aceptadas = revision = errores = parciales = 0

    for linea in lineas:
        direccion, _, ciudad = (part.strip() for part in linea.partition("|"))
        try:
            respuesta = gmaps.geocode(direccion)
        except ExternalApiError as exc:
            errores += 1
            motivos["ERROR_API"] += 1
            tabla.add_row(direccion, "-", "[bold yellow]ERROR[/]", exc.detail)
            continue

        resultados = respuesta.get("results") or []
        if respuesta.get("status") != "OK" or not resultados:
            motivos[respuesta.get("status", "?")] += 1
            tabla.add_row(direccion, "-", "[bold red]RECHAZADA[/]", respuesta.get("status", "?"))
            continue

        geo = verification.describe_result(resultados[0], respuesta)
        precisiones[geo["location_type"] or "?"] += 1
        parciales += 1 if geo["partial_match"] else 0

        # La ciudad solo se cruza si el archivo la trae.
        declarada = ciudad or geo["verified_city"]
        veredicto = verification.evaluate_result(geo, declarada)
        explicacion = (
            verification.explain(veredicto.reason, geo, declarada) if veredicto.reason else ""
        )

        if veredicto.outcome is verification.GateOutcome.ACCEPT:
            aceptadas += 1
            tabla.add_row(direccion, geo["location_type"], "[bold green]ACEPTADA[/]", "")
        elif veredicto.outcome is verification.GateOutcome.REVIEW:
            revision += 1
            motivos["revision {0}".format(veredicto.reason.value)] += 1
            tabla.add_row(
                direccion, geo["location_type"], "[bold yellow]A REVISION[/]", explicacion
            )
        else:
            motivos["rechazo {0}".format(veredicto.reason.value)] += 1
            tabla.add_row(direccion, geo["location_type"], "[bold red]RECHAZADA[/]", explicacion)

    console.print(tabla)

    total = len(lineas)
    rechazadas = total - aceptadas - revision - errores
    pct = lambda n: (n / total * 100) if total else 0.0  # noqa: E731

    resumen = Table(title="RESUMEN", header_style="bold blue")
    resumen.add_column("Metrica")
    resumen.add_column("Valor", justify="right")
    resumen.add_row("Direcciones evaluadas", str(total))
    resumen.add_row("Aceptadas solas", "{0} ({1:.0f}%)".format(aceptadas, pct(aceptadas)))
    resumen.add_row("A revision humana", "{0} ({1:.0f}%)".format(revision, pct(revision)))
    resumen.add_row("Rechazadas", "{0} ({1:.0f}%)".format(rechazadas, pct(rechazadas)))
    resumen.add_row("Errores de API", str(errores))
    resumen.add_row("Con partial_match", str(parciales))
    for precision, cuantas in precisiones.most_common():
        resumen.add_row("  precision {0}".format(precision), str(cuantas))
    for motivo, cuantas in motivos.most_common():
        resumen.add_row("  {0}".format(motivo), str(cuantas))
    console.print()
    console.print(resumen)

    if not total:
        return

    # Lo que importa no es cuantas pasan solas, sino cuantas NO se pierden.
    # Una que va a revision no es una venta perdida: es una decision aplazada.
    no_perdidas = pct(aceptadas + revision)
    if rechazadas and pct(rechazadas) > 30:
        console.print(
            "\n[bold yellow]Se rechaza el {0:.0f}% de plano.[/]\n"
            "[grey70]Revisa esas una por una. Si son direcciones reales que si se\n"
            "entregaron, el umbral esta apretado: hay que aflojar\n"
            "`accepted_location_types` en config.py y volver a medir.[/]\n".format(pct(rechazadas))
        )
    else:
        console.print(
            "\n[bold green]El {0:.0f}% sigue adelante[/] "
            "[grey70]({1:.0f}% solas, {2:.0f}% con visto bueno de una persona). "
            "Solo se pierde el {3:.0f}%.[/]\n".format(
                no_perdidas, pct(aceptadas), pct(revision), pct(rechazadas)
            )
        )
    if revision:
        console.print(
            "[grey70]Las de revision son las que hay que mirar primero: cada una que\n"
            "apruebes o rechaces es un dato para calibrar `NOVAMARKET_PARTIAL_MATCH`.[/]\n"
        )


def cmd_publicidad(archivo: str = "") -> None:
    """Analiza los conjuntos de anuncios contra las ventas confirmadas.

    Las cifras de Meta llegan por archivo porque en esta maquina todavia no
    hay token de su API. Cuando lo haya, se cambia de donde salen y el resto
    no se entera.
    """
    import json

    from novamarket.ads import consola
    from novamarket.ads.analisis import analizar
    from novamarket.ads.reglas import umbrales_actuales
    from novamarket.ads.union import confirmadas_por_conjunto

    if not archivo:
        console.print(
            "@[bold red]Falta el archivo con las cifras de Meta.[/]@"
            "[grey70]Uso:  python main.py --publicidad cifras.json@@"
            "El archivo es una lista de conjuntos de anuncios:@"
            '  [{"id": "120210...", "nombre": "Crispetera", "gasto": 200000,@'
            '    "ventas_meta": 10, "dias_activo": 5}]@[/]'.replace("@", chr(10))
        )
        return

    ruta = Path(archivo)
    if not ruta.exists():
        console.print("@[bold red]No encuentro {0}[/]@".replace("@", chr(10)).format(ruta))
        return

    try:
        filas = json.loads(ruta.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        console.print(
            "@[bold red]No pude leer el archivo:[/] {0}@".replace("@", chr(10)).format(exc)
        )
        return

    if not isinstance(filas, list):
        console.print(
            "@[bold red]El archivo tiene que ser una lista de conjuntos.[/]@".replace(
                "@", chr(10)
            )
        )
        return

    with Orchestrator() as orchestrator:
        confirmadas = confirmadas_por_conjunto(orchestrator)

    consola.mostrar(analizar(filas, confirmadas, umbrales_actuales()))


def cmd_clave_panel(publica: str = "") -> None:
    """Genera (o reusa) la clave del panel y muestra como abrirlo.

    La clave la genera el programa y no la elige la persona a proposito: el
    panel se sirve por un tunel publico, y una clave corta o adivinable
    dejaria a la vista telefonos y direcciones de clientes.
    """
    import secrets as _secrets

    clave = settings.panel_token
    nueva = not clave
    if nueva:
        clave = _secrets.token_urlsafe(24)
        write_env_key(ENV_PATH, "NOVAMARKET_PANEL_TOKEN", clave)

    console_ui.header(
        "PANEL DE CONTROL",
        "[grey70]Clave {0}.[/]".format("creada" if nueva else "ya existente"),
    )
    console.print(
        "\n  En este computador:\n"
        "    [bold]http://127.0.0.1:8000/panel?k={0}[/]\n".format(clave)
    )
    if publica:
        console.print(
            "  Desde el celular (o desde cualquier parte):\n"
            "    [bold]{0}/panel?k={1}[/]\n".format(publica.rstrip("/"), clave)
        )
    else:
        console.print(
            "  [grey70]Para abrirlo desde el celular, pasale la direccion publica\n"
            "  del tunel:\n"
            "    python main.py --clave-panel --url https://algo.trycloudflare.com[/]\n"
        )
    console.print(
        "  [grey70]Ese enlace es la llave: quien lo tenga, entra. La clave queda\n"
        "  guardada en una cookie la primera vez, asi que no hay que arrastrarla\n"
        "  en cada enlace.\n"
        "  Si se te escapa, borra NOVAMARKET_PANEL_TOKEN del .env y vuelve a\n"
        "  correr esto para sacar una nueva.[/]\n"
    )
    if nueva:
        console.print("  [bold yellow]Reinicia el servidor para que tome la clave.[/]\n")


def cmd_autorizar_dropi() -> None:
    """Consigue el permiso de Dropi para despachar. Se corre UNA sola vez.

    Durante semanas el despacho real estuvo detenido esperando que Dropi
    autorizara la IP de esta maquina en su API REST. Su servidor MCP no mira
    la IP sino el token, y permite que el programa se registre solo: de ahi
    que esto se pueda resolver sin pedirle permiso a nadie.

    El flujo es el estandar de OAuth con PKCE: se levanta un servidor minimo
    en 127.0.0.1, se abre el navegador para que una persona apruebe en su
    cuenta de Dropi, y el codigo que vuelve se cambia por un refresh token.

    Ese refresh token ES la credencial: quien lo tenga opera la cuenta. Por
    eso se guarda en el `.env` (que esta en `.gitignore`) y **no se imprime
    en pantalla**: esta terminal puede quedar en un historial o en una
    captura.
    """
    import secrets as _secrets
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse

    from novamarket.tools import dropi_mcp
    from novamarket.tools.base import ExternalApiError

    console_ui.header("AUTORIZAR DROPI", "[grey70]Permiso para despachar pedidos de verdad.[/]")

    recibido: dict[str, str] = {}

    class _Callback(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802  (lo exige http.server)
            partes = parse_qs(urlparse(self.path).query)
            recibido["code"] = (partes.get("code") or [""])[0]
            recibido["state"] = (partes.get("state") or [""])[0]
            recibido["error"] = (partes.get("error") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            mensaje = "Listo. Ya puedes cerrar esta pestana y volver a la terminal."
            if recibido["error"]:
                mensaje = "Dropi rechazo la autorizacion: {0}".format(recibido["error"])
            self.wfile.write(
                "<html><body style='font-family:sans-serif;padding:40px'>"
                "<h2>{0}</h2></body></html>".format(mensaje).encode("utf-8")
            )

        def log_message(self, *_a):  # silencia el log del servidor
            return

    try:
        client_id = settings.dropi_mcp_client_id or dropi_mcp.registrar_cliente()
        verifier, challenge = dropi_mcp.generar_pkce()
        estado = _secrets.token_urlsafe(16)
        url = dropi_mcp.url_de_autorizacion(client_id, challenge, estado)
    except ExternalApiError as exc:
        console.print("\n  [bold red]No se pudo preparar la autorizacion.[/]")
        console.print("  [grey70]{0}[/]\n".format(exc.detail))
        return

    servidor = HTTPServer(("127.0.0.1", 8765), _Callback)
    hilo = threading.Thread(target=servidor.handle_request, daemon=True)
    hilo.start()

    console.print("\n  Abriendo el navegador para que apruebes en tu cuenta de Dropi.")
    console.print("  [grey70]Si no abre solo, copia esta direccion:[/]\n")
    console.print("    [bold]{0}[/]\n".format(url))
    webbrowser.open(url)

    hilo.join(timeout=300)
    servidor.server_close()

    if recibido.get("error"):
        console.print("  [bold red]Dropi rechazo la autorizacion:[/] {0}\n".format(recibido["error"]))
        return
    if not recibido.get("code"):
        console.print("  [bold yellow]No llego ninguna respuesta en 5 minutos.[/]")
        console.print("  [grey70]Vuelve a correr el comando.[/]\n")
        return
    if recibido.get("state") != estado:
        # Defensa contra CSRF: si el estado no vuelve igual, el codigo no
        # vino de la peticion que hicimos nosotros.
        console.print("  [bold red]El estado no coincide. Se descarta por seguridad.[/]\n")
        return

    try:
        tokens = dropi_mcp.canjear_codigo(client_id, recibido["code"], verifier)
    except ExternalApiError as exc:
        console.print("  [bold red]No se pudo canjear el codigo.[/] {0}\n".format(exc.detail))
        return

    refresh = tokens.get("refresh_token", "")
    if not refresh:
        console.print(
            "  [bold red]Dropi no devolvio refresh token.[/] "
            "Sin el, el acceso se vence en una hora y no se puede renovar.\n"
        )
        return

    write_env_key(ENV_PATH, "DROPI_MCP_CLIENT_ID", client_id)
    write_env_key(ENV_PATH, "DROPI_MCP_REFRESH_TOKEN", refresh)

    console.print("  [bold green]Autorizado.[/] Credencial guardada en el .env.\n")
    console.print(
        "  [grey70]Falta un paso para despachar de verdad:\n"
        "    1. Pon el id del producto en DROPI_SKU_MAP, por ejemplo:\n"
        "       DROPI_SKU_MAP={\"CIN-CRP-01\": 1847013}\n"
        "    2. Agrega 'dropi' a NOVAMARKET_LIVE\n"
        "    3. Reinicia el servidor\n[/]"
    )


def cmd_reset() -> None:
    removed = 0
    for suffix in ("", "-wal", "-shm"):
        target = settings.db_path.with_name(settings.db_path.name + suffix)
        if target.exists():
            target.unlink()
            removed += 1
    console.print("\n[bold]Base de datos borrada[/] ({0} archivos).\n".format(removed))


def main() -> None:
    parser = argparse.ArgumentParser(description="Novamarket AI Agents")
    parser.add_argument("--list", action="store_true", help="lista los escenarios simulados")
    parser.add_argument("--order", metavar="ID", help="arranca un pedido en la base persistente")
    parser.add_argument(
        "--reply", nargs=2, metavar=("TELEFONO", "TEXTO"), help="simula un WhatsApp entrante"
    )
    parser.add_argument(
        "--human", nargs=2, metavar=("THREAD", "RESPUESTA"), help="responde un escalamiento"
    )
    parser.add_argument("--sweep", action="store_true", help="vence las esperas cumplidas")
    parser.add_argument(
        "--interval",
        type=int,
        default=0,
        metavar="SEG",
        help="con --sweep: repite cada SEG segundos en vez de una sola pasada",
    )
    parser.add_argument(
        "--sync-retry", action="store_true", help="reintenta las escrituras pendientes en Shopify"
    )
    parser.add_argument("--pending", action="store_true", help="muestra la bandeja de pendientes")
    parser.add_argument("--reset", action="store_true", help="borra la base de datos persistente")
    parser.add_argument(
        "--calibrar",
        metavar="ARCHIVO",
        help="mide el umbral de precision contra un archivo de direcciones reales",
    )
    parser.add_argument(
        "--set-key",
        action="store_true",
        help="guarda la clave de Google Maps en .env sin mostrarla en pantalla",
    )
    parser.add_argument(
        "--set-secret",
        metavar="NOMBRE",
        choices=sorted(SECRETOS),
        help="guarda un secreto de webhook en .env: {0}".format(", ".join(sorted(SECRETOS))),
    )
    parser.add_argument(
        "--configurar",
        action="store_true",
        help="asistente: te pide los datos uno por uno y activa lo que corresponda",
    )
    parser.add_argument(
        "--estado", action="store_true", help="que esta configurado y que falta"
    )
    parser.add_argument(
        "--probar-whatsapp",
        metavar="NUMERO",
        help="manda un WhatsApp real a ese numero y dice que respondio Meta",
    )
    parser.add_argument(
        "--historial",
        action="store_true",
        help="todos los pedidos que han pasado y como terminaron",
    )
    parser.add_argument(
        "--detalle",
        metavar="PEDIDO",
        help="el paso a paso de un pedido: que hizo cada agente y por que",
    )
    parser.add_argument(
        "--bandeja",
        action="store_true",
        help="lo que espera intervencion humana, con el mensaje listo para enviar",
    )
    parser.add_argument(
        "--copiar",
        metavar="PEDIDO",
        help="copia al portapapeles el mensaje que hay que enviarle a ese cliente",
    )
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="rescata pedidos de Shopify que nunca entraron por webhook",
    )
    parser.add_argument(
        "--aplicar",
        action="store_true",
        help="con --backfill: procesa de verdad (sin esto solo informa)",
    )
    parser.add_argument("--limite", type=int, default=50, help="pedidos a revisar (con --backfill)")
    parser.add_argument(
        "--dias",
        type=int,
        default=None,
        help="antiguedad maxima en dias (con --backfill; por defecto {0})".format(
            settings.backfill_max_age_days
        ),
    )
    parser.add_argument(
        "--publicidad",
        nargs="?",
        const="",
        metavar="ARCHIVO",
        help="analiza los anuncios contra las ventas confirmadas",
    )
    parser.add_argument(
        "--clave-panel", action="store_true", help="muestra la clave y el enlace del panel"
    )
    parser.add_argument(
        "--url", default="", metavar="URL", help="direccion publica del tunel (con --clave-panel)"
    )
    parser.add_argument(
        "--autorizar-dropi",
        action="store_true",
        help="consigue el permiso de Dropi para despachar (una sola vez)",
    )
    parser.add_argument("--serve", action="store_true", help="levanta el servidor de webhooks")
    parser.add_argument("--host", default="127.0.0.1", help="host del servidor (con --serve)")
    parser.add_argument("--port", type=int, default=8000, help="puerto del servidor (con --serve)")
    args = parser.parse_args()

    if args.publicidad is not None:
        cmd_publicidad(args.publicidad)
        return

    if args.clave_panel:
        cmd_clave_panel(args.url)
        return

    if args.autorizar_dropi:
        cmd_autorizar_dropi()
        return

    if args.serve:
        cmd_serve(args.host, args.port)
    elif args.list:
        cmd_list()
    elif args.reset:
        cmd_reset()
    elif args.set_key:
        cmd_set_key()
    elif args.set_secret:
        cmd_set_secret(args.set_secret)
    elif args.calibrar:
        cmd_calibrate(args.calibrar)
    elif args.configurar:
        cmd_configurar()
    elif args.estado:
        cmd_estado()
    elif args.probar_whatsapp:
        cmd_probar_whatsapp(args.probar_whatsapp)
    elif args.historial:
        cmd_historial(args.limite)
    elif args.detalle:
        cmd_detalle(args.detalle)
    elif args.bandeja:
        cmd_bandeja()
    elif args.copiar:
        cmd_copiar(args.copiar)
    elif args.pending:
        cmd_pending()
    elif args.backfill:
        cmd_backfill(args.limite, args.dias, args.aplicar)
    elif args.sync_retry:
        cmd_sync_retry()
    elif args.sweep:
        cmd_sweep(args.interval)
    elif args.order:
        cmd_order(args.order)
    elif args.reply:
        cmd_reply(*args.reply)
    elif args.human:
        cmd_human(*args.human)
    else:
        cmd_demo()


if __name__ == "__main__":
    main()
