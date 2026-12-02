"""Adaptador de Dropi.

Fase 1: `create_order` responde desde `mocks/dropi.py`.
Fase 3: pasa a ser un POST autenticado contra `DROPI_API_URL`.

ATENCION: los nombres de campo de `build_payload` estan modelados sobre la
forma tipica del endpoint de creacion de ordenes de Dropi, pero DEBEN
verificarse contra la documentacion oficial de la cuenta antes de produccion.
No se inventa ningun valor: lo que no se puede resolver (por ejemplo un
`city_id` desconocido) hace que el agente escale a un humano.
"""

from __future__ import annotations

from typing import Any

from ..config import settings
from ..mocks.dropi import MOCK_CITY_IDS, mock_create_order
from ..utils import slug_city
from . import shopify
from .base import ExternalApiError

SERVICE = "Dropi"


def resolve_city_id(city: str) -> int | None:
    """Traduce el nombre de ciudad al `city_id` de Dropi.

    Devuelve `None` si la ciudad no esta en el catalogo. El llamador debe
    escalar a un humano, nunca elegir una ciudad "parecida".
    """
    return MOCK_CITY_IDS.get(slug_city(city))


def build_payload(
    order: dict[str, Any],
    geo: dict[str, Any],
    contact: dict[str, Any],
    city_id: int,
) -> dict[str, Any]:
    """Transcribe el pedido de Shopify al formato de Dropi."""
    products = [
        {
            "sku": item.get("sku"),
            "name": item.get("title"),
            "variation_id": item.get("variant_id"),
            "quantity": int(item.get("quantity", 1)),
            "price": float(item.get("price", 0) or 0),
        }
        for item in order.get("line_items", [])
    ]

    return {
        # --- Destinatario -------------------------------------------------
        "name": order.get("first_name", ""),
        "surname": order.get("last_name", ""),
        "phone": order.get("phone", ""),
        # La direccion que escribio el cliente, completa. NO la normalizada
        # por Google: sirve para verificar, pero puede recortarla. Con datos
        # reales se la vio convertir "Calle 36 # 27-14" en "Cl 36 #27", sin el
        # numero de la casa. El domiciliario necesita el original.
        "dir": shopify.delivery_address_line(order),
        "city_id": city_id,
        # El nombre de la ciudad va ademas del id porque el MCP de Dropi pide
        # nombre, no id. Se prefiere la que verifico Google: si el cliente
        # escribio mal la ciudad, el id salio del catalogo pero el texto no.
        "city": (geo.get("verified_city") or order.get("city", "")).strip(),
        "state": order.get("province", ""),
        "zip_code": order.get("zip", ""),
        # --- Pedido -------------------------------------------------------
        "type": "WITH COLLECTION",  # contra entrega
        "total_order": float(order.get("total", 0) or 0),
        "currency": order.get("currency", "COP"),
        "products": products,
        # --- Trazabilidad anti-fraude -------------------------------------
        "shopify_reference": order.get("order_id", ""),
        # Las coordenadas y la version de Google van en las notas: le sirven
        # al domiciliario para ubicarse sin reemplazar la direccion escrita.
        "notes": (
            "{marca} | Verificada por Google Maps: \"{normalizada}\" "
            "(lat {lat}, lng {lng}, precision {acc}, place_id {pid}). "
            "Compra confirmada por el cliente via WhatsApp el {ts}: \"{reply}\"."
        ).format(
            marca=settings.nombre_comercial,
            normalizada=geo.get("formatted_address", ""),
            lat=(geo.get("location") or {}).get("lat", "?"),
            lng=(geo.get("location") or {}).get("lng", "?"),
            pid=geo.get("place_id", ""),
            acc=geo.get("location_type", ""),
            ts=contact.get("confirmed_at", ""),
            reply=contact.get("reply", ""),
        ),
    }


def resolve_product(item: dict[str, Any]) -> tuple[int, int]:
    """Traduce el SKU de Shopify al id de producto de Dropi y a cuantas unidades.

    El mapa vive en `DROPI_SKU_MAP` del `.env` porque es un dato de negocio
    que cambia cada vez que se cambia de proveedor, no una constante del
    programa. Hoy, por ejemplo, la crispetera se le compra a Thunder Store
    (id 1847013) pero cubimart la tiene 17.000 pesos mas barata: el dia que
    se cambie, se toca una linea del `.env` y no el codigo.

    Devuelve tambien las unidades porque un SKU no siempre es una caja: el
    combo VEL-SAN-02 es una sola linea en Shopify y dos lamparas en el
    camion. Sin ese numero se despacharia la mitad de lo que el cliente
    compro, y eso se paga con un rechazo en la puerta.

    Si el SKU no esta mapeado NO se adivina: se lanza el error y el Agente
    Logistico escala a una persona. Despachar el producto equivocado es peor
    que no despachar.
    """
    from ..config import settings

    sku = str(item.get("sku") or "").strip()
    if not sku:
        raise ExternalApiError(
            SERVICE, "un articulo del pedido no trae SKU; no se puede identificar en Dropi"
        )

    entrada = settings.dropi_sku_map.get(sku)
    if entrada is None:
        raise ExternalApiError(
            SERVICE,
            "el SKU '{0}' no esta en DROPI_SKU_MAP. Agregalo al .env con el id "
            "del producto en Dropi.".format(sku),
        )
    if isinstance(entrada, (list, tuple)):
        dropi_id, unidades = entrada
        return int(dropi_id), int(unidades)
    return int(entrada), 1


