"""Panel de control: ver a los agentes y operar sin abrir una consola.

Se sirve por el MISMO servidor y el MISMO tunel que los webhooks, asi que
funciona desde el celular sin montar nada aparte.

Por eso mismo va con clave. Esa direccion es publica, y aqui se ven nombres,
telefonos y direcciones de clientes. Sin `NOVAMARKET_PANEL_TOKEN` el panel
NO se enciende: una clave ausente nunca significa "entra quien sea", igual
que con los secretos de los webhooks.

Una decision de diseno que importa: para registrar lo que contesto el cliente
hay un campo de texto, no un boton de "confirmo". El que decide si eso es un
si sigue siendo el clasificador del Concierge, no quien mira el panel. Un
boton de "confirmar" convertiria al operador en la compuerta, que es
exactamente lo que Cero Ventas Ficticias trata de evitar.
"""

from __future__ import annotations

import hmac
import threading
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Cookie, Query
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .config import settings
from .runtime import Orchestrator
from .tools import whatsapp
from .utils import to_local

COOKIE = "nm_panel"


# ---------------------------------------------------------------------------
# Acceso
# ---------------------------------------------------------------------------
def autorizado(entregado: str | None) -> bool:
    """Compara en tiempo constante. Una clave vacia nunca autoriza."""
    esperado = settings.panel_token
    if not esperado or not entregado:
        return False
    return hmac.compare_digest(entregado, esperado)


# ---------------------------------------------------------------------------
# Lectura del estado
# ---------------------------------------------------------------------------
def _cliente(estado: dict[str, Any]) -> str:
    order = estado.get("order") or {}
    nombre = order.get("customer_name") or order.get("first_name") or ""
    return nombre.strip() or "(sin nombre)"


def enlace_whatsapp(telefono: str, mensaje: str) -> str:
    """Enlace que abre WhatsApp con el mensaje ya escrito.

    Es lo que hace util el panel en el celular: un toque y el mensaje queda
    listo para enviar, sin copiar ni pegar nada.
    """
    numero = "".join(c for c in (telefono or "") if c.isdigit())
    if not numero:
        return ""
    return "https://wa.me/{0}?text={1}".format(numero, quote(mensaje))


