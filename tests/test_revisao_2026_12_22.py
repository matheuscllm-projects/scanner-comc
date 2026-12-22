"""Revisão 2026-12-22 — cada teste reproduz um defeito provado no código anterior."""
import json
from pathlib import Path

import pytest

from comc_scanner import comc_scraper as cs
from comc_scanner import matcher
from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.comc_scraper import ComcBlockedError, _deslug
from comc_scanner.config import Settings, load_settings
from comc_scanner.groups import SCAN_GROUPS, group_sets
from comc_scanner.models import ComcListing
from comc_scanner.normalize import normalize_set
from comc_scanner.segments import TcgSet
from comc_scanner.tcg_index import TcgIndex

FIX = Path(__file__).parent / "fixtures"
CATALOG = json.loads((Path(pl.__file__).parent / "comc_set_slugs.json").read_text(encoding="utf-8"))


def _prod(pid, name, number, rarity="Rare"):
    return {"productId": pid, "name": name, "cleanName": name,
            "url": f"https://www.tcgplayer.com/product/{pid}",
            "extendedData": [{"name": "Number", "value": number}, {"name": "Rarity", "value": rarity}]}


def _price(pid, sub, market, low=None):
    return {"productId": pid, "subTypeName": sub, "marketPrice": market, "lowPrice": low,
            "midPrice": None, "highPrice": None, "directLowPrice": None}


def _listing(name, number, price, set_hint, condition="NM", item_id="1", description=""):
    return ComcListing(raw_name=name, price=price, url=f"https://www.comc.com/x/{item_id}",
                       set_hint=set_hint, number_hint=number, condition=condition,
                       item_id=item_id, description=description)


def _settings(tmp_path=None, **over):
    s = load_settings(env_file=Path("/nonexistent.env"))
    if tmp_path is not None:
        s.results_dir = tmp_path
    for k, v in over.items():
        setattr(s, k, v)
    return s


@pytest.fixture
def token_set(monkeypatch):
    """O PC do operador usa rapidfuzz (`token_set_ratio`: nome contido no outro = 100); o
    fallback difflib não reproduz o empate. Simula só essa propriedade."""
    def ratio(a, b):
        ta, tb = set(a.split()), set(b.split())
        return 100.0 if ta and tb and (ta <= tb or tb <= ta) else 100.0 * len(ta & tb) / max(len(ta | tb), 1)
    monkeypatch.setattr(matcher, "fuzzy_ratio", ratio)


# --- 1. set errado: "Base Set 2" era precificada como "Base Set" --------------------------

def test_base_set_2_listing_is_never_priced_as_base_set():
    idx = TcgIndex()
    idx.add_group(1, "Base Set", "BS", [_prod(1, "Charizard", "004/102", "Holo Rare")],
                  [_price(1, "Holofoil", 900.0)])
    idx.add_group(2, "Base Set 2", "BS2", [_prod(2, "Charizard", "004/130", "Holo Rare")],
                  [_price(2, "Holofoil", 300.0)])
    L = _listing("Holo - Charizard", "4", 280.0, "Pokemon Base Set 2 - Base")
    d = matcher.match(L, idx, Settings(), context_set_key=normalize_set("Base Set 2"))
    assert d.product.product_id == 2 and d.tcg_reference == 300.0


# Erros do CATÁLOGO (precisam de conferência ao vivo na COMC): o caminho é de outro set.
WRONG_PATH = {"Platinum": "arceus", "HeartGold SoulSilver": "unleashed",
              "SWSH12: Silver Tempest": "silver tempest trainer gallery"}


@pytest.mark.parametrize("group", [*sorted(SCAN_GROUPS), "all"])
def test_every_catalog_slug_resolves_to_its_own_set(group):
    """Catálogo real inteiro, por grupo e com tudo junto (`--era all`)."""
    names = {n for g in (SCAN_GROUPS if group == "all" else [group]) for n in group_sets(g)}
    names = [n for n in CATALOG if n in names]
    assert names
    idx = TcgIndex()
    for i, n in enumerate(names):
        idx.add_group(i, n, "", [], [])
    for n in names:
        ctx = normalize_set(n)
        got = idx.resolve_set(_deslug(CATALOG[n]["slug"]), ctx) or ctx
        assert got == WRONG_PATH.get(n, ctx), n


