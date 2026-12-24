"""Revisão r2 da rodada B (2026-12-23): bola colada no nome do Pokémon, segundo qualificador, bola
fora da lista e saídas silenciosas do modo grading."""
import pytest

from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.grading import parse_grade
from tests.test_precos_rodada_b_2312 import HINT, PRE, _site
from tests.test_precos_rodada_b_r2_2312 import MASTER, _process, _summary, _to_check

PSA10 = parse_grade("PSA", "10")
KINDS = pytest.mark.parametrize("kind", [pl.KIND_RAW, pl.KIND_SLAB])


# --- 1. a bola só é nome da carta quando o nome INTEIRO é o da Trainer -----------------------------

@pytest.mark.parametrize("product", ["Eevee Master Ball", "Eevee ex Poke Ball - 074/131", "Eevee Nest Ball Foil"])
@KINDS
def test_common_offer_never_takes_the_price_of_a_bare_ball_product(monkeypatch, tmp_path, product, kind):
    _site(monkeypatch, *["Eevee Master Ball 074/131 PSA 10"] * 4, slug="eevee-master-ball-74")
    _to_check(*_process(tmp_path, {product: 80.0}, kind=kind))


def test_bare_ball_product_has_no_common_page(monkeypatch):
    _site(monkeypatch, *["Eevee Master Ball 074/131 PSA 10"] * 4, slug="eevee-master-ball-74")
    assert pc.has_pattern("Eevee Master Ball")
    assert pc.graded_reference("Eevee Master Ball", "074/131", PRE, PSA10) is None


@pytest.mark.parametrize("name", ["Eevee Master Ball", MASTER])
def test_bare_ball_product_keeps_its_own_offer(monkeypatch, tmp_path, name):
    """Vizinho bom: a oferta da bola segue com o preço do produto da bola."""
    _site(monkeypatch)
    _, deal, _ = _process(tmp_path, {"Eevee Master Ball": 80.0}, name=name)
    assert deal.tcg_reference == 80.0 and not deal.ref_variant_issue


@pytest.mark.parametrize("name", ["Eevee Master Ball", "Eevee (Master Ball)"])
@KINDS
def test_pokemon_with_a_ball_never_takes_the_trainer_price(monkeypatch, tmp_path, name, kind):
    _site(monkeypatch, *["Master Ball 074/131 PSA 10"] * 4, slug="master-ball-74")
    _to_check(*_process(tmp_path, {"Master Ball": 80.0}, name=name, kind=kind))


@pytest.mark.parametrize("name,product", [
    ("Master Ball", "Master Ball"), ("Secret Rare - Nest Ball", "Nest Ball (Secret)"),
    ("Team Rockets Great Ball", "Team Rocket's Great Ball"), ("Master Ball Ace Spec", "Master Ball")])
def test_trainer_offer_keeps_its_price(monkeypatch, tmp_path, name, product):
    _site(monkeypatch)
    assert _process(tmp_path, {product: 80.0}, name=name)[1].tcg_reference == 80.0


@pytest.mark.parametrize("name", [
    "Master Ball", "Poké Ball", "Ultra Ball - 196/198", "Nest Ball (Secret)", "Team Rocket's Great Ball",
    "Rocket's Master Ball", "Hisuian Heavy Ball", "Team Aqua Ball", "Team Magma Ball", "Dual Ball", "Cherish Ball",
    "Ball Guy", "Electrode"])
def test_trainer_named_after_a_ball_is_not_a_pattern(name):
    assert not pc.has_pattern(name)
    assert not pc.pattern_tokens(f"2023 Pokemon {name} PSA 10", name)


# --- 2. o padrão reconhecido não esconde o outro qualificador --------------------------------------

@pytest.mark.parametrize("product,variation,sub", [
    (MASTER, "Master Ball Pattern Pokemon League", "Holofoil"),
    ("Eevee (Energy Symbol Pattern)", "Pokemon League Energy Symbol Pattern", "Holofoil"),
    ("Eevee (Staff)", "Staff Pokemon League", "Holofoil"),
    ("Eevee", "1st Edition Pokemon League", "1st Edition Holofoil"),
    ("Eevee", "Pokemon League Promo", "Holofoil")])
def test_known_token_does_not_hide_the_other_qualifier(monkeypatch, tmp_path, product, variation, sub):
    _site(monkeypatch)
    _, deal, _ = _process(tmp_path, {product: 80.0}, name=f"Eevee ({variation})", variation=variation, sub=sub)
    assert deal.status == "MATCH_REVIEW" and "Pokemon League" in deal.card_variation


@pytest.mark.parametrize("product,variation,sub", [
    (MASTER, "Master Ball Pattern", "Holofoil"), (MASTER, "Master Ball Mirror Foil", "Holofoil"),
    ("Eevee (Master Ball Pattern) (Pokemon League)", "Master Ball Pattern Pokemon League", "Holofoil"),
    ("Eevee (Staff)", "Staff Stamp", "Holofoil"), ("Eevee", "1st Edition", "1st Edition Holofoil"),
    ("Eevee", "Black Star Promo", "Holofoil"), ("Eevee", "Reverse Holo", "Reverse Holofoil")])
def test_known_qualifier_alone_raises_no_flag(monkeypatch, tmp_path, product, variation, sub):
    _site(monkeypatch)
    _, deal, _ = _process(tmp_path, {product: 80.0}, name=f"Eevee ({variation})", variation=variation, sub=sub)
    assert deal.tcg_reference == 80.0 and not deal.card_variation


