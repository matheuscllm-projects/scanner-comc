"""Rodada B 2026-12-23: carta com padrão de bola e carta de set irmão não carregado nunca saem
com o preço de outro produto."""
import datetime as dt

import pytest

from comc_scanner import matcher
from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.config import Settings
from comc_scanner.grading import parse_grade
from comc_scanner.normalize import normalize_set
from comc_scanner.saved_pages import SavedPages
from comc_scanner.segments import TcgSet
from comc_scanner.tcg_index import TcgIndex
from tests.test_revisao_2026_12_22 import CATALOG, _Fake, _listing, _price, _prod, _settings

PRE = "SV: Prismatic Evolutions"
HINT = "Pokemon Scarlet  Violet - Prismatic Evolutions - Base"
URL = "https://www.pricecharting.com/game/pokemon-prismatic-evolutions/eevee-74"


# --- 1. padrão de bola ------------------------------------------------------------------------

@pytest.mark.parametrize("text,token", [
    ("Eevee (Master Ball Pattern)", "master ball"),
    ("Eevee (Poke Ball Pattern)", "poke ball"),
    ("Eevee (Poké Ball Pattern)", "poke ball"),
    ("Eevee (Pokeball Pattern)", "poke ball"),
    ("Eevee (Master Ball Foil)", "master ball"),
    ("Eevee (Poke Ball Foil)", "poke ball"),
    ("Eevee (Master Ball)", "master ball"),
    ("Eevee [Poke Ball] #74", "poke ball"),
    ("Eevee Masterball Holo 074/131", "master ball"),
    ("Eevee Master-Ball Reverse Holo", "master ball"),
    ("Pokemon Scarlet Violet - 151 sv2a - Base - Japanese Master Ball Mirror Foil", "master ball"),
    ("Pokemon Scarlet Violet - 151 sv2a - Base - Japanese Poke Ball Mirror Foil", "poke ball"),
    ("Pikachu (Friend Ball Pattern)", "friend ball"),
])
def test_ball_pattern_is_a_variant(text, token):
    assert pc.pattern_tokens(text, "Eevee") == {token}


@pytest.mark.parametrize("text", [
    "Eevee", "Eevee (Reverse Holofoil)", "Master Ball", "Poke Ball", "Poké Ball 137/165",
    "Master Ball Pokemon Scarlet  Violet - Temporal Forces - Base - Reverse Foil",
    "Master Ball Reverse Foil", "Electrode Ball Lightning Holo"])
def test_plain_card_and_ball_trainers_have_no_ball_token(text):
    name = next((n for n in ("Master Ball", "Poke Ball", "Poké Ball") if text.startswith(n)), "Eevee")
    assert not pc.pattern_tokens(text, name)


def _site(monkeypatch, *titles, slug="eevee-74"):
    """Busca com só a página comum; cada venda custa 100, 101, …"""
    rows = "".join(
        f'<tr id="ebay-{i}"><td class="date">2026-12-01</td><td class="title">{t}</td>'
        f'<td class="numeric"><span class="js-price">${100 + i}.00</span></td></tr>'
        for i, t in enumerate(titles))
    body = (f'<html><!--{"x" * 2000}--><a id="dropdown_selected_currency">USD</a><link rel="canonical" href="https://www.pricecharting.com/game/pokemon-prismatic-evolutions/{slug}">'
            f'<div class="completed-auctions-graded"><table>{rows}</table></div></body></html>')
    search = f'<a href="https://www.pricecharting.com/game/pokemon-prismatic-evolutions/{slug}">x</a>'
    monkeypatch.setattr(pc, "fetch_page", lambda url, cache_dir=None: search if "search-products" in url else body)
    monkeypatch.setattr(pc, "_today", lambda: dt.date(2026, 12, 20))
    return body


@pytest.mark.parametrize("name", ["Eevee (Master Ball Pattern)", "Eevee (Poke Ball Pattern)",
                                  "Eevee (Master Ball Foil)"])