def test_catalog_paths_of_another_set_are_not_scanned(monkeypatch, tmp_path):
    """"Platinum" levava ao caminho de Arceus: cartas de um set × preços do outro."""
    assert pl.Scanner.misdirected_slugs(CATALOG) == WRONG_PATH
    sc = pl.Scanner(_settings(tmp_path, set_allowlist=("Platinum", "Arceus")))
    monkeypatch.setattr(type(sc.client), "groups", lambda self, force=False: [
        {"groupId": 1, "name": "Platinum", "publishedOn": "2009-02-11"},
        {"groupId": 2, "name": "Arceus", "publishedOn": "2009-11-04"}])
    assert [t[0].name for t in sc._targets("all")] == ["Arceus"]
    assert sc.stats["sets_wrong_path"] == 1
    assert sc.reporter.coverage["all"]["without_validated_path"] == ["Platinum"]


def test_set_without_reference_never_borrows_a_sibling_set():
    """Base Set 2 sem dados na fonte: a listagem fica sem match, não herda o Base Set."""
    idx = TcgIndex()
    idx.add_group(1, "Base Set", "BS", [_prod(1, "Charizard", "4", "Holo Rare")],
                  [_price(1, "Holofoil", 900.0)])
    L = _listing("Charizard", "4", 280.0, "Pokemon Base Set 2 - Base")
    assert matcher.match(L, idx, Settings(), context_set_key=normalize_set("Base Set 2")) is None


# --- 2. mesmo número, variantes diferentes ------------------------------------------------

def test_plain_listing_never_takes_the_pattern_variant_price(token_set):
    idx = TcgIndex()
    idx.add_group(1, "Prismatic Evolutions", "PRE",
                  [_prod(1, "Eevee (Master Ball Pattern)", "074/131"), _prod(2, "Eevee", "074/131")],
                  [_price(1, "Holofoil", 200.0), _price(2, "Normal", 12.0)])
    d = matcher.match(_listing("Eevee", "074", 11.0, "Pokemon Prismatic Evolutions - Base"),
                      idx, Settings())
    assert d.product.product_id == 2 and d.tcg_reference == 12.0
    d = matcher.match(_listing("Eevee", "074", 100.0, "Pokemon Prismatic Evolutions - Base - Master Ball Pattern"),
                      idx, Settings())
    assert d.product.product_id == 1


def test_undecidable_variant_uses_cheapest_and_goes_to_review(token_set):
    idx = TcgIndex()
    idx.add_group(1, "Prismatic Evolutions", "PRE",
                  [_prod(1, "Eevee (Master Ball Pattern)", "074/131"),
                   _prod(2, "Eevee (Poke Ball Pattern)", "074/131")],
                  [_price(1, "Holofoil", 200.0), _price(2, "Holofoil", 30.0)])
    d = matcher.match(_listing("Eevee", "074", 11.0, "Pokemon Prismatic Evolutions - Base"),
                      idx, Settings())
    assert d.tcg_reference == 30.0 and d.match_confidence < 0.90


# --- 3. referência de outra impressão saía como OK ----------------------------------------

def _process(idx, L, ctx, **over):
    sc = pl.Scanner(_settings(raw_plausibility=False, **over))
    sc._pc_link_down = True  # sem rede
    return sc.process_listing(L, idx, ctx, pl.KIND_RAW)


def test_unlimited_listing_priced_by_1st_edition_goes_to_review():
    """Sem preço Unlimited no TCGplayer, a referência cai na 1st Edition (bem mais cara)."""
    idx = TcgIndex()
    idx.add_group(1, "Neo Genesis", "N1", [_prod(1, "Lugia", "009/111", "Holo Rare")],
                  [_price(1, "Unlimited Holofoil", None), _price(1, "1st Edition Holofoil", 900.0)])
    d = _process(idx, _listing("Holo - Lugia", "9", 500.0, "Pokemon Neo Genesis - Base"), "neo genesis")
    assert d.status == "MATCH_REVIEW" and any("impressão" in r for r in d.review_reasons)


def test_jumbo_listing_priced_as_normal_card_goes_to_review():
    idx = TcgIndex()
    idx.add_group(1, "Evolutions", "EVO", [_prod(1, "Charizard", "011/108", "Holo Rare")],
                  [_price(1, "Holofoil", 60.0)])
    for hint in ("Pokemon XY - Evolutions - Jumbo", "Pokemon XY - Evolutions - Base - Cosmos Holo"):
        d = _process(idx, _listing("Charizard", "11", 40.0, hint), "evolutions")
        assert d.status == "MATCH_REVIEW", hint
    d = _process(idx, _listing("Charizard", "11", 40.0, "Pokemon XY - Evolutions - Base"), "evolutions")
    assert d.status == "OK"


def test_1st_edition_hint_uses_the_1st_edition_price_of_any_finish():
    idx = TcgIndex()
    idx.add_group(1, "Neo Genesis", "N1", [_prod(1, "Lugia", "009/111", "Rare")],
                  [_price(1, "Unlimited Holofoil", 300.0), _price(1, "1st Edition Holofoil", 900.0)])
    d = _process(idx, _listing("Lugia", "9", 600.0, "Pokemon Neo Genesis - Base - 1st Edition"), "neo genesis")
    assert d.tcg_reference == 900.0 and d.sub_type_used == "1st Edition Holofoil"