def resolve_product_id(item: dict[str, Any]) -> int:
    """Solo el id, para quien no necesite saber cuantas unidades son."""
    return resolve_product(item)[0]


def build_mcp_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    """Traduce el payload interno al esquema del MCP de Dropi.

    Son dos vocabularios distintos: el interno habla de `city_id` y
    `WITH COLLECTION`; el MCP pide nombre de ciudad y `CON RECAUDO`. La
    traduccion vive aqui, en un solo sitio, para que el resto del sistema no
    tenga que enterarse.
    """
    productos = []
    for item in payload.get("products", []):
        dropi_id, por_unidad = resolve_product(item)
        productos.append(
            {
                "id": dropi_id,
                "price": float(item.get("price", 0) or 0),
                # Lo que pidio el cliente POR lo que trae cada SKU: dos combos
                # de dos lamparas son cuatro lamparas en el camion.
                "quantity": int(item.get("quantity", 1)) * por_unidad,
            }
        )
    if not productos:
        raise ExternalApiError(SERVICE, "el pedido no tiene articulos")

    argumentos = {
        "name": payload.get("name", ""),
        "surname": payload.get("surname", ""),
        "dir": payload.get("dir", ""),
        "city": payload.get("city", ""),
        "state": payload.get("state", ""),
        "phone": payload.get("phone", ""),
        # Contra entrega. El sistema entero esta construido sobre esta
        # modalidad: el cliente paga al recibir.
        "rate_type": "CON RECAUDO" if payload.get("type") == "WITH COLLECTION" else "SIN RECAUDO",
        "products": productos,
        "notes": payload.get("notes", ""),
    }
    # Deja el rastro al pedido de Shopify para poder cruzarlos despues.
    if payload.get("shopify_reference"):
        argumentos["shop_order_id"] = str(payload["shopify_reference"])
    if payload.get("zip_code"):
        argumentos["zip_code"] = str(payload["zip_code"])
    return argumentos


def create_order(payload: dict[str, Any]) -> dict[str, Any]:
    """Crea la orden en Dropi.

    En vivo va por el **MCP**, no por la API REST: esa exige que la IP de
    esta maquina este en una lista blanca que Dropi nunca autorizo. El MCP
    mira el token, no la IP.

    NO se reintenta a proposito. Si la orden se creo pero la respuesta se
    perdio en el camino, un reintento crearia una SEGUNDA orden y se
    despacharia dos veces la misma mercancia. Ante la duda, escala a un
    humano: es mas barato que un envio duplicado. (El propio MCP lo advierte:
    ante un error de red, primero verificar con `list_orders`.)
    """
    from ..config import settings

    if settings.is_live("dropi"):
        return _create_order_mcp(payload)

    response = mock_create_order(payload)
    if not response.get("isSuccess"):
        raise ExternalApiError(SERVICE, response.get("message", "Error desconocido"))
    return response


def _create_order_mcp(payload: dict[str, Any]) -> dict[str, Any]:
    """Despacho real contra el MCP, normalizado al formato que ya espera
    el Agente Logistico (`isSuccess` + `objects`).

    Se normaliza aqui para que cambiar de transporte no obligue a tocar el
    agente ni los tests que ya existen.
    """
    from . import dropi_mcp

    creada = dropi_mcp.llamar_herramienta("create_order", build_mcp_arguments(payload))
    if not isinstance(creada, dict):
        raise ExternalApiError(
            SERVICE, "Dropi respondio algo que no se puede leer: {0!r}".format(creada)[:200]
        )

    return {
        "isSuccess": True,
        "objects": {
            "id": creada.get("order_id") or creada.get("id"),
            "status": creada.get("status"),
            "guide_number": creada.get("guide_number") or creada.get("tracking"),
            "total": creada.get("total"),
            "created_at": creada.get("created_at"),
        },
    }
