import json
from pathlib import Path

import pytest

from stocktracker.adapters import obi
from stocktracker.models import FetchError, OnlineState

FIX = Path(__file__).parent / "fixtures"


def read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def test_search_tile_midea_not_orderable():
    tiles = obi.parse_search_tiles(read("obi_search_portasplit.html"))
    midea = tiles["8620890"]
    assert midea.state is OnlineState.NICHT_BESTELLBAR
    assert midea.price == 899.99
    assert midea.name == "Midea mobile Split-Klimaanlage PortaSplit"
    assert midea.url == "https://www.obi.de/p/8620890/midea-mobile-split-klimaanlage-portasplit"
    assert midea.evidence == "find-online-nicht_bestellbar"
    # Zubehör in derselben Suche wird getrennt erkannt
    assert tiles["9306093"].price == 69.0


def test_search_tile_orderable_positive_control():
    tiles = obi.parse_search_tiles(read("obi_search_klimaanlage_mixed.html"))
    assert tiles["2191166731490"].state is OnlineState.BESTELLBAR
    assert tiles["2191166731490"].price == 1099.0
    assert tiles["8620890"].state is OnlineState.NICHT_BESTELLBAR


def test_search_tile_missing_marker_is_unknown():
    html = read("obi_search_portasplit.html").replace("find-online-nicht_bestellbar", "find-online-umgebaut")
    assert obi.parse_search_tiles(html)["8620890"].state is OnlineState.UNBEKANNT


def test_search_page_without_tiles():
    assert obi.parse_search_tiles("<html><body>Captcha</body></html>") == {}


def test_product_page_nuxt_flags():
    obs = obi.parse_product_page("2088482", 200, read("obi_pdp_instore_only.html"))
    assert obs.state is OnlineState.NICHT_BESTELLBAR
    assert obs.source == "pdp-nuxt"
    assert obs.price == 209.07
    assert "reserveAndCollectAvailable=True" in obs.evidence
    assert obi.reserve_and_collect_available(read("obi_pdp_instore_only.html")) is True


def test_product_page_orderable_via_nuxt_flag():
    html = read("obi_pdp_instore_only.html")
    payload_start = html.index('id="__NUXT_DATA__"')
    head, tail = html[:payload_start], html[payload_start:]
    # homeDeliveryAvailable zeigt auf den Index von false; auf true umbiegen
    data = json.loads(tail[tail.index(">") + 1: tail.index("</script>")])
    idx_true = data.index(True)
    for item in data:
        if isinstance(item, dict) and "homeDeliveryAvailable" in item:
            item["homeDeliveryAvailable"] = idx_true
    new_tail = tail[: tail.index(">") + 1] + json.dumps(data) + tail[tail.index("</script>"):]
    obs = obi.parse_product_page("2088482", 200, head + new_tail)
    assert obs.state is OnlineState.BESTELLBAR


def test_product_page_503_is_offline_not_error():
    obs = obi.parse_product_page("8620890", 503, read("obi_pdp_error_503.html"))
    assert obs.state is OnlineState.SEITE_OFFLINE
    assert obs.evidence == "HTTP 503"


def test_product_page_other_status_raises():
    with pytest.raises(FetchError):
        obi.parse_product_page("1", 403, "")


def test_store_availability_parsing_and_radius():
    data = json.loads(read("obi_store_availability_SYNTHETIC.json"))
    obs = obi.parse_store_availability("8620890", data)
    assert obs.ok and len(obs.stores) == 4
    assert obs.stores[0].store_id == "123"
    assert obs.stores[1].store_id == "045"  # wie OBI: dreistellig aufgefüllt
    assert obs.stores[3].distance_km == pytest.approx(0.85)
    avail = obs.available_within(100)
    assert [s.name for s in avail] == ["OBI Markt Beispielstadt Süd"]  # 140 km zu weit, 850 m nicht reservierbar
    assert len(obs.available_within(200)) == 2


def test_store_availability_unexpected_shape():
    assert obi.parse_store_availability("1", {"foo": 1}).ok is False
    assert obi.parse_store_availability("1", []).ok is False


@pytest.mark.parametrize("text,expected", [
    ("8620890", "8620890"),
    ("https://www.obi.de/p/8620890/midea-mobile-split-klimaanlage-portasplit", "8620890"),
    ("obi.de/p/2191166731490/fm-solar", "2191166731490"),
    ("irgendwas", None),
])
def test_article_from_input(text, expected):
    assert obi.article_from_input(text) == expected


def test_urls():
    assert obi.search_url("porta split") == "https://www.obi.de/search/porta%20split/"
    assert obi.store_api_url("8620890") == "https://www.obi.de/api/pdp/v1/availability/sp/8620890"


# ------------------------------------------------------------------ Sperren


@pytest.mark.parametrize("status,body,search,expected", [
    (403, "", False, True),
    (429, "", False, True),
    (404, "", True, True),       # Suche: OBI antwortet Bots mit 404
    (404, "", False, False),     # Produktseite 404 = offline, keine Sperre
    (503, "", False, False),     # Midea-Produktseite: offline, keine Sperre
    (200, "<html>Please solve the CAPTCHA</html>", True, True),
    (200, "<html>Access Denied</html>", False, True),
])
def test_looks_blocked(status, body, search, expected):
    assert obi.looks_blocked(status, body, search=search) is expected


def test_real_pages_are_not_blocks():
    assert not obi.looks_blocked(200, read("obi_search_portasplit.html"), search=True)
    assert not obi.looks_blocked(200, read("obi_pdp_instore_only.html"))
    assert not obi.looks_blocked(503, read("obi_pdp_error_503.html"))


class _Resp:
    def __init__(self, status, text):
        self.status, self._text = status, text

    async def text(self, errors="strict"):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, status, text):
        self.r = _Resp(status, text)

    def get(self, url, **kw):
        return self.r


async def test_client_raises_blocked_on_search_404():
    with pytest.raises(FetchError) as exc:
        await obi.ObiClient(_Session(404, "")).search("portasplit")
    assert exc.value.blocked


async def test_client_market_429_blocked():
    with pytest.raises(FetchError) as exc:
        await obi.ObiClient(_Session(429, "")).store_stock("1", "12345")
    assert exc.value.blocked


async def test_client_product_503_is_offline():
    obs, _ = await obi.ObiClient(_Session(503, read("obi_pdp_error_503.html"))).product_page("8620890")
    assert obs.state is OnlineState.SEITE_OFFLINE