@pytest.mark.parametrize("product", ["Eevee (Staff)", "Eevee (Cosmos Holo)"])
def test_variant_only_in_the_product_goes_to_review(monkeypatch, tmp_path, product):
    _site(monkeypatch)
    _, deal, _ = _process(tmp_path, {product: 80.0})
    assert deal.status == "MATCH_REVIEW" and "só na referência" in deal.ref_variant_issue


# --- 3. bola ou padrão fora da lista ---------------------------------------------------------------

@pytest.mark.parametrize("offer,product", [
    ("Safari Ball Pattern", "Dream Ball Pattern"), ("Safari Ball", "Dream Ball"), ("Gigaton Ball", "Feather Ball"),
    ("Gigaton Ball Pattern", "Feather Ball Pattern"), ("Swirl Pattern", "Cracked Ice Pattern"),
    ("Pattern", "Swirl Pattern"), ("Ball Pattern", "Ball Pattern"),
    ("Master Ball Pattern Swirl Pattern", "Master Ball Pattern")])
@KINDS
def test_unknown_patterns_are_never_the_same(monkeypatch, tmp_path, offer, product, kind):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    _to_check(*_process(tmp_path, {f"Eevee ({product})": 80.0}, name=f"Eevee ({offer})", variation=offer, kind=kind))


@pytest.mark.parametrize("ball", ["Safari Ball", "Gigaton Ball", "Safariball"])
@KINDS
def test_unlisted_ball_is_not_the_common_card(monkeypatch, tmp_path, ball, kind):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    _to_check(*_process(tmp_path, {"Eevee": 80.0}, name=f"Eevee {ball}", kind=kind))
    _to_check(*_process(tmp_path, {"Eevee": 80.0}, hint=f"{HINT} - {ball} Mirror Foil", kind=kind))
    _to_check(*_process(tmp_path, {f"Eevee ({ball})": 80.0}, kind=kind))


def test_sales_of_an_unlisted_ball_stay_out_of_the_common_card(monkeypatch):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 3, "Eevee 074/131 Safari Ball PSA 10", "Eevee Gigaton Ball PSA 10")
    assert pc.graded_reference("Eevee", "074/131", PRE, PSA10).n_sales == 3


def test_unlisted_ball_keeps_its_own_product(monkeypatch, tmp_path):
    """Vizinho bom: mesma bola nos dois lados, mesmo fora da lista."""
    _site(monkeypatch)
    name = "Eevee (Gigaton Ball Pattern)"
    _, deal, _ = _process(tmp_path, {name: 80.0, "Eevee": 5.0}, name=name, variation="Gigaton Ball Pattern")
    assert deal.tcg_reference == 80.0 and not deal.card_variation


# --- 4 e 5. modo grading: nada some calado ----------------------------------------------------------

@pytest.mark.parametrize("down", [False, True])
def test_grading_pattern_reaches_the_summary_with_the_source_down(monkeypatch, tmp_path, down):
    real = pl.Scanner.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        self._pc_down = down
    monkeypatch.setattr(pl.Scanner, "__init__", init)
    monkeypatch.setattr(pl, "grading_snapshot", lambda *a, **k: pytest.fail("consultou a fonte à toa"))
    sc, deal, L = _process(tmp_path, {MASTER: 80.0}, name=MASTER, variation="Master Ball Pattern", grading_mode=True)
    _to_check(sc, deal, L)
    assert sc.stats["grading_no_page"] == 1 and L.url in _summary(sc, tmp_path)


def _grading(tmp_path):
    sc, deal, L = _process(tmp_path, {"Eevee": 80.0}, grading_mode=True)
    assert deal is None and sc.reporter.unpriced[L.url]["tcg_reference"] is None
    assert L.url in _summary(sc, tmp_path)
    return sc


def test_grading_common_card_with_only_pattern_sales_goes_to_check(monkeypatch, tmp_path):
    _site(monkeypatch, *["Eevee 074/131 Master Ball PSA 10"] * 4)
    assert _grading(tmp_path).stats["grading_no_top_reference"] == 1


def test_grading_without_a_page_goes_to_check(monkeypatch, tmp_path):
    _site(monkeypatch, *["Vaporeon PSA 10"] * 4, slug="vaporeon-75")
    assert _grading(tmp_path).stats["grading_no_page"] == 1


@pytest.mark.parametrize("error,counter", [
    (pc.PcError("bloqueio"), "grading_pc_error"),
    (pc.PcPageNotSaved("https://www.pricecharting.com/game/a/b-1", "ainda não foi salva"), "grading_page_not_saved")])
def test_grading_source_failure_goes_to_check(monkeypatch, tmp_path, error, counter):
    def boom(*a, **k):
        raise error
    monkeypatch.setattr(pl, "grading_snapshot", boom)
    assert _grading(tmp_path).stats[counter] == 1


def test_grading_below_cost_stays_out(monkeypatch, tmp_path):
    """Vizinho bom: com referência, a conta que não fecha continua fora (critério econômico)."""
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    sc, deal, L = _process(tmp_path, {"Eevee": 80.0}, price=99.0, grading_mode=True)
    assert (deal is None or deal.below_cut) and sc.stats["grading_top_below_cost"] == 1 and L.url not in sc.reporter.unpriced
