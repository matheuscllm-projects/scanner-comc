"""24/12/2026: carimbo junto da bola, Trainer com nome de bola, bola fora da lista e "Base Set II"."""
import json

import pytest

from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.comc_scraper import _apply_variation
from comc_scanner.grading import parse_grade
from comc_scanner.models import ComcListing
from comc_scanner.normalize import normalize_set
from comc_scanner.tcg_index import TcgIndex
from tests.test_precos_rodada_b_2312 import HINT, JUNGLE, PRE, _char, _run, _site
from tests.test_precos_rodada_b_r2_2312 import MASTER, _price, _process, _prod, _settings, _to_check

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


# --- 6. todo campo da oferta conta (título, set, etiqueta, descrição) ------------------------------

SALES = pytest.mark.parametrize("title", [
    "Master Ball (Eevee) PSA 10", "Master Ball [Pikachu] PSA 10", "Master Ball (Ho-Oh) PSA 10", "(Eevee) Master Ball PSA 10",
    "Brock Master Ball PSA 10", "Iono Master Ball PSA 10", "Brocks Master Ball PSA 10", "Master Ball (Iono) PSA 10",
    "Master Ball [Misty's] PSA 10"])


@SALES
def test_other_card_between_brackets_or_owned_by_a_trainer_stays_out(monkeypatch, title):
    _site(monkeypatch, title, slug="master-ball-74")
    assert pc._card_sales(pc.fetch_page("page"), "Master Ball", PRE) == []


@pytest.mark.parametrize("title", ["Master Ball [Holo] PSA 10", "Master Ball (Prismatic Evolutions) PSA 10",
                                   "Pokemon Master Ball (Low Pop) #074 [GEM MT] PSA 10"])
def test_brackets_without_another_card_keep_the_sale(monkeypatch, title):
    _site(monkeypatch, title, slug="master-ball-74")
    assert len(pc._card_sales(pc.fetch_page("page"), "Master Ball", PRE)) == 1


def test_owner_that_is_the_card_itself_keeps_the_sale(monkeypatch):
    _site(monkeypatch, "Brock's Nest Ball PSA 10", "Brocks Nest Ball PSA 10", slug="brock%27s-nest-ball-74")
    assert len(pc._card_sales(pc.fetch_page("page"), "Brock's Nest Ball", PRE)) == 2


PRINTS = ["Stamped", "Pokemon League", "Prize Pack", "Red Cheeks", "Snowflake"]


@pytest.mark.parametrize("label", [f"PSA 10 {p}" for p in PRINTS] + ["PSA 10 GEM MT Stamped"])
def test_print_only_in_the_slab_label_never_leaves_clean(monkeypatch, tmp_path, label):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", pl.KIND_SLAB, "NM", label=label))


@pytest.mark.parametrize("p", ["Stamped", "Red Cheeks"])
def test_label_and_product_agree_but_the_page_is_the_common_one(monkeypatch, tmp_path, p):
    deal = _deal(monkeypatch, tmp_path, f"Eevee ({p})", pl.KIND_SLAB, "NM", label=f"PSA 10 {p}")
    assert _flagged(deal) and "página de vendas" in deal.card_variation


@pytest.mark.parametrize("label", ["PSA 10 GEM MT", "CGC 10 Gem Mint", "CGC 10 Pristine", "BGS 9.5 GEM MINT", "BGS 10 Black Label",
                                   "PSA 6 EX‑MT", "CGC 8.5 NM/Mint+", "MNT 8.5 NMNT‑MNT+", "CGC 4.5 VG/EX+", "CGC 5 Excellent",
                                   "CGC 3 Very Good", "SGC 8 NM/Mt", "PSA 1 PR", "PSA 1.5 FR", "PSA 2 GOOD", "TAG 10 Pristine",
                                   "PSA 10 GEM MT Illustration Rare"])
def test_grade_words_are_not_a_print(monkeypatch, tmp_path, label):
    deal = _deal(monkeypatch, tmp_path, "Eevee", pl.KIND_SLAB, "NM", label=label)
    assert deal is not None and not deal.card_variation and deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("name", ["Snowflake Eevee", "Eevee Red Cheeks", "Eevee [Snowflake]", "Winner - Eevee"])
