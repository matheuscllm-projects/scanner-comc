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
