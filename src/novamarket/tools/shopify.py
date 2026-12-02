"""Adaptador de Shopify.

Fase 1: lee pedidos del archivo de mocks.
Fase 3: reemplazar `fetch_order` por una llamada a la Admin API. El resto del
sistema solo conoce `normalize_order`, asi que el cambio queda contenido aqui.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..config import settings
from ..mocks import shopify_admin
from ..tools.base import ExternalApiError, refuse_if_live


def _first_of(*candidates: Any) -> str:
    """Primer valor no vacio, ya recortado."""
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    return ""

_MOCK_FILE = Path(__file__).resolve().parent.parent / "mocks" / "shopify_orders.json"


def _load_all() -> list[dict[str, Any]]:
    with _MOCK_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


def list_orders() -> list[dict[str, Any]]:
    """Devuelve todos los pedidos simulados disponibles."""
    return _load_all()


def list_recent_orders(limit: int = 50) -> list[dict[str, Any]]:
    """Pedidos recientes de la tienda, del mas nuevo al mas viejo.

    Es la red de seguridad: si un pedido nunca entro por webhook —servidor
    caido, PC apagado, o Shopify que agoto sus reintentos y desactivo el
    webhook— desde aqui se recupera.

    Devuelve la MISMA forma que el payload de un webhook, para que el resto
    del sistema no tenga que distinguir de donde vino el pedido.
    """
    if settings.is_live("shopify_read"):
        return _list_orders_live(limit)
    return _load_all()[:limit]


def _numeric_id(gid: str) -> Any:
    """'gid://shopify/Order/12345' -> 12345."""
    ultimo = str(gid or "").rsplit("/", 1)[-1]
    return int(ultimo) if ultimo.isdigit() else gid


def _money(node: dict[str, Any] | None) -> str:
    return str(((node or {}).get("shopMoney") or {}).get("amount") or "")


def _address_from_graphql(node: dict[str, Any] | None) -> dict[str, Any] | None:
    if not node:
        return None
    return {
        "first_name": node.get("firstName"),
        "last_name": node.get("lastName"),
        "address1": node.get("address1"),
        "address2": node.get("address2"),
        "city": node.get("city"),
        "province": node.get("province"),
        "country_code": node.get("countryCodeV2"),
        "zip": node.get("zip"),
        "phone": node.get("phone"),
    }


def order_from_graphql(node: dict[str, Any]) -> dict[str, Any]:
    """Traduce un pedido de la Admin API (GraphQL) a la forma del webhook.

    Se usa GraphQL y no REST porque Shopify tiene la API REST en modo legado.
    El precio de eso es este traductor; la ventaja es que `normalize_order`,
    que ya esta probado contra payloads reales, sigue siendo el unico sitio
    que entiende el formato de Shopify.
    """
    customer = node.get("customer") or {}
    lineas = [borde.get("node") or {} for borde in (node.get("lineItems") or {}).get("edges", [])]

    return {
        "id": _numeric_id(node.get("id", "")),
        "name": node.get("name"),
        "created_at": node.get("createdAt"),
        "cancelled_at": node.get("cancelledAt"),
        "financial_status": node.get("displayFinancialStatus"),
        "currency": (node.get("totalPriceSet") or {}).get("shopMoney", {}).get("currencyCode"),
        "total_price": _money(node.get("totalPriceSet")),
        "phone": node.get("phone"),
        "customer": {
            "first_name": customer.get("firstName"),
            "last_name": customer.get("lastName"),
            "phone": customer.get("phone"),
            "email": customer.get("email"),
        },
        "shipping_address": _address_from_graphql(node.get("shippingAddress")),
        "billing_address": _address_from_graphql(node.get("billingAddress")),
        "line_items": [
            {
                "sku": linea.get("sku"),
                "title": linea.get("title"),
                "quantity": linea.get("quantity"),
                "price": _money(linea.get("originalUnitPriceSet")),
                "variant_id": _numeric_id((linea.get("variant") or {}).get("id", "")),
            }
            for linea in lineas
        ],
    }


_ORDERS_QUERY = """
query PedidosRecientes($first: Int!) {
  orders(first: $first, sortKey: CREATED_AT, reverse: true) {
    edges {
      node {
        id
        name
        createdAt
        cancelledAt
        displayFinancialStatus
        phone
        totalPriceSet { shopMoney { amount currencyCode } }
        customer { firstName lastName phone email }
        shippingAddress {
          firstName lastName address1 address2 city province countryCodeV2 zip phone
        }
        billingAddress { phone }
        lineItems(first: 50) {
          edges {
            node {
              sku title quantity
              originalUnitPriceSet { shopMoney { amount } }
              variant { id }
            }
          }
        }
      }
    }
  }
}
"""


def _list_orders_live(limit: int) -> list[dict[str, Any]]:
    if not settings.shopify_store_domain or not settings.shopify_admin_token:
        raise ExternalApiError(
            "ShopifyAdmin",
            "'shopify_read' esta en NOVAMARKET_LIVE pero falta SHOPIFY_STORE_DOMAIN "
            "o SHOPIFY_ADMIN_TOKEN",
        )

    import httpx

    dominio = settings.shopify_store_domain.replace("https://", "").strip("/")
    url = "https://{0}/admin/api/{1}/graphql.json".format(dominio, settings.shopify_api_version)

    try:
        respuesta = httpx.post(
            url,
            json={"query": _ORDERS_QUERY, "variables": {"first": max(1, min(limit, 250))}},
            headers={
                "X-Shopify-Access-Token": settings.shopify_admin_token,
                "Content-Type": "application/json",
            },
            timeout=30.0,
        )
        respuesta.raise_for_status()
        datos = respuesta.json()
    except httpx.HTTPStatusError as exc:
        raise ExternalApiError(
            "ShopifyAdmin", "HTTP {0}".format(exc.response.status_code)
        ) from exc
    except httpx.HTTPError as exc:
        raise ExternalApiError(
            "ShopifyAdmin", "fallo de red: {0}".format(type(exc).__name__)
        ) from exc
    except ValueError as exc:
        raise ExternalApiError("ShopifyAdmin", "respuesta ilegible") from exc

    # GraphQL devuelve 200 aunque la consulta falle: los errores van en el cuerpo.
    if datos.get("errors"):
        primero = (datos["errors"] or [{}])[0].get("message", "error desconocido")
        raise ExternalApiError("ShopifyAdmin", str(primero))

    bordes = (((datos.get("data") or {}).get("orders") or {}).get("edges")) or []
    return [order_from_graphql(borde.get("node") or {}) for borde in bordes]


def fetch_order(order_id: str) -> dict[str, Any]:
    """Obtiene un pedido crudo de Shopify por su id."""
    for order in _load_all():
        if order["id"] == order_id:
            return order
    raise ExternalApiError("Shopify", "No existe el pedido {0}".format(order_id))


def normalize_order(raw: dict[str, Any]) -> dict[str, Any]:
    """Traduce el esquema de Shopify al modelo interno de Novamarket.

    Usa `.get()` en todo: un campo ausente queda como cadena vacia o lista
    vacia para que el Gerente lo detecte como dato faltante, en vez de que
    el proceso reviente con un KeyError a mitad del flujo.
    """
    customer = raw.get("customer") or {}
    ship = raw.get("shipping_address") or {}
    billing = raw.get("billing_address") or {}

    # En los pedidos reales de Shopify el nombre y el telefono aparecen en
    # sitios distintos segun como se hizo la compra: invitado, cuenta creada,
    # checkout acelerado... Se recorren todos antes de darlo por ausente.
    first = _first_of(customer.get("first_name"), ship.get("first_name"))
    last = _first_of(customer.get("last_name"), ship.get("last_name"))
    phone = _first_of(customer.get("phone"), ship.get("phone"), raw.get("phone"), billing.get("phone"))

    line1 = (ship.get("address1") or "").strip()
    line2 = (ship.get("address2") or "").strip()

    return {
        "order_id": raw.get("id") or "",
        "order_number": raw.get("order_number"),
        "scenario": raw.get("_scenario", ""),
        "customer_name": " ".join(p for p in (first, last) if p),
        "first_name": first,
        "last_name": last,
        "phone": phone,
        "address": line1,
        "address_extra": line2,
        "city": (ship.get("city") or "").strip(),
        "province": (ship.get("province") or "").strip(),
        "country_code": (ship.get("country_code") or "").strip().upper(),
        "zip": (ship.get("zip") or "").strip(),
        "currency": raw.get("currency") or "COP",
        "total": raw.get("total_price") or "",
        "line_items": raw.get("line_items") or [],
    }


# ---------------------------------------------------------------------------
# Escritura de vuelta: dejar rastro en la tienda de lo que decidio el sistema
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Decision:
    """Lo que el sistema decidio sobre un pedido, listo para escribirse."""

    order_id: str
    approved: bool
    dropi_order_id: str | None = None
    halt_reason: str | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _slug_tag(value: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in value.lower()).strip("-")


def decision_tags(decision: Decision) -> list[str]:
    """Etiquetas con las que queda marcado el pedido en Shopify."""
    marca = _slug_tag(settings.nombre_comercial)
    if decision.approved:
        tags = ["{0}-verificado".format(marca)]
        if decision.dropi_order_id:
            # El id de Dropi ya suele venir con el prefijo; no se duplica.
            slug = _slug_tag(decision.dropi_order_id)
            tags.append(slug if slug.startswith("dropi-") else "dropi-{0}".format(slug))
        return tags
    tags = ["{0}-detenido".format(marca)]
    if decision.halt_reason:
        tags.append("{0}-{1}".format(marca, _slug_tag(decision.halt_reason)))
    return tags


def decision_note(decision: Decision) -> str:
    if decision.approved:
        return "{0}: direccion verificada y compra confirmada por el cliente. Orden Dropi {1}.".format(
            settings.nombre_comercial, decision.dropi_order_id or "?"
        )
    return "{0}: pedido DETENIDO ({1}). {2}".format(
        settings.nombre_comercial, decision.halt_reason or "?", decision.detail
    )


def add_tags(order_id: str, tags: list[str]) -> None:
    _guard(order_id)
    record = shopify_admin.record(order_id)
    for tag in tags:
        if tag not in record["tags"]:
            record["tags"].append(tag)


def add_note(order_id: str, text: str) -> None:
    _guard(order_id)
    shopify_admin.record(order_id)["notes"].append(text)


def cancel_order(order_id: str, reason: str) -> None:
    """Cancela el pedido en Shopify.

    Es irreversible y puede disparar reembolsos y reposicion de inventario,
    por eso solo se ejecuta si `NOVAMARKET_CANCELAR_DETENIDOS` esta activo.
    """
    _guard(order_id)
    record = shopify_admin.record(order_id)
    record["cancelled"] = True
    record["cancel_reason"] = reason


def _guard(order_id: str) -> None:
    refuse_if_live("shopify_write", "ShopifyAdmin")
    error = shopify_admin.MOCK_WRITEBACK_FAILURES.get(order_id)
    if error:
        raise ExternalApiError("ShopifyAdmin", error)


def apply_decision(decision: Decision) -> dict[str, Any]:
    """Escribe la decision en el pedido de Shopify.

    Etiquetar y anotar son reversibles; cancelar no. Por eso la cancelacion
    es opt-in: por defecto el pedido queda marcado como detenido y es una
    persona quien decide si se cancela.
    """
    tags = decision_tags(decision)
    note = decision_note(decision)
    add_tags(decision.order_id, tags)
    add_note(decision.order_id, note)

    cancelled = False
    if not decision.approved and settings.cancel_halted_orders:
        cancel_order(decision.order_id, decision.halt_reason or "NOVAMARKET")
        cancelled = True

    return {"tags": tags, "note": note, "cancelled": cancelled}


def delivery_address_line(order: dict[str, Any]) -> str:
    """La direccion como la escribio el cliente, sin ciudad ni pais.

    Es la que va al domiciliario y la que se le muestra al cliente. NO se usa
    la version normalizada de Google: sirve para verificar, pero puede perder
    informacion. Con datos reales se vio a Google convertir
    "Calle 36 # 27-14" en "Cl 36 #27", sin el numero de la casa. Eso no se
    puede entregar, y el cliente tampoco reconoce su propia direccion.
    """
    partes = [order.get("address", ""), order.get("address_extra", "")]
    return ", ".join(p.strip() for p in partes if p and p.strip())


def full_address_line(order: dict[str, Any]) -> str:
    """Arma la direccion en una sola linea, tal como se envia al geocoder."""
    parts = [
        order.get("address", ""),
        order.get("address_extra", ""),
        order.get("city", ""),
        order.get("province", ""),
        order.get("country_code", ""),
    ]
    return ", ".join(p.strip() for p in parts if p and p.strip())