@ALL
def test_extra_word_in_the_title_never_leaves_clean(monkeypatch, tmp_path, name, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", kind, condition, name=name))


@pytest.mark.parametrize("prefix", ["Holo", "Full Art", "Art Rare", "Secret", "Super Rare", "Alternate Art", "Special Art Rare",
                                    "Illustration Rare", "Hyper Rare"])
@ALL
def test_art_and_rarity_before_the_name_stay_clean(monkeypatch, tmp_path, prefix, kind, condition):
    deal = _deal(monkeypatch, tmp_path, "Eevee", kind, condition, name=f"{prefix} - Eevee")
    assert deal is not None and not deal.card_variation and deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("p", ["Stamped", "Prize Pack", "Pokemon League"])
def test_print_in_the_offer_set_matches_the_product(monkeypatch, tmp_path, p):
    """O carimbo só no set da oferta casa com o produto "(Stamped)". LP e slab seguem em conferir: a página é a da comum."""
    deal = _deal(monkeypatch, tmp_path, f"Eevee ({p})", pl.KIND_RAW, "NM", hint=f"{HINT} - {p}")
    assert deal is not None and not deal.ref_variant_issue and not deal.card_variation
    assert deal.status == "OK", deal.review_reasons


RARITIES = ["Illustration Rare", "Special Illustration Rare", "Ultra Rare", "Uncommon", "Trainer Gallery"]


@pytest.mark.parametrize("rarity", RARITIES)
@pytest.mark.parametrize("where", ["set", "produto", "nome"])
@ALL
def test_rarity_is_not_a_print(monkeypatch, tmp_path, rarity, where, kind, condition):
    product, name, hint = {"set": ("Eevee", "Eevee", f"{HINT} - {rarity}"), "produto": (f"Eevee ({rarity})", "Eevee", HINT),
                           "nome": ("Eevee", f"Eevee ({rarity})", HINT)}[where]
    deal = _deal(monkeypatch, tmp_path, product, kind, condition, name=name, hint=hint)
    assert deal is not None and not deal.card_variation and deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("text", ["Illustration Rare Stamped", "Ultra Rare Snowflake", "Trainer Gallery Stamped", "Illustration Contest"])
@pytest.mark.parametrize("where", ["set", "produto", "nome"])
@ALL
def test_print_beside_the_rarity_still_counts(monkeypatch, tmp_path, text, where, kind, condition):
    product, name, hint = {"set": ("Eevee", "Eevee", f"{HINT} - {text}"), "produto": (f"Eevee ({text})", "Eevee", HINT),
                           "nome": ("Eevee", f"Eevee ({text})", HINT)}[where]
    assert _flagged(_deal(monkeypatch, tmp_path, product, kind, condition, name=name, hint=hint))


# --- 7. `--group all`: a mesma oferta não sai como oportunidade e como "sem preço" ------------------

BS2 = _char("bs2", "Pokemon Base Set 2 - Base")


def _two_groups(tmp_path, own_first, price):
    sc = pl.Scanner(_settings(tmp_path, raw_plausibility=False))
    idx = TcgIndex()
    idx.add_group(1, "Base Set 2", "X", [_prod(1, "Charizard", "4", "Holo Rare")], [_price(1, "Holofoil", price)])
    deals = []
    for own in (own_first, not own_first):
        deals.append(sc.process_listing(BS2, idx, normalize_set("Base Set 2"), pl.KIND_RAW, other_set=not own))
    best = [d for d in deals if d]
    sc.reporter.flush(best, "all", stats=sc.stats)
    saved = json.loads((sc.settings.results_dir / "comc_deals_all_latest.json").read_text(encoding="utf-8"))
    return sc, saved


@pytest.mark.parametrize("own_first", [True, False])
@pytest.mark.parametrize("price,deals", [(400.0, 1), (100.0, 0)])        # com desconto; avaliada e sem desconto
def test_offer_priced_in_its_own_group_leaves_the_unpriced_list(tmp_path, monkeypatch, own_first, price, deals):
    monkeypatch.setattr(pl, "product_page_url", lambda *a, **k: None)
    sc, saved = _two_groups(tmp_path, own_first, price)
    assert len(saved["deals"] + saved["review"]) == deals and saved["unpriced_review"] == []
    assert sc.stats["skip_other_set"] == 0


def test_other_set_counts_only_what_goes_to_review(tmp_path, monkeypatch):
    page = [*JUNGLE, _char("p", "Pokemon Base Set 2 - Base", condition="HP"), BS2]
    sc, _ = _run(tmp_path, monkeypatch, {"Jungle": 400.0, "Base Set": 900.0}, page)
    assert sc.stats["skip_other_set"] == 1 == len(sc.reporter.unpriced)


@pytest.mark.parametrize("product,name,hint", [
    ("Nightly Garbage Run (Rocket's Secret Machine)", "Nightly Garbage Run (Rocket's Secret Machine)", HINT),
    ("Nightly Garbage Run (Rocket's Secret Machine)", "Nightly Garbage Run (Rockets Secret Machine)", HINT),
    ("Nightly Garbage Run (Rocket's Secret Machine)", "Nightly Garbage Run", f"{HINT} - Rockets Secret Machine"),
    ("Erika's Invitation", "Erikas Invitation", HINT)])
def test_apostrophe_is_not_another_print(monkeypatch, tmp_path, product, name, hint):
    deal = _deal(monkeypatch, tmp_path, product, pl.KIND_RAW, "NM", name=name, hint=hint)
    assert deal is not None and not deal.card_variation and deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("kind,condition", [(pl.KIND_RAW, "NM"), (pl.KIND_SLAB, "NM")])
def test_staff_in_the_card_name_does_not_hide_the_stamp(monkeypatch, tmp_path, kind, condition):
    """O nome da carta "League Staff" não explica o "Stamped" escrito no set."""
    deal = _deal(monkeypatch, tmp_path, "League Staff", kind, condition, name="League Staff", slug="league-staff-74",
                 hint=f"{HINT} - Stamped")
    assert _flagged(deal)


# --- 8. um leitor só de qualificadores: descrição da oferta e título da venda ------------------------

DESC = "2025 Pokemon Scarlet & Violet - Prismatic Evolutions - [Base]"


@pytest.mark.parametrize("qual", ["Snowflake", "Red Cheeks", "Cracked Ice", "Stamped", "Pokemon League", "Confetti"])
@ALL
def test_print_only_in_the_description_never_leaves_clean(monkeypatch, tmp_path, qual, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", kind, condition, description=f"{DESC} - {qual} #074"))


@pytest.mark.parametrize("desc", [f"{DESC} #074", f"{DESC} #074/131", f"{DESC} - Illustration Rare #074", "2025 Pokemon SV - Prismatic Evolutions #074.1",
                                  f"{DESC} - Holo Foil #074"])
@ALL
def test_set_number_and_year_in_the_description_are_not_a_print(monkeypatch, tmp_path, desc, kind, condition):
    deal = _deal(monkeypatch, tmp_path, "Eevee", kind, condition, description=desc)
    assert deal is not None and not deal.card_variation and deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("qual", ["Stamped", "Pokemon League", "Snowflake", "Prize Pack", "Winner", "Championship", "Pokemon Center", "Red Cheeks",
                                  "Cracked Ice", "Toys R Us", "4th Print", "Fourth Printing", "Miscut", "Mis-Cut", "Crimped", "Sketch",
                                  "Cracked-Ice", "Snow Flake", "PrizePack", "Pokémon Center"])
def test_sale_of_another_print_leaves_the_median(monkeypatch, tmp_path, qual):
    _site(monkeypatch, f"Eevee {qual} 074/131 PSA 10", "Eevee 074/131 PSA 10")
    body = pc.fetch_page("page")
    assert [s["title"] for s in pc._card_sales(body, "Eevee", PRE)] == ["Eevee 074/131 PSA 10"]
    assert len(pc._card_sales(body, f"Eevee ({qual})", PRE)) == 2                       # o produto tem o qualificador
    _site(monkeypatch, *[f"Eevee {qual} PSA 10"] * 4)
    assert _process(tmp_path, {"Eevee": 80.0}, kind=pl.KIND_SLAB, price=50.0)[1] is None         # sem venda boa não há preço


@pytest.mark.parametrize("card,title", [
    ("Unfair Stamp", "Unfair Stamp 165 PSA 10"), ("Pokemon League Headquarters", "Pokemon League Headquarters Gym Heroes PSA 10"),
    ("Eevee", "Pokemon Card Eevee 2025 Holo Rare NM English PSA 10 GEM MT TCG Low Pop"), ("Eevee", "Eevee non-stamped PSA 10"),
    ("Eevee (Staff)", "Eevee Staff Stamped PSA 10"), ("Pikachu", "Pikachu Yellow Cheeks Base Set PSA 10"),
    ("Pokemon Center Lady", "Pokémon Center Lady Flashfire PSA 10"), ("Pokémon Center Lady", "Pokemon Center Lady PSA 10")])
def test_words_of_the_card_or_of_the_seller_keep_the_sale(monkeypatch, card, title):
    _site(monkeypatch, title)
    assert len(pc._card_sales(pc.fetch_page("page"), card, PRE)) == 1


@ALL
def test_accent_is_not_another_print(monkeypatch, tmp_path, kind, condition):
    deal = _deal(monkeypatch, tmp_path, "Pokemon Center Lady", kind, condition, name="Pokémon Center Lady", slug="pokemon-center-lady-74")
    assert deal is not None and not deal.card_variation and deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("qual", ["Yellow Cheeks", "Miscut", "Sketch"])
@ALL
def test_offer_with_the_print_stays_to_check(monkeypatch, tmp_path, qual, kind, condition):
    assert _flagged(_deal(monkeypatch, tmp_path, "Eevee", kind, condition, hint=f"{HINT} - {qual}"))


@ALL
def test_print_beside_a_card_named_after_it_never_leaves_clean(monkeypatch, tmp_path, kind, condition):
    deal = _deal(monkeypatch, tmp_path, "Pokemon League Headquarters", kind, condition, name="Pokemon League Headquarters",
                 slug="pokemon-league-headquarters-74", hint=f"{HINT} - Pokemon League")
    assert _flagged(deal)


@pytest.mark.parametrize("product", ["Eevee (Masterball Pattern)", "Eevee (Master Ball Pattern)", "Eevee (Master-Ball Foil)"])
@pytest.mark.parametrize("tail", ["Master Ball", "Masterball Mirror Foil"])
def test_ball_spelling_of_the_product_does_not_matter(tmp_path, product, tail):
    _, deal, _ = _process(tmp_path, {"Eevee": 5.0, product: 80.0}, hint=f"{HINT} - {tail}")
    assert deal is not None and deal.product.name == product and not deal.card_variation


@pytest.mark.parametrize("prefix", ["Super Rare", "1st Edition", "Radiant Rare", "ACE SPEC Rare", "Hyper Rare", "First Edition"])
def test_rarity_or_edition_before_the_trainer_is_not_another_card(prefix):
    assert not pc.other_card_ball(f"{prefix} - Master Ball", "Master Ball") and not pc.other_card_ball(f"{prefix} Poke Ball", "Poké Ball")
    assert pc.other_card_ball(f"{prefix} - Eevee Master Ball", "Master Ball")


@pytest.mark.parametrize("title,stays", [
    ("2024 Pokemon Red Master Ball PSA 10", False), ("2024 Pokémon TCG N Master Ball PSA 10", False),
    ("2004 Pokemon EX Fire Red Leaf Green Master Ball PSA 10", True), ("Red Master Ball PSA 10", False), ("N Master Ball PSA 10", False), ("May Master Ball PSA 10", False), ("Blue's Master Ball PSA 10", False),
    ("EX Fire Red Leaf Green Master Ball PSA 10", True), ("2024 Pokemon Master Ball Red Label PSA 10", True), ("Redemption Master Ball PSA 10", True)])
def test_common_word_that_opens_the_sale_title_is_an_owner(monkeypatch, title, stays):
    _site(monkeypatch, title, slug="master-ball-74")
    assert bool(pc._card_sales(pc.fetch_page("page"), "Master Ball", PRE)) is stays


@ALL
def test_non_holo_rare_is_a_rarity(monkeypatch, tmp_path, kind, condition):
    deal = _deal(monkeypatch, tmp_path, "Eevee", kind, condition, hint=f"{HINT} - Non-Holo Rare")
    assert deal is not None and not deal.card_variation