def recopilar(orch: Orchestrator) -> dict[str, Any]:
    """Todo lo que el panel muestra, en una sola pasada por la base."""
    decisiones: list[dict[str, Any]] = []
    esperando: list[dict[str, Any]] = []

    for fila in orch.pending():
        outcome = orch.snapshot(fila.thread_id)
        estado = outcome.state
        order = estado.get("order") or {}
        datos: dict[str, Any] = {
            "thread_id": fila.thread_id,
            "order_id": fila.order_id,
            "cliente": _cliente(estado),
            "ciudad": order.get("city", ""),
            "total": order.get("total", ""),
            "moneda": order.get("currency", "COP"),
            "telefono": order.get("phone") or fila.phone,
            "detalle": fila.detail,
            "vence": to_local(fila.deadline, settings.timezone_name),
            "entro": to_local(fila.created_at, settings.timezone_name),
        }

        if outcome.waiting_for == "HUMANO":
            peticion = outcome.request or estado.get("human_request") or {}
            geo = estado.get("geo") or {}
            datos.update(
                {
                    "pregunta": peticion.get("question") or fila.detail,
                    "opciones": peticion.get("options") or ["aprobar", "detener"],
                    "agente": peticion.get("agent", ""),
                    "direccion_cliente": order.get("address", ""),
                    "direccion_google": geo.get("formatted_address", ""),
                    "precision": geo.get("location_type", ""),
                }
            )
            decisiones.append(datos)
        else:
            mensaje = whatsapp.message_for_state(estado)
            datos.update(
                {
                    "mensaje": mensaje,
                    "intento": estado.get("confirm_attempt", 1),
                    "wa": enlace_whatsapp(datos["telefono"], mensaje),
                }
            )
            esperando.append(datos)

    # La bitacora de todos los pedidos recientes, mezclada y ordenada por
    # hora: es lo unico que deja VER a los agentes trabajando en vez de solo
    # el resultado. Sin esto habia que abrir un comando para el paso a paso.
    recientes: list[dict[str, Any]] = []
    bitacora: list[dict[str, Any]] = []
    for fila in orch.tracked()[:25]:
        pasos = orch.snapshot(fila.thread_id).state.get("audit") or []
        recientes.append(
            {
                "order_id": fila.order_id,
                "thread_id": fila.thread_id,
                "estado": fila.tracking,
                "detalle": fila.detail,
                "entro": to_local(fila.created_at, settings.timezone_name),
                "pasos": len(pasos),
            }
        )
        for indice, paso in enumerate(pasos):
            bitacora.append(
                {
                    "order_id": fila.order_id,
                    "agente": paso.get("agent", ""),
                    "estado": paso.get("status", ""),
                    "detalle": paso.get("detail", ""),
                    "at": paso.get("at", ""),
                    "i": indice,
                    "hora": to_local(paso.get("at"), settings.timezone_name),
                }
            )

    # Mas nuevo primero. Se ordena por la marca ISO original y no por la hora
    # ya formateada: "06/09 17:03" no ordena bien al cambiar de mes.
    #
    # El desempate por indice no es un detalle: las marcas van al segundo, y
    # un pedido entero pasa por los cuatro agentes en menos de eso. Sin esto,
    # los pasos de un mismo pedido salen barajados y la bitacora deja de
    # contar una historia.
    bitacora.sort(key=lambda p: (p["at"], p["i"]), reverse=True)

    return {
        "decisiones": decisiones,
        "esperando": esperando,
        "recientes": recientes,
        "bitacora": bitacora[:40],
        "refresco": settings.panel_refresh_seconds,
        "integraciones": {
            nombre: settings.is_live(nombre)
            for nombre in ("maps", "whatsapp", "dropi", "shopify_write")
        },
    }


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------
def build_router(orch: Orchestrator, lock: threading.Lock) -> APIRouter:
    router = APIRouter()

    def _no_autorizado() -> JSONResponse:
        return JSONResponse({"error": "clave invalida"}, status_code=401)

    @router.get("/", include_in_schema=False)
    def raiz() -> RedirectResponse:
        return RedirectResponse("/panel")

    @router.get("/panel", response_class=HTMLResponse)
    def panel(
        k: str | None = Query(default=None),
        nm_panel: str | None = Cookie(default=None),
    ):
        if not settings.panel_token:
            return HTMLResponse(APAGADO, status_code=503)

        # La clave llega por la URL la primera vez y se guarda en una cookie,
        # para no tener que arrastrarla en cada enlace.
        if autorizado(k):
            respuesta = RedirectResponse("/panel", status_code=303)
            respuesta.set_cookie(
                COOKIE, k or "", httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30
            )
            return respuesta
        if not autorizado(nm_panel):
            return HTMLResponse(ENTRAR, status_code=401)
        return HTMLResponse(PAGINA)

    @router.get("/panel/datos")
    def datos(nm_panel: str | None = Cookie(default=None)):
        if not autorizado(nm_panel):
            return _no_autorizado()
        with lock:
            return JSONResponse(recopilar(orch))

    @router.get("/panel/pedido")
    def pedido(
        id: str = Query(...),
        nm_panel: str | None = Cookie(default=None),
    ):
        """El paso a paso completo de UN pedido.

        Aparte de `/panel/datos` a proposito: la bitacora entera de cada
        pedido en cada refresco serian decenas de kilobytes cada quince
        segundos, y desde el celular eso se nota.
        """
        if not autorizado(nm_panel):
            return _no_autorizado()
        with lock:
            fila = orch.registry.get_by_order(id) or orch.registry.get_by_thread(id)
            if fila is None:
                return JSONResponse({"error": "no encuentro ese pedido"}, status_code=404)
            outcome = orch.snapshot(fila.thread_id)
        estado = outcome.state
        order = estado.get("order") or {}
        return JSONResponse(
            {
                "order_id": fila.order_id,
                "cliente": _cliente(estado),
                "ciudad": order.get("city", ""),
                "estado": fila.tracking,
                "dropi": outcome.dropi_order_id,
                "pasos": [
                    {
                        "agente": p.get("agent", ""),
                        "estado": p.get("status", ""),
                        "detalle": p.get("detail", ""),
                        "hora": to_local(p.get("at"), settings.timezone_name),
                    }
                    for p in (estado.get("audit") or [])
                ],
            }
        )

    @router.post("/panel/responder")
    def responder(
        nm_panel: str | None = Cookie(default=None),
        cuerpo: dict[str, Any] = Body(...),
    ):
        """Registra lo que contesto el cliente. Quien lo clasifica es el Concierge."""
        if not autorizado(nm_panel):
            return _no_autorizado()
        telefono = str(cuerpo.get("telefono", "")).strip()
        texto = str(cuerpo.get("texto", "")).strip()
        if not telefono or not texto:
            return JSONResponse({"error": "falta el telefono o el texto"}, status_code=400)
        with lock:
            outcome = orch.deliver_customer_reply(telefono, texto)
        if outcome is None:
            return JSONResponse(
                {"error": "ningun pedido esta esperando a ese numero"}, status_code=404
            )
        return JSONResponse({"estado": outcome.status, "dropi": outcome.dropi_order_id})

    @router.post("/panel/decidir")
    def decidir(
        nm_panel: str | None = Cookie(default=None),
        cuerpo: dict[str, Any] = Body(...),
    ):
        """Responde un escalamiento. ESA decision si es de la persona."""
        if not autorizado(nm_panel):
            return _no_autorizado()
        thread_id = str(cuerpo.get("thread_id", "")).strip()
        respuesta = str(cuerpo.get("respuesta", "")).strip()
        if not thread_id or not respuesta:
            return JSONResponse({"error": "falta el pedido o la respuesta"}, status_code=400)
        try:
            with lock:
                outcome = orch.resolve_human(thread_id, respuesta)
        except KeyError:
            return JSONResponse({"error": "no encuentro ese pedido"}, status_code=404)
        return JSONResponse({"estado": outcome.status, "dropi": outcome.dropi_order_id})

    return router