# --- 4. slab de carta sem preço solto no TCGplayer sumia ----------------------------------

def test_slab_does_not_need_a_raw_price(monkeypatch):
    idx = TcgIndex()
    idx.add_group(1, "Neo Genesis", "N1", [_prod(1, "Lugia", "009/111", "Holo Rare")], [])
    monkeypatch.setattr(pl, "graded_reference", lambda *a, **k: pc.SalesRef(
        price=1000.0, n_sales=4, window_days=180, liquidity="ok", url="https://pc/x",
        label="vendas PSA 9 (n=4, 2026-05..2026-08)"))
    L = _listing("Holo - Lugia", "9", 600.0, "Pokemon Neo Genesis - Base", condition="9")
    L.graded, L.grader, L.grade = True, "PSA", "PSA 9"
    sc = pl.Scanner(_settings())
    d = sc.process_listing(L, idx, "neo genesis", pl.KIND_SLAB)
    assert d is not None and d.tcg_reference == 1000.0 and d.status == "OK"
    raw = _listing("Holo - Lugia", "9", 600.0, "Pokemon Neo Genesis - Base")
    assert sc.process_listing(raw, idx, "neo genesis", pl.KIND_RAW) is None  # solta: sem preço, sem deal


# --- 5. slab/LP reverse e 1st edition: página da variante ----------------------------------

def test_reverse_slab_uses_the_reverse_page(monkeypatch, tmp_path):
    search = (FIX / "pc_search_charmander_evolutions_9.html").read_text(encoding="utf-8")
    fetched = []

    def fake(url, cache_dir=None):
        fetched.append(url)
        if "search-products" in url:
            return search
        name = "pc_product_charmander_evolutions_reverse_9.html" if "reverse" in url \
            else "pc_product_charmander_evolutions_9.html"
        return (FIX / name).read_text(encoding="utf-8")

    import datetime as dt
    monkeypatch.setattr(pc, "fetch_page", fake)
    monkeypatch.setattr(pc, "_today", lambda: dt.date(2026, 11, 16))  # data da captura
    from comc_scanner.grading import parse_grade
    ref = pc.graded_reference("Charmander", "009/108", "XY - Evolutions", parse_grade("PSA", "10"),
                              variants=frozenset({"reverse"}))
    assert ref is not None and "reverse" in ref.url and ref.price > 300  # comum ≈ US$116
    assert "reverse" in pc.product_page_url("Charmander", "009/108", "XY - Evolutions",
                                            variants=frozenset({"reverse"}))
    assert "reverse" not in pc.product_page_url("Charmander", "009/108", "XY - Evolutions")


def test_grading_search_uses_the_pricecharting_console_name(monkeypatch):
    """Modo grading buscava "SM Base Set"/"… Trainer Gallery" — nomes que o PC não tem."""
    urls = []
    monkeypatch.setattr(pc, "fetch_page", lambda url, cache_dir=None: urls.append(url) or "")
    for card, num, set_name in (("Umbreon GX", "142/149", "SM Base Set"),
                                ("Charizard V", "TG04/TG30", "SWSH09: Brilliant Stars Trainer Gallery")):
        assert pc.grading_snapshot(card, num, set_name, ()) is None
    assert "Sun%20%26%20Moon" in urls[0] and "SM%20Base" not in urls[0]
    assert "TG04" in urls[1] and "Trainer" not in urls[1]


# --- 6. falha da COMC ≠ fim do set ----------------------------------------------------------

CHALLENGE = "<html><head><title>Just a moment...</title></head><body>challenge</body></html>"


def _scraper(monkeypatch, fetch):
    sc = cs.ComcScraper(Settings(comc_request_delay_s=0.0))
    monkeypatch.setattr(sc, "_fetch_html", fetch)
    monkeypatch.setattr(cs.random, "uniform", lambda a, b: 0.0)
    monkeypatch.setattr(cs.time, "sleep", lambda s: None)
    return sc


def test_unsolved_cloudflare_page_is_a_block_not_an_empty_set(monkeypatch):
    sc = _scraper(monkeypatch, lambda url: CHALLENGE)
    with pytest.raises(ComcBlockedError):
        list(sc.iter_listings(None, era_path="1999/X"))
    empty = '<div class="searchResultsStats">Listings 0</div>'
    sc = _scraper(monkeypatch, lambda url: empty)
    assert list(sc.iter_listings(None, era_path="1999/X")) == []  # vazio de verdade