@pytest.mark.parametrize("extra", [frozenset(), frozenset({"reverse"})])
def test_ball_pattern_never_uses_the_common_page(monkeypatch, name, extra):
    """A mesma página serve à "Eevee" (comum ou reverse) em todas as consultas, então o vazio da
    carta com padrão vem do padrão, não de uma página que não servia a ninguém."""
    rev = " Reverse Holo" if extra else ""
    _site(monkeypatch, *[f"Eevee 074/131{rev}{end}" for end in (" PSA 10", " LP", "") for _ in range(4)],
          slug="eevee-reverse-holo-74" if extra else "eevee-74")
    grade = parse_grade("PSA", "10")

    def lookups(card):
        args = (card, "074/131", PRE)
        snap = pc.grading_snapshot(*args, (grade,), variants=extra)
        return [pc.product_page_url(*args, variants=extra), pc.graded_reference(*args, grade, variants=extra),
                pc.raw_condition_reference(*args, variants=extra), pc.raw_plausibility(*args, variants=extra),
                snap and snap.refs[grade.key]]
    assert all(lookups("Eevee"))
    assert lookups(name) == [None] * 5


def test_ball_pattern_never_uses_the_saved_common_page(monkeypatch, tmp_path):
    body = _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    (tmp_path / "eevee.html").write_text(body, encoding="utf-8")
    pages = SavedPages(tmp_path)
    grade = parse_grade("PSA", "10")
    assert pc.graded_reference("Eevee", "074/131", PRE, grade, pages=pages).n_sales == 4
    name = "Eevee (Master Ball Pattern)"
    assert pc.graded_reference(name, "074/131", PRE, grade, pages=pages) is None
    assert pc.grading_snapshot(name, "074/131", PRE, (grade,), pages=pages) is None
    assert pages.asked == {}  # não pede para salvar uma página que não serviria


def test_common_card_keeps_its_page_without_the_ball_sales(monkeypatch):
    """Vizinho bom: a carta comum segue com a página dela; venda da bola não entra na conta."""
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 3, "Eevee Master Ball Pattern PSA 10",
          "Eevee 074/131 Master Ball PSA 10", "Eevee Pokeball Prismatic PSA 10")
    ref = pc.graded_reference("Eevee", "074/131", PRE, parse_grade("PSA", "10"))
    assert (ref.url, ref.n_sales, ref.price) == (URL, 3, 101.0)


def test_trainer_named_after_a_ball_keeps_its_page(monkeypatch):
    _site(monkeypatch, *["Pokemon Master Ball 153/162 PSA 10"] * 3, slug="master-ball-153")
    ref = pc.graded_reference("Master Ball", "153/162", PRE, parse_grade("PSA", "10"))
    assert ref.n_sales == 3


def _slab(tmp_path, name, hint=HINT):
    idx = TcgIndex()
    idx.add_group(1, PRE, "PRE", [_prod(1, "Eevee", "074/131"), _prod(2, "Eevee (Master Ball Pattern)", "074/131")],
                  [_price(1, "Holofoil", 5.0), _price(2, "Holofoil", 80.0)])
    L = _listing(name, "74", 40.0, hint, condition="Graded")
    L.graded, L.grade = True, "PSA 10"
    sc = pl.Scanner(_settings(tmp_path))
    return sc, sc.process_listing(L, idx, normalize_set(PRE), pl.KIND_SLAB, era="modern"), L


def test_slab_with_ball_pattern_goes_to_review(monkeypatch, tmp_path):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    sc, deal, L = _slab(tmp_path, "Eevee (Master Ball Pattern)")
    assert deal is None and L.url in sc.reporter.unpriced
    sc, deal, L = _slab(tmp_path, "Eevee")
    assert deal is not None and deal.tcg_reference == 101.5


def test_ball_offer_on_the_common_product_is_flagged():
    """Catálogo só com a carta comum: a oferta da bola sai marcada para conferir."""
    idx = TcgIndex()
    idx.add_group(1, PRE, "PRE", [_prod(1, "Eevee", "074/131")], [_price(1, "Holofoil", 50.0)])
    deal = matcher.match(_listing("Eevee", "74", 20.0, HINT + " - Master Ball Mirror Foil"), idx, Settings(),
                         context_set_key=normalize_set(PRE))
    assert "master ball só na oferta" in deal.ref_variant_issue
    deal = matcher.match(_listing("Eevee", "74", 20.0, HINT), idx, Settings(), context_set_key=normalize_set(PRE))
    assert deal.ref_variant_issue == ""


# --- 2. set irmão não carregado ---------------------------------------------------------------