# ---------------------------------------------------------------------------
# Paginas
# ---------------------------------------------------------------------------
APAGADO = """<!doctype html><meta charset="utf-8">
<title>Panel apagado</title>
<body style="font-family:system-ui;padding:2rem;max-width:34rem;margin:auto">
<h2>El panel esta apagado</h2>
<p>No hay clave configurada, y sin clave este panel quedaria abierto a
cualquiera que adivine la direccion: aqui se ven telefonos y direcciones de
clientes.</p>
<p>Para encenderlo, en el computador donde corre el servidor:</p>
<pre style="background:#eee;padding:1rem;border-radius:8px">python main.py --clave-panel</pre>
</body>"""

ENTRAR = """<!doctype html><meta charset="utf-8">
<title>Novamarket</title>
<body style="font-family:system-ui;padding:2rem;max-width:34rem;margin:auto">
<h2>Clave incorrecta</h2>
<p>Abre el panel con el enlace completo que te dio
<code>python main.py --clave-panel</code>.</p>
</body>"""

PAGINA = """<!doctype html>
<html lang="es"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0f1115">
<title>Novamarket</title>
<style>
  :root{
    --fondo:#0f1115; --tarjeta:#181b22; --borde:#272b35;
    --texto:#e7e9ee; --tenue:#9aa1b1;
    --rojo:#ff6b6b; --ambar:#ffc154; --verde:#4ade80; --azul:#60a5fa;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--fondo);color:var(--texto);
       font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
       padding:0 0 3rem;-webkit-text-size-adjust:100%}
  header{position:sticky;top:0;z-index:5;background:var(--fondo);
         border-bottom:1px solid var(--borde);padding:.9rem 1rem;
         display:flex;align-items:center;gap:.6rem}
  header h1{font-size:1.05rem;margin:0;letter-spacing:.02em}
  .punto{width:9px;height:9px;border-radius:50%;background:var(--verde);
         box-shadow:0 0 0 3px rgba(74,222,128,.15)}
  .envivo{margin-left:auto;font-size:.75rem;color:var(--tenue)}
  main{padding:1rem;max-width:44rem;margin:auto}
  h2{font-size:.78rem;text-transform:uppercase;letter-spacing:.09em;
     color:var(--tenue);margin:1.6rem 0 .7rem;font-weight:600}
  h2:first-child{margin-top:.4rem}
  .tarjeta{background:var(--tarjeta);border:1px solid var(--borde);
           border-radius:14px;padding:1rem;margin-bottom:.8rem}
  .tarjeta.urge{border-left:3px solid var(--rojo)}
  .tarjeta.espera{border-left:3px solid var(--ambar)}
  .cab{display:flex;align-items:baseline;gap:.5rem;flex-wrap:wrap;
       margin-bottom:.5rem}
  .nombre{font-weight:600}
  .meta{color:var(--tenue);font-size:.83rem}
  .pedido{margin-left:auto;color:var(--tenue);font-size:.75rem;
          font-variant-numeric:tabular-nums}
  .pregunta{margin:.5rem 0 .8rem}
  .comparar{background:#12151b;border:1px solid var(--borde);
            border-radius:10px;padding:.7rem;margin:.6rem 0;font-size:.86rem}
  .comparar div{display:flex;gap:.5rem;padding:.15rem 0}
  .comparar span:first-child{color:var(--tenue);min-width:6.5rem;flex:none}
  .msg{background:#12151b;border:1px solid var(--borde);border-radius:10px;
       padding:.75rem;white-space:pre-wrap;font-size:.87rem;margin:.6rem 0}
  .fila{display:flex;gap:.5rem;flex-wrap:wrap;margin-top:.7rem}
  button,.boton{font:inherit;font-weight:600;border:0;border-radius:10px;
                padding:.7rem 1rem;cursor:pointer;text-decoration:none;
                display:inline-flex;align-items:center;gap:.4rem;
                min-height:44px}
  .ok{background:var(--verde);color:#06240f}
  .no{background:#2a2f3a;color:var(--texto)}
  .wa{background:#25d366;color:#04270f}
  input[type=text]{flex:1;min-width:11rem;font:inherit;padding:.7rem;
       border-radius:10px;border:1px solid var(--borde);
       background:#12151b;color:var(--texto);min-height:44px}
  .pista{color:var(--tenue);font-size:.78rem;margin-top:.5rem}
  .vacio{color:var(--tenue);padding:1.2rem;text-align:center;
         border:1px dashed var(--borde);border-radius:14px}
  table{width:100%;border-collapse:collapse;font-size:.85rem}
  td{padding:.55rem .4rem;border-bottom:1px solid var(--borde);
     vertical-align:top}
  td:first-child{color:var(--tenue);font-variant-numeric:tabular-nums;
                 white-space:nowrap}
  .et{font-size:.72rem;padding:.15rem .5rem;border-radius:999px;
      white-space:nowrap;font-weight:600}
  .et.verde{background:rgba(74,222,128,.15);color:var(--verde)}
  .et.rojo{background:rgba(255,107,107,.15);color:var(--rojo)}
  .et.ambar{background:rgba(255,193,84,.15);color:var(--ambar)}
  .et.azul{background:rgba(96,165,250,.15);color:var(--azul)}
  .aviso{background:rgba(255,107,107,.12);border:1px solid var(--rojo);
         color:var(--rojo);border-radius:10px;padding:.6rem;margin:.6rem 0;
         font-size:.85rem}
  /* Bitacora en vivo */
  .paso{display:flex;gap:.55rem;padding:.42rem 0;
        border-bottom:1px solid rgba(39,43,53,.6);font-size:.84rem;
        align-items:baseline}
  .paso:last-child{border-bottom:0}
  .hora{color:var(--tenue);font-size:.72rem;flex:none;width:4.2rem;
        font-variant-numeric:tabular-nums}
  .quien{flex:none;width:6.4rem;font-weight:600;font-size:.74rem;
         letter-spacing:.04em}
  .que{flex:1;min-width:0;overflow-wrap:anywhere}
  .GERENTE{color:#e879f9} .VERIFICACION{color:#67e8f9}
  .CONCIERGE{color:var(--verde)} .LOGISTICA{color:var(--ambar)}
  .HUMANO{color:var(--rojo)}
  tr.tocable{cursor:pointer}
  tr.tocable:active{background:#12151b}
  .flecha{color:var(--tenue);font-size:.75rem}
  .recorrido{background:#12151b;border:1px solid var(--borde);
             border-radius:10px;padding:.6rem .8rem;margin:.2rem 0 .8rem}
  /* De que pedido es cada linea: con dos pedidos a la vez, sin esto la
     bitacora es una lista de frases sueltas. */
  .dequien{color:var(--tenue);font-size:.72rem;
           font-variant-numeric:tabular-nums}
  .recorrido .dequien{display:none}   /* ahi ya se sabe de cual es */
</style>
</head><body>
<header>
  <span class="punto" id="punto"></span>
  <h1>Novamarket</h1>
  <span class="envivo" id="envivo">conectando...</span>
</header>
<main id="app"><p class="vacio">Cargando...</p></main>

<script>
const app = document.getElementById("app");
const envivo = document.getElementById("envivo");
const punto = document.getElementById("punto");
let refresco = 15000;
let ultimoNecesita = 0;

function esc(t){
  return String(t == null ? "" : t).replace(/[&<>"']/g, c => (
    {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

function etiqueta(estado){
  const m = {ENVIADO_A_DROPI:"verde", CERRADO:"verde", DETENIDO:"rojo",
             ESPERANDO_HUMANO:"rojo", ESPERANDO_CLIENTE:"ambar"};
  return '<span class="et ' + (m[estado] || "azul") + '">' + esc(estado) + "</span>";
}

function tarjetaDecision(d){
  const botones = d.opciones.map(o =>
    '<button class="' + (o === "aprobar" || o === "reintentar" ? "ok" : "no") +
    '" onclick="decidir(this,\\'' + esc(d.thread_id) + '\\',\\'' + esc(o) + '\\')">' +
    esc(o) + "</button>").join("");
  let comparar = "";
  if (d.direccion_cliente || d.direccion_google) {
    comparar =
      '<div class="comparar">' +
      '<div><span>El cliente escribio</span><span>' + esc(d.direccion_cliente) + "</span></div>" +
      '<div><span>Google entendio</span><span>' + esc(d.direccion_google) + "</span></div>" +
      (d.precision ? '<div><span>Precision</span><span>' + esc(d.precision) + "</span></div>" : "") +
      "</div>";
  }
  return '<div class="tarjeta urge">' +
    '<div class="cab"><span class="nombre">' + esc(d.cliente) + "</span>" +
    '<span class="meta">' + esc(d.ciudad) + " - $" + esc(d.total) + " " + esc(d.moneda) + "</span>" +
    '<span class="pedido">' + esc(d.order_id) + "</span></div>" +
    '<div class="pregunta">' + esc(d.pregunta) + "</div>" + comparar +
    '<div class="fila">' + botones + "</div></div>";
}

function tarjetaEspera(e){
  const wa = e.wa
    ? '<a class="boton wa" href="' + esc(e.wa) + '" target="_blank" rel="noopener">Abrir en WhatsApp</a>'
    : "";
  return '<div class="tarjeta espera">' +
    '<div class="cab"><span class="nombre">' + esc(e.cliente) + "</span>" +
    '<span class="meta">' + esc(e.telefono) + " - intento " + esc(e.intento) + "</span>" +
    '<span class="pedido">' + esc(e.order_id) + "</span></div>" +
    '<div class="msg">' + esc(e.mensaje) + "</div>" +
    '<div class="fila">' + wa +
    '<button class="no" onclick="copiar(this,\\'' + esc(e.order_id) + '\\')">Copiar</button>' +
    "</div>" +
    '<div class="fila">' +
    '<input type="text" id="r-' + esc(e.order_id) + '" placeholder="Que respondio el cliente?">' +
    '<button class="ok" onclick="responder(this,\\'' + esc(e.telefono) +
    '\\',\\'' + esc(e.order_id) + '\\')">Registrar</button></div>' +
    '<div class="pista">Escribe lo que contesto, tal cual. Lo clasifica el ' +
    "Concierge, no el boton: asi un si tiene que venir del cliente." +
    (e.vence ? " Vence " + esc(e.vence) + "." : "") + "</div></div>";
}

// El refresco reescribe la pagina entera. Sin esto, a quien este escribiendo
// la respuesta del cliente se le borra el texto cada 15 segundos, y el panel
// se vuelve inusable justo en el momento en que se usa.
function guardarEscrito(){
  const escrito = {};
  document.querySelectorAll("input[type=text]").forEach(i => {
    if (i.value) escrito[i.id] = i.value;
  });
  const activo = document.activeElement;
  return {
    escrito,
    foco: activo && activo.tagName === "INPUT" ? activo.id : null,
    cursor: activo && activo.tagName === "INPUT" ? activo.selectionStart : 0,
  };
}

function restaurarEscrito(memoria){
  for (const [id, valor] of Object.entries(memoria.escrito)) {
    const campo = document.getElementById(id);
    if (campo) campo.value = valor;
  }
  if (memoria.foco) {
    const campo = document.getElementById(memoria.foco);
    if (campo) {
      campo.focus();
      try { campo.setSelectionRange(memoria.cursor, memoria.cursor); } catch (e) {}
    }
  }
}

function pintar(d){
  refresco = (d.refresco || 15) * 1000;
  const necesita = d.decisiones.length;
  if (necesita > ultimoNecesita && "Notification" in window
      && Notification.permission === "granted") {
    new Notification("Novamarket", {body: necesita + " pedido(s) necesitan tu decision"});
  }
  ultimoNecesita = necesita;

  let html = "<h2>Necesitan tu decision</h2>";
  html += d.decisiones.length
    ? d.decisiones.map(tarjetaDecision).join("")
    : '<div class="vacio">Nada pendiente de tu parte.</div>';

  html += "<h2>Esperando al cliente</h2>";
  html += d.esperando.length
    ? d.esperando.map(tarjetaEspera).join("")
    : '<div class="vacio">Ningun pedido esperando respuesta.</div>';

  html += "<h2>Lo que estan haciendo los agentes</h2>";
  html += d.bitacora && d.bitacora.length
    ? '<div class="tarjeta">' + d.bitacora.map(p =>
        '<div class="paso"><span class="hora">' + esc(p.hora) + "</span>" +
        '<span class="quien ' + esc(p.agente) + '">' + esc(p.agente) + "</span>" +
        '<span class="que"><span class="dequien">' + esc(p.order_id) + "</span> " +
        esc(p.detalle) + "</span></div>").join("") + "</div>"
    : '<div class="vacio">Los agentes no han movido nada todavia.</div>';

  html += "<h2>Ultimos pedidos</h2>";
  html += d.recientes.length
    ? "<table>" + d.recientes.map(r =>
        '<tr class="tocable" onclick="verRecorrido(this,\\'' + esc(r.order_id) + '\\')">' +
        "<td>" + esc(r.entro) + "</td><td>" + esc(r.order_id) + "</td><td>" +
        etiqueta(r.estado) + '</td><td class="flecha">' + esc(r.pasos || 0) +
        " pasos &rsaquo;</td></tr>" +
        '<tr id="rec-' + esc(r.order_id) + '" hidden><td colspan="4"></td></tr>'
      ).join("") + "</table>"
    : '<div class="vacio">Todavia no ha entrado ningun pedido.</div>';

  const simulados = Object.entries(d.integraciones)
    .filter(([, vivo]) => !vivo).map(([n]) => n);
  if (simulados.length) {
    html += '<div class="pista" style="margin-top:1.2rem">Simulado: ' +
            esc(simulados.join(", ")) + ". Nada de eso sale al mundo real todavia.</div>";
  }
  const memoria = guardarEscrito();
  app.innerHTML = html;
  restaurarEscrito(memoria);
  // El refresco reescribe la tabla, asi que un recorrido abierto se cerraria
  // solo cada quince segundos justo mientras alguien lo esta leyendo.
  for (const id of [...abiertos]) {
    abiertos.delete(id);          // verRecorrido lo vuelve a anadir al abrir
    verRecorrido(null, id);
  }
}

async function cargar(){
  try {
    const r = await fetch("/panel/datos", {cache: "no-store"});
    if (!r.ok) throw new Error("HTTP " + r.status);
    pintar(await r.json());
    punto.style.background = "var(--verde)";
    envivo.textContent = "al dia " + new Date().toLocaleTimeString("es-CO",
      {hour: "2-digit", minute: "2-digit"});
  } catch (e) {
    punto.style.background = "var(--rojo)";
    envivo.textContent = "sin conexion";
  }
  setTimeout(cargar, refresco);
}

async function enviar(boton, url, cuerpo, etiquetaOcupado){
  const original = boton.textContent;
  boton.disabled = true;
  boton.textContent = etiquetaOcupado;
  try {
    const r = await fetch(url, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(cuerpo),
    });
    const datos = await r.json();
    if (!r.ok) throw new Error(datos.error || "fallo");
    await cargar();
  } catch (e) {
    boton.disabled = false;
    boton.textContent = original;
    const aviso = document.createElement("div");
    aviso.className = "aviso";
    aviso.textContent = e.message;
    boton.closest(".tarjeta").appendChild(aviso);
  }
}

function decidir(boton, thread_id, respuesta){
  enviar(boton, "/panel/decidir", {thread_id, respuesta}, "...");
}

function responder(boton, telefono, order_id){
  const campo = document.getElementById("r-" + order_id);
  const texto = campo.value.trim();
  if (!texto) { campo.focus(); return; }
  enviar(boton, "/panel/responder", {telefono, texto}, "...");
}

// El recorrido completo de un pedido, bajo su fila. Se pide aparte y solo al
// tocarlo: traerlo de todos en cada refresco serian decenas de kilobytes cada
// quince segundos, y desde el celular eso se nota.
const abiertos = new Set();

async function verRecorrido(fila, order_id){
  const destino = document.getElementById("rec-" + order_id);
  if (!destino) return;
  if (!destino.hidden) { destino.hidden = true; abiertos.delete(order_id); return; }

  abiertos.add(order_id);
  const celda = destino.querySelector("td");
  celda.innerHTML = '<div class="recorrido">Cargando...</div>';
  destino.hidden = false;
  try {
    const r = await fetch("/panel/pedido?id=" + encodeURIComponent(order_id),
                          {cache: "no-store"});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || "fallo");
    const pasos = d.pasos.map(p =>
      '<div class="paso"><span class="hora">' + esc(p.hora) + "</span>" +
      '<span class="quien ' + esc(p.agente) + '">' + esc(p.agente) + "</span>" +
      '<span class="que">' + esc(p.detalle) + "</span></div>").join("");
    celda.innerHTML = '<div class="recorrido">' +
      (pasos || "Sin movimientos todavia.") +
      (d.dropi ? '<div class="pista">Orden en Dropi: ' + esc(d.dropi) + "</div>" : "") +
      "</div>";
  } catch (e) {
    celda.innerHTML = '<div class="aviso">' + esc(e.message) + "</div>";
  }
}

function copiar(boton, order_id){
  const msg = boton.closest(".tarjeta").querySelector(".msg").textContent;
  navigator.clipboard.writeText(msg).then(() => {
    const antes = boton.textContent;
    boton.textContent = "Copiado";
    setTimeout(() => boton.textContent = antes, 1500);
  });
}

if ("Notification" in window && Notification.permission === "default") {
  document.body.addEventListener("click", () => Notification.requestPermission(), {once: true});
}
cargar();
</script>
</body></html>"""

# La marca es configuracion (settings.nombre_comercial), no algo escrito a mano
# en el HTML: se sustituye al importar para que el panel cambie de nombre con
# el .env, igual que el resto del sistema.
ENTRAR = ENTRAR.replace("Novamarket", settings.nombre_comercial)
PAGINA = PAGINA.replace("Novamarket", settings.nombre_comercial)