def test_transient_page_error_is_retried_once(monkeypatch):
    real = (FIX / "comc_real_capture.html").read_text(encoding="utf-8")
    calls = []

    def flaky(url):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError("net::ERR_CONNECTION_RESET")
        return real
    sc = _scraper(monkeypatch, flaky)
    assert len(list(sc.iter_listings(None, era_path="1999/X"))) == 1
    assert sc.incomplete is None


class _Fake:
    behaviour = staticmethod(lambda self: iter(()))
    incomplete = None

    def __init__(self, settings):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_listings(self, search_term=None, era_path=None, max_pages=0, graded=False):
        yield from type(self).behaviour(self)


def _scan(tmp_path, monkeypatch, behaviour, n_sets=1, **over):
    s = _settings(tmp_path, scan_slabs=False, **over)
    sets = [(TcgSet(group_id=i, name=f"Set {i}", abbreviation="", year=2023, era="recent"), "", f"s{i}")
            for i in range(n_sets)]
    monkeypatch.setattr(pl, "ComcScraper", type("F", (_Fake,), {"behaviour": staticmethod(behaviour)}))
    monkeypatch.setattr(pl.Scanner, "_targets", lambda self, era: sets)
    monkeypatch.setattr(pl.Scanner, "_fetch_set_data",
                        lambda self, ts: ([_prod(1, "Mew", "1")], [_price(1, "Normal", 10.0)]))
    return pl.Scanner(s)


def test_truncated_set_is_counted(tmp_path, monkeypatch):
    def broken(self):
        self.incomplete = "net::ERR"
        return iter(())
    sc = _scan(tmp_path, monkeypatch, broken)
    sc.run_scan("recent", "t")
    assert sc.stats["comc_errors"] == 1
    payload = json.loads((tmp_path / "comc_deals_t_latest.json").read_text(encoding="utf-8"))
    assert payload["funnel"]["comc_errors"] == 1


def test_three_blocked_sets_mark_the_run_aborted(tmp_path, monkeypatch):
    def blocked(self):
        raise ComcBlockedError("cf")
        yield  # noqa
    sc = _scan(tmp_path, monkeypatch, blocked, n_sets=5)
    sc.run_scan("recent", "t")
    assert sc.aborted is True and sc.stats["comc_aborted"] == 1  # exit 2 no CLI


# --- 7. fonte de preço fora do ar ------------------------------------------------------------

def test_reference_outage_overwrites_the_stale_latest(tmp_path, monkeypatch):
    latest = tmp_path / "comc_deals_t_latest.json"
    latest.write_text('{"deals": [{"card": "velha"}]}', encoding="utf-8")
    sc = pl.Scanner(_settings(tmp_path))

    def down(self, force=False):
        raise RuntimeError("TCGCSV request failed after retries")
    monkeypatch.setattr(type(sc.client), "groups", down)
    with pytest.raises(RuntimeError):
        sc.run_scan("recent", "t")
    payload = json.loads(latest.read_text(encoding="utf-8"))
    assert payload["deals"] == [] and payload["funnel"]["reference_errors"] == 1


def test_set_without_any_price_source_is_counted(tmp_path, monkeypatch):
    sc = _scan(tmp_path, monkeypatch, lambda self: iter(()))
    monkeypatch.setattr(pl.Scanner, "_fetch_set_data", lambda self, ts: (None, None))
    sc.run_scan("recent", "t")
    assert sc.stats["sets_without_reference"] == 1


def test_coverage_of_all_groups_is_kept(monkeypatch, tmp_path):
    """`--group all`: grupos da mesma era sobrescreviam a cobertura uns dos outros."""
    sc = pl.Scanner(_settings(tmp_path))
    groups = [{"groupId": 1, "name": "Set Sem Caminho A", "publishedOn": "2010-01-01"},
              {"groupId": 2, "name": "Set Sem Caminho B", "publishedOn": "2010-01-01"}]
    monkeypatch.setattr(type(sc.client), "groups", lambda self, force=False: groups)
    for name in ("Set Sem Caminho A", "Set Sem Caminho B"):
        sc.settings.set_allowlist = (name,)
        sc._targets("middle")
    assert sc.reporter.coverage["middle"]["without_validated_path"] == \
        ["Set Sem Caminho A", "Set Sem Caminho B"]


def test_allowlist_entry_unknown_to_the_price_source_is_reported(monkeypatch, tmp_path):
    sc = pl.Scanner(_settings(tmp_path, set_allowlist=("Nome Digitado Errado",)))
    monkeypatch.setattr(type(sc.client), "groups", lambda self, force=False: [])
    sc._targets("all")
    assert "Nome Digitado Errado" in sc.reporter.coverage["all"]["without_validated_path"]
