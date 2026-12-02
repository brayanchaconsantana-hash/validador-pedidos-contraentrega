"""Configuracion central y reglas de negocio de Novamarket.

Todo umbral que decida si un pedido avanza o se detiene vive AQUI, nunca
disperso en los agentes. Asi la politica de "Cero Ventas Ficticias" es
auditable en un solo archivo.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _env_bool(key: str, default: bool) -> bool:
    return os.getenv(key, str(default)).strip().lower() in {"1", "true", "yes", "si", "sí"}


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, default))
    except (TypeError, ValueError):
        return default


def _env_float(key: str, default: float) -> float:
    """Igual que `_env_int`, para los umbrales de dinero.

    Un valor ilegible cae al de por defecto en vez de reventar: un `.env` mal
    escrito no puede dejar el sistema sin arrancar.
    """
    try:
        return float(os.getenv(key, default))
    except (TypeError, ValueError):
        return default


def _env_json_map(key: str) -> dict[str, int | tuple[int, int]]:
    """Lee el puente SKU -> producto de Dropi desde una variable JSON del `.env`.

    Cada SKU admite dos formas, porque hay dos cosas distintas que vender:

        "CIN-CRP-01": 1847013        una unidad del producto 1847013
        "VEL-SAN-02": [1444045, 2]   DOS unidades del producto 1444045

    La segunda forma existe por los combos. Shopify cuenta un combo como UNA
    linea de pedido, pero a la casa del cliente tienen que llegar dos cajas:
    sin el multiplicador se despacharia la mitad de lo que compro.

    A diferencia de `_env_int`, un JSON roto NO cae a un valor por defecto
    silencioso: devuelve el mapa vacio, y quien lo consulte escalara por
    "SKU no mapeado". Es preferible un pedido detenido a uno despachado con
    el producto equivocado.
    """
    import json

    crudo = os.getenv(key, "").strip()
    if not crudo:
        return {}
    try:
        datos = json.loads(crudo)
        mapa: dict[str, int | tuple[int, int]] = {}
        for k, v in dict(datos).items():
            if isinstance(v, (list, tuple)):
                dropi_id, unidades = v
                if int(unidades) < 1:
                    # Un combo de cero unidades es un error de dedo, no una
                    # instruccion: se descarta el mapa entero antes que
                    # despachar un pedido vacio.
                    raise ValueError("unidades por debajo de 1")
                mapa[str(k)] = (int(dropi_id), int(unidades))
            else:
                mapa[str(k)] = int(v)
        return mapa
    except (TypeError, ValueError):
        return {}


@dataclass(frozen=True)
class Settings:
    # --- Que integraciones estan conectadas de verdad ----------------------
    # Lista blanca en NOVAMARKET_LIVE. Lo que no este aqui usa mocks.
    # Cerrado por defecto y a proposito: para que una integracion toque el
    # mundo real hay que nombrarla explicitamente. Un despliegue mal
    # configurado se queda mockeado, no mandando WhatsApps a clientes reales.
    #
    #   NOVAMARKET_LIVE=maps            -> solo geocodificacion real
    #   NOVAMARKET_LIVE=maps,dropi      -> ...y ordenes reales en Dropi
    #
    # Integraciones: maps, whatsapp, dropi, shopify_write
    live_integrations: frozenset[str] = field(
        default_factory=lambda: frozenset(
            part.strip().lower()
            for part in os.getenv("NOVAMARKET_LIVE", "").split(",")
            if part.strip()
        )
    )

    google_maps_api_key: str = field(
        default_factory=lambda: os.getenv("GOOGLE_MAPS_API_KEY", "")
    )

    # --- Lectura de pedidos desde Shopify (red de seguridad) ---------------
    # Permite recuperar pedidos que nunca entraron por webhook: servidor
    # caido, PC apagado, o Shopify que agoto sus reintentos y lo desactivo.
    shopify_store_domain: str = field(
        default_factory=lambda: os.getenv("SHOPIFY_STORE_DOMAIN", "")
    )
    shopify_admin_token: str = field(
        default_factory=lambda: os.getenv("SHOPIFY_ADMIN_TOKEN", "")
    )
    # Shopify publica una version nueva cada trimestre. Si la API responde que
    # la version no existe o esta retirada, se cambia aqui sin tocar codigo.
    shopify_api_version: str = field(
        default_factory=lambda: os.getenv("SHOPIFY_API_VERSION", "2026-07")
    )

    # No se le escribe a un cliente por un pedido viejo: no se acuerda, y un
    # WhatsApp sobre una compra de hace meses parece una estafa.
    backfill_max_age_days: int = field(
        default_factory=lambda: _env_int("NOVAMARKET_BACKFILL_DIAS", 7)
    )

    # --- Persistencia ------------------------------------------------------
    # Un pedido pausado esperando al cliente puede tardar horas. El estado NO
    # puede vivir en RAM: si el proceso se reinicia, el pedido se pierde.
    # Para produccion multi-instancia, cambiar por PostgresSaver (ver README).
    db_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("NOVAMARKET_DB", str(PROJECT_ROOT / "novamarket.sqlite"))
        )
    )

    # --- Escritura de vuelta a Shopify -------------------------------------
    # Etiquetar y anotar el pedido es reversible y se hace siempre. Cancelarlo
    # NO lo es: puede disparar reembolsos y reposicion de inventario. Por eso
    # es opt-in, y por defecto la cancelacion la decide una persona.
    cancel_halted_orders: bool = field(
        default_factory=lambda: _env_bool("NOVAMARKET_CANCELAR_DETENIDOS", False)
    )

    # Cada cuanto el servidor vence las esperas cumplidas. 0 lo desactiva.
    sweep_interval_seconds: int = field(
        default_factory=lambda: _env_int("NOVAMARKET_SWEEP_INTERVAL", 300)
    )

    # --- WhatsApp Cloud API (NOVAMARKET_LIVE=whatsapp) ---------------------
    # Con el numero de PRUEBA que Meta da al crear la app no hace falta
    # verificar el negocio: se puede escribir a unos pocos numeros que
    # registres. Eso alcanza para ver el sistema funcionando de verdad.
    # La verificacion solo hace falta para usar TU numero y escribirle a
    # clientes reales.
    whatsapp_token: str = field(default_factory=lambda: os.getenv("WHATSAPP_TOKEN", ""))
    whatsapp_phone_number_id: str = field(
        default_factory=lambda: os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    )
    whatsapp_api_version: str = field(
        default_factory=lambda: os.getenv("WHATSAPP_API_VERSION", "v21.0")
    )
    # Nombre de la plantilla aprobada. Vacio = texto libre, que solo funciona
    # dentro de la ventana de 24h que abre el cliente al responder.
    whatsapp_template: str = field(default_factory=lambda: os.getenv("WHATSAPP_TEMPLATE", ""))
    whatsapp_template_language: str = field(
        default_factory=lambda: os.getenv("WHATSAPP_TEMPLATE_IDIOMA", "es")
    )

    # --- Dropi por MCP (NOVAMARKET_LIVE=dropi) -----------------------------
    # El despacho real NO pasa por la API REST de Dropi: esa exige que la IP
    # de esta maquina este en su lista blanca, y nunca la autorizaron. El
    # servidor MCP autentica por token, no por IP, asi que no depende de que
    # nadie apruebe nada.
    #
    # Las dos se llenan solas corriendo:  python main.py --autorizar-dropi
    #
    # El refresh token ES la credencial: quien lo tenga opera la cuenta de
    # Dropi. Vive en el .env (que esta en .gitignore) y no se imprime nunca.
    dropi_mcp_client_id: str = field(
        default_factory=lambda: os.getenv("DROPI_MCP_CLIENT_ID", "")
    )
    dropi_mcp_refresh_token: str = field(
        default_factory=lambda: os.getenv("DROPI_MCP_REFRESH_TOKEN", "")
    )

    # Puente entre el SKU de Shopify y el id del producto en Dropi. Es un
    # dato de negocio, no una constante: cambia cada vez que se cambia de
    # proveedor. Formato JSON en el .env, por ejemplo:
    #
    #   DROPI_SKU_MAP={"CIN-CRP-01": 1847013, "VEL-SAN-02": [1444045, 2]}
    #
    # El numero solo despacha una unidad; la pareja [id, unidades] despacha
    # varias, que es como se arman los combos.
    #
    # Un SKU que no este aqui hace que el pedido escale a una persona, no que
    # se despache algo parecido.
    dropi_sku_map: dict[str, int | tuple[int, int]] = field(
        default_factory=lambda: _env_json_map("DROPI_SKU_MAP")
    )

    # --- Reintentos ante fallos pasajeros ----------------------------------
    # Un parpadeo de red no deberia despertar a nadie. Solo se reintenta lo
    # que se puede curar solo (timeouts, 5xx, limites de cuota).
    #
    # CUIDADO al subirlos: Shopify corta el webhook a los 5 segundos. Con 3
    # intentos y base 0.5s el peor caso agrega 1.5s, que cabe de sobra.
    api_max_attempts: int = field(default_factory=lambda: _env_int("NOVAMARKET_REINTENTOS", 3))
    api_retry_base_seconds: float = field(
        default_factory=lambda: float(os.getenv("NOVAMARKET_REINTENTO_BASE", "0.5"))
    )

    # --- Webhooks entrantes ------------------------------------------------
    # Secretos de firma. Si faltan, el endpoint correspondiente responde 503:
    # falla cerrado. Un secreto ausente NUNCA significa "acepta todo".
    shopify_webhook_secret: str = field(
        default_factory=lambda: os.getenv("SHOPIFY_WEBHOOK_SECRET", "")
    )
    whatsapp_app_secret: str = field(
        default_factory=lambda: os.getenv("WHATSAPP_APP_SECRET", "")
    )
    # Token del handshake GET que Meta hace al registrar el webhook.
    whatsapp_verify_token: str = field(
        default_factory=lambda: os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    )
    # --- Panel de control ---------------------------------------------------
    # Clave para abrir el panel. Se sirve por el mismo tunel publico que los
    # webhooks, asi que sin clave quedaria a la vista de cualquiera que
    # adivine la direccion: nombres, telefonos y direcciones de clientes.
    #
    # Vacia = panel APAGADO. Falla cerrado, igual que los webhooks: una clave
    # ausente nunca significa "entra quien sea".
    panel_token: str = field(default_factory=lambda: os.getenv("NOVAMARKET_PANEL_TOKEN", ""))

    # Cada cuantos segundos se refresca solo el panel.
    panel_refresh_seconds: int = field(
        default_factory=lambda: _env_int("NOVAMARKET_PANEL_REFRESH", 15)
    )

    # Avisar en el escritorio cuando un pedido necesite a una persona.
    desktop_alerts: bool = field(
        default_factory=lambda: _env_bool("NOVAMARKET_AVISOS", True)
    )

    # --- Marca ---------------------------------------------------------------
    # El nombre con el que el negocio se presenta al cliente: en el WhatsApp
    # de confirmacion y en la nota que lee el domiciliario en Dropi.
    #
    # Vive aqui y no escrito dentro de los mensajes porque ya cambio una vez
    # (Novamarket -> Veltrovo, al matricularse en la Camara de Comercio) y
    # puede volver a cambiar. Un nombre repetido por el codigo se olvida en
    # algun rincon, y el cliente acaba recibiendo dos marcas distintas.
    #
    # NO es el nombre del paquete de Python: ese se queda como esta, es
    # interno y renombrarlo no le sirve a nadie.
    nombre_comercial: str = field(
        default_factory=lambda: os.getenv("NOVAMARKET_MARCA", "Veltrovo")
    )

    # --- Agente de publicidad -----------------------------------------------
    # LO QUE DECIDE QUE ANUNCIO SE APAGA. Si estos numeros estan mal, el
    # Guardian decide mal, asi que viven aqui a la vista y no enterrados en el
    # codigo que los usa.
    #
    # El margen es lo que queda de una venta ENTREGADA: precio menos producto
    # menos flete. Es el TECHO de lo que se puede pagar por conseguirla, NO
    # una ganancia con la publicidad ya descontada. Restarle tambien la
    # publicidad la contaria dos veces y apagaria anuncios que si servian.
    #
    # Crispetera Cinemita, cifras de Brayan del 7/9/2026:
    #   129.900 precio - 50.000 producto - 20.000 flete = 59.900
    #
    # PENDIENTE: no incluye lo que cobra Dropi por una entrega rechazada. Con
    # ese dato el techo baja, asi que hoy es optimista.
    ads_margen_por_venta: float = field(
        default_factory=lambda: _env_float("NOVAMARKET_ADS_MARGEN", 59_900.0)
    )

    # Cuanto puede gastar un conjunto de anuncios sin UNA sola venta
    # confirmada antes de apagarse. Dos margenes: si ya se gasto lo que
    # dejarian dos ventas y no llego ninguna, no va a llegar.
    ads_tope_sin_venta: float = field(
        default_factory=lambda: _env_float("NOVAMARKET_ADS_TOPE_SIN_VENTA", 119_800.0)
    )

    # No se juzga antes de esto.
    ads_dias_minimos: int = field(
        default_factory=lambda: _env_int("NOVAMARKET_ADS_DIAS_MINIMOS", 2)
    )
    ads_gasto_minimo: float = field(
        default_factory=lambda: _env_float("NOVAMARKET_ADS_GASTO_MINIMO", 50_000.0)
    )

    # Fraccion del margen a partir de la cual se pide una mirada humana.
    ads_umbral_revisar: float = field(
        default_factory=lambda: _env_float("NOVAMARKET_ADS_UMBRAL_REVISAR", 0.7)
    )

    # Cuenta de anuncios y pixel. Vacios = el agente no habla con Meta, igual
    # que el resto de integraciones.
    ads_cuenta_id: str = field(default_factory=lambda: os.getenv("META_AD_ACCOUNT_ID", ""))
    ads_pixel_id: str = field(default_factory=lambda: os.getenv("META_PIXEL_ID", ""))

    # Zona horaria para MOSTRAR fechas. Internamente todo se guarda en UTC,
    # que es lo correcto para comparar; esto es solo para que quien lea la
    # bandeja vea la hora de su reloj y no la de Greenwich.
    timezone_name: str = field(
        default_factory=lambda: os.getenv("NOVAMARKET_TZ", "America/Bogota")
    )

    # Indicativo que se asume para numeros locales de 10 digitos.
    default_country_code: str = field(
        default_factory=lambda: os.getenv("NOVAMARKET_COUNTRY_CODE", "57")
    )

    # --- Agente de Verificacion (Google Maps Geocoding) --------------------
    # location_type que consideramos "ubicacion real y precisa".
    # ROOFTOP           -> el geocoder ubico el inmueble exacto.
    # RANGE_INTERPOLATED-> interpolado entre dos puntos de la via (aceptable).
    # GEOMETRIC_CENTER  -> centro de una via o poligono   -> NO es una casa.
    # APPROXIMATE       -> centroide de un barrio/ciudad  -> NO es una casa.
    accepted_location_types: tuple[str, ...] = ("ROOFTOP", "RANGE_INTERPOLATED")

    # Que hacer cuando Google marca `partial_match` habiendo resuelto con
    # precision suficiente y en la ciudad correcta.
    #
    # Medido contra 29 direcciones colombianas reales: esa bandera provoco 9
    # de 16 rechazos y no atrapo NINGUNO de los 5 casos de control que debian
    # fallar (esos los rechazo la precision). En Bucaramanga la dispara el
    # complemento ("Barrio Cabecera", "frente al parque"); en Bogota aparecio
    # tambien en direcciones desnudas. No hay evidencia para decidir sola.
    #
    #   revisar (por defecto) -> escala a una persona. No mata ventas buenas
    #                            y no despacha nada sin revision humana.
    #   detener               -> corta el pedido, como antes.
    #   aceptar               -> ignora la bandera si lo demas esta bien.
    #
    # Cuando haya 50 pedidos reales revisados, esto se decide con datos.
    partial_match_policy: str = field(
        default_factory=lambda: os.getenv("NOVAMARKET_PARTIAL_MATCH", "revisar").strip().lower()
    )

    # La ciudad declarada en Shopify debe coincidir con la que devuelve Google.
    require_city_match: bool = True
    allowed_countries: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            c.strip().upper()
            for c in os.getenv("NOVAMARKET_ALLOWED_COUNTRIES", "CO").split(",")
            if c.strip()
        )
    )

    # --- Agente Concierge (WhatsApp) ---------------------------------------
    # Cuantos mensajes se envian antes de escalar. Nunca se interpreta una
    # ambiguedad ni un silencio como un "Si".
    max_confirm_attempts: int = field(
        default_factory=lambda: _env_int("NOVAMARKET_MAX_CONFIRM_ATTEMPTS", 2)
    )

    # Cuanto se espera la respuesta del cliente antes de darla por perdida.
    # 24h no es un numero arbitrario: es la ventana de sesion de la WhatsApp
    # Cloud API. Pasada esa ventana ya no se puede responder con texto libre,
    # solo con una plantilla aprobada por Meta.
    customer_reply_timeout_hours: int = field(
        default_factory=lambda: _env_int("NOVAMARKET_REPLY_TIMEOUT_HOURS", 24)
    )

    # --- Datos obligatorios del pedido -------------------------------------
    # Si falta alguno, el Gerente detiene y pregunta (Human-in-the-Loop).
    required_order_fields: tuple[str, ...] = (
        "order_id",
        "customer_name",
        "phone",
        "address",
        "city",
        "country_code",
        "line_items",
        "total",
    )


    def is_live(self, integration: str) -> bool:
        """True si esa integracion habla con el mundo real."""
        return integration.lower() in self.live_integrations


#: Todas las integraciones que pueden conectarse, para reportarlas en /health.
INTEGRATIONS = ("maps", "shopify_read", "whatsapp", "dropi", "shopify_write")

settings = Settings()
