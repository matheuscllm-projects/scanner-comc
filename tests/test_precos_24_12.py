"""24/12/2026: carimbo junto da bola, Trainer com nome de bola, bola fora da lista e "Base Set II"."""
import pytest

from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.comc_scraper import _apply_variation
from comc_scanner.grading import parse_grade
from comc_scanner.models import ComcListing
from comc_scanner.normalize import normalize_set
from tests.test_precos_rodada_b_2312 import HINT, JUNGLE, PRE, _char, _run, _site
from tests.test_precos_rodada_b_r2_2312 import MASTER, _process, _to_check

PSA10 = parse_grade("PSA", "10")
KINDS = pytest.mark.parametrize("kind", [pl.KIND_RAW, pl.KIND_SLAB])


def _doubt(deal) -> bool:
    return deal is None or deal.status == "MATCH_REVIEW"


# --- 1. carimbo e "Black Star": só saem do texto junto de staff/prerelease ou de promo ---------------

@pytest.mark.parametrize("name,product", [
    ("Eevee (Master Ball Stamped)", MASTER), ("Eevee (Master Ball) (Stamped)", MASTER), ("Eevee (Master Ball Pattern) (Stamped)", MASTER),
    ("Eevee (Master Ball Black Star)", MASTER), ("Eevee (Energy Symbol Stamped)", "Eevee (Energy Symbol Pattern)"),
    ("Eevee (Stamped)", "Eevee"), ("Eevee", "Eevee (Stamped)"), (MASTER, "Eevee (Master Ball Pattern) (Pokemon League)"),
    (MASTER, "Eevee (Master Ball Pattern) (Stamped)")])
def test_second_print_never_leaves_clean(monkeypatch, tmp_path, name, product):
    _site(monkeypatch)
    listing = ComcListing(raw_name=name, price=1.0, url="u")
    _apply_variation(listing)                     # a mesma leitura do site
    assert _doubt(_process(tmp_path, {product: 80.0}, name=name, variation=listing.variation)[1])


@pytest.mark.parametrize("name,product", [
    ("Eevee (Staff Stamp)", "Eevee (Staff)"), ("Eevee (Prerelease Stamped)", "Eevee (Prerelease)"), ("Eevee (Staff)", "Eevee (Staff Stamped)"),
    ("Eevee (Black Star Promo)", "Eevee"), ("Eevee (Stamped)", "Eevee (Stamped)"), ("Eevee (Master Ball Pattern) (Pokemon League)",) * 2])
def test_same_print_on_both_sides_stays_clean(monkeypatch, tmp_path, name, product):
    _site(monkeypatch)
    listing = ComcListing(raw_name=name, price=1.0, url="u")
    _apply_variation(listing)
    deal = _process(tmp_path, {product: 80.0}, name=name, variation=listing.variation)[1]
    assert deal.tcg_reference == 80.0 and not deal.ref_variant_issue and not deal.card_variation


# --- 2. Trainer com nome de bola ---------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Eevee - Master Ball", "Master Ball Eevee", "Eevee Master Ball", "Master Ball - Eevee"])
@KINDS
def test_pokemon_beside_the_ball_is_not_the_trainer(monkeypatch, tmp_path, name, kind):
    _site(monkeypatch, *["Master Ball 074/131 PSA 10"] * 4, slug="master-ball-74")
    _to_check(*_process(tmp_path, {"Master Ball": 80.0}, name=name, kind=kind))


def test_pokemon_sales_stay_out_of_the_trainer_page(monkeypatch):
    good = ["2025 Pokemon Prismatic Evolutions Master Ball 074/131 PSA 10", "Pokemon TCG Master Ball PSA 10 GEM MINT", "Master Ball #74 PSA 10"]
    _site(monkeypatch, *["Eevee 074/131 Master Ball PSA 10", "Eevee Master Ball PSA 10", "PSA 10 Master Ball Eevee"], *good, slug="master-ball-74")
    page = pc.fetch_page("page")
    assert [s["title"] for s in pc._card_sales(page, "Master Ball", PRE)] == good


