"""De que anuncio vino cada pedido.

Un pedido mal atribuido no es un dato feo: mueve la decision de apagar o
dejar correr un anuncio, que es plata. Por eso lo que no se sabe se devuelve
vacio en vez de adivinarse.
"""

from __future__ import annotations

import pytest
from novamarket.ads.atribucion import Atribucion, de_pedido, de_url

TIENDA = "https://novamarket.com/products/crispetera"

CON_UTM = (
    TIENDA + "?utm_source=facebook&utm_medium=cpc"
    "&utm_campaign=120210000000001&utm_content=120210000000002&utm_term=120210000000003"
)


# ---------------------------------------------------------------------------
# Leer la URL
# ---------------------------------------------------------------------------
def test_lee_los_tres_niveles() -> None:
    a = de_url(CON_UTM)
    assert a is not None
    assert a.fuente == "facebook"
    assert a.campana_id == "120210000000001"
    assert a.conjunto_id == "120210000000002"
    assert a.anuncio_id == "120210000000003"
    assert a.es_de_meta and a.identifica_el_anuncio


def test_la_fuente_no_distingue_mayusculas() -> None:
    assert de_url(TIENDA + "?utm_source=Facebook").fuente == "facebook"


@pytest.mark.parametrize("fuente", ["facebook", "instagram", "fb", "ig", "meta"])
def test_reconoce_las_fuentes_de_meta(fuente) -> None:
    assert de_url(TIENDA + "?utm_source=" + fuente).es_de_meta


def test_otras_fuentes_no_son_de_meta() -> None:
    """Un pedido de Google o de TikTok no puede cobrarsele a un anuncio de Meta."""
    assert not de_url(TIENDA + "?utm_source=google").es_de_meta
    assert not de_url(TIENDA + "?utm_source=tiktok").es_de_meta


def test_fbclid_solo_dice_la_fuente_no_el_anuncio() -> None:
    """Llego de Facebook sin UTM: sirve para saber que la publicidad trae
    gente, no para decidir que apagar."""
    a = de_url(TIENDA + "?fbclid=IwAR0abcdef")
    assert a.fuente == "facebook"
    assert a.identifica_el_anuncio is False


def test_sin_parametros_no_se_sabe() -> None:
    assert de_url(TIENDA) is None
    assert de_url("") is None


def test_parametros_que_no_dicen_nada() -> None:
    assert de_url(TIENDA + "?variant=123&ref=menu") is None


def test_utm_a_medias() -> None:
    """Con campana pero sin conjunto, no se puede cobrar a un presupuesto."""
    a = de_url(TIENDA + "?utm_source=facebook&utm_campaign=111")
    assert a.campana_id == "111"
    assert a.conjunto_id == ""
    assert a.identifica_el_anuncio is False


def test_los_placeholders_sin_reemplazar_se_leen_tal_cual() -> None:
    """Si Meta no sustituyo la plantilla, se guarda el texto crudo.

    No coincidira con ningun id real, que es exactamente lo que debe pasar:
    mejor que no cuadre a que se le adjudique al anuncio equivocado.
    """
    a = de_url(TIENDA + "?utm_source=facebook&utm_content={{adset.id}}")
    assert a.conjunto_id == "{{adset.id}}"


# ---------------------------------------------------------------------------
# Leer el pedido
# ---------------------------------------------------------------------------
def test_lo_saca_del_landing_site() -> None:
    a = de_pedido({"id": 1, "landing_site": CON_UTM})
    assert a.conjunto_id == "120210000000002"


def test_el_landing_site_manda_sobre_el_referente() -> None:
    """`landing_site` es la primera pagina, la que trae las UTM del clic."""
    a = de_pedido({"landing_site": CON_UTM, "referring_site": "https://google.com"})
    assert a.conjunto_id == "120210000000002"


def test_cae_a_los_atributos_del_pedido() -> None:
    """Algunos temas de Shopify guardan las UTM ahi en vez del landing_site."""
    a = de_pedido(
        {
            "landing_site": "/products/crispetera",
            "note_attributes": [
                {"name": "algo", "value": "otra cosa"},
                {"name": "landing_page", "value": CON_UTM},
            ],
        }
    )
    assert a.conjunto_id == "120210000000002"


def test_el_referente_de_facebook_sin_utm() -> None:
    a = de_pedido({"landing_site": "/products/x", "referring_site": "https://m.facebook.com/"})
    assert a.fuente == "facebook"
    assert a.identifica_el_anuncio is False


def test_un_pedido_sin_rastro_no_se_adivina() -> None:
    """Adjudicarselo al anuncio que estaba corriendo seria inventar."""
    assert de_pedido({"id": 1, "landing_site": "/products/crispetera"}) is None
    assert de_pedido({"id": 1}) is None


@pytest.mark.parametrize("basura", [None, "", [], 0, "no soy un pedido"])
def test_una_entrada_que_no_es_un_pedido_no_rompe(basura) -> None:
    assert de_pedido(basura) is None


def test_una_url_rota_no_rompe() -> None:
    assert de_url("http://[esto no es una url") is None


def test_la_atribucion_guarda_la_url_para_poder_auditarla() -> None:
    """Cuando un numero no cuadre, hay que poder ver de donde salio."""
    assert de_pedido({"landing_site": CON_UTM}).url == CON_UTM


def test_una_atribucion_vacia_no_identifica_nada() -> None:
    assert Atribucion(fuente="facebook").identifica_el_anuncio is False
