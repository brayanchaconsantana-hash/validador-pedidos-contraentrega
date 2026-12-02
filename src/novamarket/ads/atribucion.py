"""De que anuncio vino cada pedido.

Sin esto, "ventas confirmadas por anuncio" no se puede calcular, y todo el
Guardian se queda sin con que juzgar.

COMO SE SABE
------------
Meta permite poner parametros dinamicos en la URL del anuncio. Si el anuncio
apunta a:

    https://tienda.com/products/x?utm_source=facebook
        &utm_campaign={{campaign.id}}&utm_content={{adset.id}}&utm_term={{ad.id}}

Meta los reemplaza por los identificadores reales al mostrarlo, y Shopify
guarda esa URL completa en `landing_site` del pedido. De ahi se leen.

POR QUE NO SE CONFIA EN LA ATRIBUCION DE META
---------------------------------------------
Meta atribuye por su cuenta, pero cuenta la compra donde a el le conviene y
con ventanas de tiempo generosas. Esto es lo que de verdad paso: el cliente
llego por ESTE enlace. Es mas estricto y es verificable.

LO QUE NO SE INVENTA
--------------------
Si el pedido no trae de donde vino, se devuelve `None`. No se le adjudica al
anuncio que estaba corriendo, ni al mas probable: un pedido mal atribuido
ensucia la decision de apagar o dejar, que es plata.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

# Como se mapean los parametros de la URL a la jerarquia de Meta. El orden
# refleja el de Ads Manager: campana > conjunto > anuncio.
PARAMETRO_CAMPANA = "utm_campaign"
PARAMETRO_CONJUNTO = "utm_content"
PARAMETRO_ANUNCIO = "utm_term"

# Marcas de que el clic vino de Meta aunque falten las UTM. `fbclid` lo pone
# Facebook solo, sin que uno configure nada.
MARCAS_DE_META = ("fbclid",)
FUENTES_DE_META = ("facebook", "fb", "instagram", "ig", "meta")


@dataclass(frozen=True)
class Atribucion:
    """De donde vino un pedido. Los ids van vacios si no se pudieron leer."""

    fuente: str
    campana_id: str = ""
    conjunto_id: str = ""
    anuncio_id: str = ""
    url: str = ""

    @property
    def es_de_meta(self) -> bool:
        return self.fuente in FUENTES_DE_META

    @property
    def identifica_el_anuncio(self) -> bool:
        """Si se puede saber a que conjunto de anuncios cobrarle esta venta.

        El conjunto es el nivel que importa: es donde vive el presupuesto y
        donde se apaga.
        """
        return bool(self.conjunto_id)


def _primer_valor(parametros: dict[str, list[str]], clave: str) -> str:
    valores = parametros.get(clave) or []
    return valores[0].strip() if valores else ""


def de_url(url: str) -> Atribucion | None:
    """Lee la atribucion de una URL de aterrizaje."""
    if not url:
        return None

    try:
        partes = urlsplit(url)
    except ValueError:
        return None

    parametros = parse_qs(partes.query, keep_blank_values=False)
    if not parametros:
        return None

    fuente = _primer_valor(parametros, "utm_source").lower()
    if not fuente and any(m in parametros for m in MARCAS_DE_META):
        # Llego de Facebook pero sin UTM configuradas. Se sabe la fuente, no
        # el anuncio: sirve para saber que la publicidad trae gente, no para
        # decidir que apagar.
        fuente = "facebook"

    if not fuente:
        return None

    return Atribucion(
        fuente=fuente,
        campana_id=_primer_valor(parametros, PARAMETRO_CAMPANA),
        conjunto_id=_primer_valor(parametros, PARAMETRO_CONJUNTO),
        anuncio_id=_primer_valor(parametros, PARAMETRO_ANUNCIO),
        url=url,
    )


def de_pedido(raw: dict[str, Any]) -> Atribucion | None:
    """Lee la atribucion de un pedido de Shopify.

    Se mira `landing_site` primero: es la PRIMERA pagina que abrio el cliente,
    la que trae las UTM del clic. `referring_site` solo dice el dominio, y
    despues de navegar por la tienda las UTM ya no estan en la URL.
    """
    if not isinstance(raw, dict):
        return None

    atribucion = de_url(raw.get("landing_site") or "")
    if atribucion is not None:
        return atribucion

    # Algunos temas guardan las UTM como atributos del pedido.
    for atributo in raw.get("note_attributes") or []:
        if not isinstance(atributo, dict):
            continue
        if (atributo.get("name") or "").lower() in ("landing_site", "landing_page", "url"):
            atribucion = de_url(str(atributo.get("value") or ""))
            if atribucion is not None:
                return atribucion

    # `referring_site` no trae parametros, pero dice el dominio de origen.
    referente = (raw.get("referring_site") or "").lower()
    if any(marca in referente for marca in ("facebook.", "instagram.")):
        return Atribucion(fuente="facebook", url=raw.get("referring_site") or "")

    return None