# --- 3. bola fora da lista ---------------------------------------------------------------------------

@KINDS
def test_glued_unlisted_ball_is_not_the_common_card(monkeypatch, tmp_path, kind):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    _to_check(*_process(tmp_path, {"Eevee": 80.0}, name="Eevee Gigatonball", kind=kind))
    _to_check(*_process(tmp_path, {"Eevee": 80.0}, hint=f"{HINT} - Gigatonball Mirror Foil", kind=kind))


@pytest.mark.parametrize("name", ["Light Ball", "Iron Ball", "Smoke Ball", "Team Plasma Ball", "Maxies Hidden Ball Trick"])
def test_card_named_after_an_unlisted_ball_keeps_its_price(monkeypatch, tmp_path, name):
    _site(monkeypatch)
    assert not pc.has_pattern(name) and not pc.pattern_tokens(f"2025 Pokemon {name} PSA 10", name)
    assert _process(tmp_path, {name: 80.0}, name=name)[1].tcg_reference == 80.0
    if name.endswith("Ball"):
        _to_check(*_process(tmp_path, {name: 80.0}, name=f"Eevee {name}"))


def test_glued_master_ball_picks_its_own_product(monkeypatch, tmp_path):
    _site(monkeypatch)
    deal = _process(tmp_path, {"Eevee": 5.0, MASTER: 80.0}, hint=f"{HINT} - Masterball")[1]
    assert deal.tcg_reference == 80.0


# --- 4. "Base Set II" é o Base Set 2 -----------------------------------------------------------------

def test_base_set_ii_never_takes_the_base_set_price(tmp_path, monkeypatch):
    ii = _char("ii", "Pokemon Base Set II - Base")
    sc, refs = _run(tmp_path, monkeypatch, {"Jungle": 400.0, "Base Set": 900.0}, [*JUNGLE, ii])
    assert "ii" not in refs and ii.url in sc.reporter.unpriced
    assert normalize_set("Pokemon Base Set II - Base") == "pokemon base set 2 base" and normalize_set("Base Set") == "base set"


# --- 5. releitura: a versão só no set da oferta, só no produto e só na página que deu o preço --------

def _flagged(deal) -> bool:
    """Saiu para conferir PELA VERSÃO: um None (filtro de preço, sem venda) não provaria nada."""
    assert deal is not None
    return deal.status == "MATCH_REVIEW" and any(r.startswith(("versão-especial", "impressão≠ref")) for r in deal.review_reasons)


ALL = pytest.mark.parametrize("kind,condition", [(pl.KIND_RAW, "NM"), (pl.KIND_RAW, "LP"), (pl.KIND_SLAB, "NM")], ids=["nm", "lp", "slab"])


def _deal(monkeypatch, tmp_path, product, kind, condition, name="Eevee", slug="eevee-74", number="74", **offer):
    """O deal de uma oferta a US$ 50, com quatro vendas a ~US$ 100 da condição dela na página ``slug``."""
    base = pc.clean_card_name(product)
    _site(monkeypatch, *[f"{base} PSA 10" if kind == pl.KIND_SLAB else f"{base} Lightly Played LP"] * 4, slug=slug)
    listing = ComcListing(raw_name=name, price=1.0, url="u")
    _apply_variation(listing)
    return _process(tmp_path, {product: 80.0}, name=name, variation=listing.variation, kind=kind, condition=condition,
                    number=number, price=50.0, lp_with_reference=True, **offer)[1]


@pytest.mark.parametrize("tail", ["Stamped", "Pokemon League", "Pokemon Center Stamped", "Prize Pack", "Winner", "Snowflake",
                                  "Cracked Ice Holo"])