def _run(tmp_path, monkeypatch, sets, page):
    """Um run com ``sets`` = {nome: preço do Charizard 4}; a vitrine do 1º set traz ``page``."""
    class F(_Fake):
        def iter_listings(self, search_term=None, era_path=None, max_pages=0, graded=False):
            if era_path == "1999/s0" and not graded:
                yield 1, page
    tss = [TcgSet(group_id=i, name=n, abbreviation="", year=1999, era="vintage") for i, n in enumerate(sets)]
    monkeypatch.setattr(pl, "ComcScraper", F)
    monkeypatch.setattr(pl.Scanner, "_targets", lambda self, era: [(t, "1999", f"s{t.group_id}") for t in tss])
    monkeypatch.setattr(pl.Scanner, "_fetch_set_data", lambda self, t: (
        [_prod(t.group_id + 1, "Charizard", "4", "Holo Rare")],
        [_price(t.group_id + 1, "Holofoil", sets[t.name])]))
    sc = pl.Scanner(_settings(tmp_path))
    best = sc.run_scan("vintage", "t")
    return sc, {d.listing.item_id: d.tcg_reference for d in [*best.qualifying(), *best.low_conf()]}


def _char(item_id, hint, price=100.0, **kw):
    return _listing("Charizard", "4", price, hint, item_id=item_id, **kw)


JUNGLE = [_char(f"j{i}", "Pokemon Jungle - Base") for i in range(9)]
BS2 = _char("bs2", "Pokemon Base Set 2 - Base")


@pytest.mark.parametrize("sets,own", [
    ({"Jungle": 400.0, "Base Set": 900.0}, JUNGLE),  # herdava o Base Set, carregado por outro caminho
    ({"Base Set": 900.0}, [_char(f"b{i}", "Pokemon Base Set - Base") for i in range(9)])])  # sumia calada
def test_listing_of_an_unloaded_sibling_set_goes_to_review(tmp_path, monkeypatch, sets, own):
    sc, refs = _run(tmp_path, monkeypatch, sets, [*own, BS2])
    assert "bs2" not in refs
    assert "Pokemon Base Set 2" in sc.reporter.unpriced[BS2.url]["set"]
    assert "set" in sc.reporter.unpriced[BS2.url]["unpriced_reason"]
    assert sc.stats["skip_other_set"] == 1
    assert refs[own[0].item_id] == next(iter(sets.values()))  # as do próprio set seguem iguais


def test_loaded_sibling_keeps_its_own_price(tmp_path, monkeypatch):
    bs = _char("bs", "Pokemon Base Set - Base")
    sc, refs = _run(tmp_path, monkeypatch, {"Jungle": 400.0, "Base Set": 900.0, "Base Set 2": 300.0},
                    [*JUNGLE, bs, *[_char(f"k{i}", "Pokemon Jungle - Base") for i in range(3)], BS2])
    assert refs["bs"] == 900.0 and refs["bs2"] == 300.0
    assert not sc.stats["skip_other_set"]


def test_sibling_listing_out_of_the_basic_filters_is_not_listed(tmp_path, monkeypatch):
    """Condição fora do escopo continua descartada: a lista de conferir não incha."""
    played = _char("p", "Pokemon Base Set 2 - Base", condition="HP")
    sc, refs = _run(tmp_path, monkeypatch, {"Jungle": 400.0, "Base Set": 900.0}, [*JUNGLE, played])
    assert "p" not in refs and played.url not in sc.reporter.unpriced


def test_every_catalog_set_is_recognised_as_its_own(tmp_path):
    """Com o catálogo inteiro carregado, nenhuma carta passa a "conferir" por engano."""
    from comc_scanner.comc_scraper import _deslug
    names = [n for n, i in CATALOG.items() if i.get("slug")]
    idx = pl.Scanner._index_of_names(names)
    sc = pl.Scanner(_settings(tmp_path))
    for name in names:
        for suffix in ("", " - Reverse Foil", " - 1st Edition"):
            hint = _deslug(CATALOG[name]["slug"]) + suffix
            for ctx in (name, "Jungle"):
                owner = idx.resolve_set(hint, normalize_set(ctx))
                if owner:  # o dono certo é o próprio set, não o que o código escolheu
                    assert owner == normalize_set(name), (name, hint, ctx, owner)
                if owner or ctx == name:  # sem dono e fora da vitrine dele: sempre foi "outro set"
                    assert sc._belongs(name, hint), (name, hint, ctx)