@ALL
def test_print_only_in_the_offer_set_never_leaves_clean(monkeypatch, tmp_path, tail, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", kind, condition, hint=f"{HINT} - {tail}"))


@pytest.mark.parametrize("tail", ["Stamped", "Pokemon League", "Prize Pack"])
@ALL
def test_print_in_a_set_name_without_the_base_segment(monkeypatch, tmp_path, tail, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", kind, condition, hint=f"{HINT[:-7]} - {tail}"))


@pytest.mark.parametrize("qualifier", ["Stamped", "Shadowless", "Pokemon Center Exclusive", "Red Cheeks", "Prize Pack", "Pokemon League"])
@ALL
def test_qualifier_only_in_the_product_never_leaves_clean(monkeypatch, tmp_path, qualifier, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, f"Eevee ({qualifier})", kind, condition))


@pytest.mark.parametrize("name", ["Eevee Stamped", "Eevee (Stamped)", "Eevee (Red Cheeks)", "Eevee Pokemon League"])
@ALL
def test_qualifier_only_in_the_offer_never_leaves_clean(monkeypatch, tmp_path, name, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", kind, condition, name=name))


@pytest.mark.parametrize("name", ["Eevee (Stamped)", "Eevee (Red Cheeks)"])
@pytest.mark.parametrize("kind,condition", [(pl.KIND_RAW, "LP"), (pl.KIND_SLAB, "NM")], ids=["lp", "slab"])
def test_sales_page_of_the_common_card_does_not_price_another_print(monkeypatch, tmp_path, name, kind, condition):
    """Oferta e produto do TCGplayer iguais, mas o preço veio da página da carta comum."""
    assert _flagged(_deal(monkeypatch, tmp_path, name, kind, condition, name=name))


@pytest.mark.parametrize("product,name,tail,slug", [
    ("Eevee", "Eevee", "", "eevee-74"), ("Eevee (74)", "Eevee", "", "eevee-74"), ("Eevee (Full Art)", "Eevee", "", "eevee-74"),
    ("Eevee", "Eevee", " - Holo Foil", "eevee-74"), ("Eevee (Secret)", "Eevee", " - Secret Rare", "eevee-74"),
    ("Professor's Research (Professor Oak)", "Professors Research", "", "professor%27s-research-74"),
    ("Eevee", "Eevee", " - Black Star Promo", "eevee-74"), ("Unfair Stamp", "Unfair Stamp", "", "unfair-stamp-74")])
@ALL
def test_plain_offer_stays_clean(monkeypatch, tmp_path, product, name, tail, slug, kind, condition):
    deal = _deal(monkeypatch, tmp_path, product, kind, condition, name=name, slug=slug, hint=HINT + tail)
    if "Promo" in tail and (condition == "LP" or kind == pl.KIND_SLAB):
        assert deal is None                                     # venda sem "promo" não serve de referência
        return
    assert deal is not None and not deal.card_variation and not deal.ref_variant_issue
    assert deal.status != "MATCH_REVIEW", deal.review_reasons


@pytest.mark.parametrize("words", ["GEM MT", "Near Mint", "Low Pop", "Free Shipping", "Lightly Played", "Pack Fresh Investment", "Wow!"])
def test_seller_words_do_not_drop_the_trainer_sale(monkeypatch, words):
    titles = [f"Pokemon Master Ball 074/131 {words} PSA 10", f"{words} Master Ball PSA 10"]
    _site(monkeypatch, *titles, slug="master-ball-74")
    assert [s["title"] for s in pc._card_sales(pc.fetch_page("page"), "Master Ball", PRE)] == titles


@pytest.mark.parametrize("title", ["Eevee Master Ball GEM MT PSA 10", "Master Ball Sprigatito PSA 10", "Farfetch'd Master Ball PSA 10",
                                   "Flabébé Master Ball PSA 10", "Mr. Mime Master Ball PSA 10", "Ho-Oh Master Ball PSA 10",
                                   "Rocket's Master Ball PSA 10", "Rockets Master Ball PSA 10", "Hisuian Master Ball PSA 10",
                                   "Pecharunt Low Pop Master Ball PSA 10", "Iron Valiant Master Ball PSA 10"])
def test_another_card_with_seller_words_still_stays_out(monkeypatch, title):
    _site(monkeypatch, title, slug="master-ball-74")
    assert pc._card_sales(pc.fetch_page("page"), "Master Ball", PRE) == []
