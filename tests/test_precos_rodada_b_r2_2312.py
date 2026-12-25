"""Revisão r1 da rodada B (2026-12-23): o padrão especial (bola, Energy Symbol) vale na oferta E
na referência, para carta solta e slab; na dúvida a oferta sai em "conferir", sem preço."""
import json

import pytest

import comc_summary
from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.grading import parse_grade
from comc_scanner.normalize import normalize_set
from comc_scanner.tcg_index import TcgIndex
from tests.test_precos_rodada_b_2312 import HINT, PRE, _run, _char, _site, JUNGLE
from tests.test_revisao_2026_12_22 import _listing, _price, _prod, _settings

PSA10 = parse_grade("PSA", "10")
MASTER = "Eevee (Master Ball Pattern)"
TF = "SV05: Temporal Forces"
TF_HINT = "Pokemon Scarlet  Violet - Temporal Forces - Base"


def _process(tmp_path, products, name="Eevee", hint=HINT, price=40.0, number="74", set_name=PRE,
             variation="", description="", label="", kind=pl.KIND_RAW, condition="NM", total="131", sub="Holofoil",
             **settings):
    """(scanner, deal, oferta) de UMA oferta contra um catálogo com ``products`` = {nome: preço}."""
    idx = TcgIndex()
    idx.add_group(1, set_name, "X", [_prod(i, n, f"{number.zfill(3)}/{total}") for i, n in enumerate(products)],
                  [_price(i, sub, p) for i, p in enumerate(products.values())])
    L = _listing(name, number, price, hint, condition=condition, description=description)
    L.variation = variation
    if kind == pl.KIND_SLAB:
        L.graded, L.grade, L.condition, L.grade_label = True, "PSA 10", "Graded", label
    sc = pl.Scanner(_settings(tmp_path, raw_plausibility=False, **settings))
    return sc, sc.process_listing(L, idx, normalize_set(set_name), kind, era="modern"), L


def _to_check(sc, deal, L):
    """Saiu em "conferir": sem deal, sem preço, com o motivo da versão."""
    assert deal is None
    row = sc.reporter.unpriced[L.url]
    assert row["tcg_reference"] is None and "versão" in row["unpriced_reason"]


# --- 1 e 2. padrão × comum, nos dois sentidos ---------------------------------------------------

@pytest.mark.parametrize("product", [MASTER, "Eevee (Poke Ball Pattern)", "Eevee (Energy Symbol Pattern)",
                                     "Eevee (Team Rocket Pattern)"])
@pytest.mark.parametrize("kind", [pl.KIND_RAW, pl.KIND_SLAB])
def test_common_offer_never_takes_the_pattern_price(monkeypatch, tmp_path, product, kind):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    _to_check(*_process(tmp_path, {product: 80.0}, kind=kind))


@pytest.mark.parametrize("condition", ["NM", "LP"])
@pytest.mark.parametrize("variation", ["Master Ball Pattern", "Energy Symbol Pattern"])
def test_pattern_offer_never_vanishes_under_the_common_price(monkeypatch, tmp_path, condition, variation):
    """US$ 40 contra a comum de US$ 5: antes sumia por "margem baixa"."""
    _site(monkeypatch, *["Eevee 074/131 LP"] * 4)
    _to_check(*_process(tmp_path, {"Eevee": 5.0}, name=f"Eevee ({variation})", variation=variation,
                        condition=condition, raw_conditions=frozenset({"nm", "lp"})))


# --- 3. bola escrita sem "pattern" ----------------------------------------------------------------

@pytest.mark.parametrize("name,hint,description", [
    ("Eevee Master Ball", HINT, ""), ("Eevee", HINT + " - Master Ball", ""), ("Eevee", HINT, "Master Ball #74"),
    ("Eevee", HINT + " - Energy Symbol", "")])
@pytest.mark.parametrize("kind", [pl.KIND_RAW, pl.KIND_SLAB])
def test_ball_without_the_word_pattern_is_not_the_common_card(monkeypatch, tmp_path, name, hint, description, kind):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    _to_check(*_process(tmp_path, {"Eevee": 80.0}, name=name, hint=hint, description=description, kind=kind))


# --- 4 e 5. cartas Trainer com nome de bola -------------------------------------------------------

def test_trainer_sale_of_another_ball_pattern_is_left_out(monkeypatch):
    _site(monkeypatch, *["Nest Ball 123/131 PSA 10"] * 3, *["Nest Ball 123/131 Poke Ball PSA 10"] * 4,
          "Nest Ball 123/131 Master Ball Pattern PSA 10", slug="nest-ball-123")
    ref = pc.graded_reference("Nest Ball", "123/131", PRE, PSA10)
    assert (ref.n_sales, ref.price) == (3, 101.0)


def test_trainer_sale_of_its_own_ball_pattern_is_left_out(monkeypatch):
    _site(monkeypatch, *["Master Ball 153/162 PSA 10"] * 3, "Master Ball 153/162 Master Ball Pattern PSA 10",
          "Master Ball Pattern 153/162 PSA 10", slug="master-ball-153")
    assert pc.graded_reference("Master Ball", "153/162", PRE, PSA10).n_sales == 3


@pytest.mark.parametrize("name,number,slug", [("Master Ball", "153/162", "master-ball"),
                                              ("Team Rocket's Great Ball", "153/182", "team-rocket's-great-ball")])
def test_reverse_trainer_keeps_its_own_sales(monkeypatch, tmp_path, name, number, slug):
    """Vizinho bom: "Pokemon Master Ball Reverse Holo" é a reverse da própria carta."""
    num, total = number.split("/")
    title = f"Pokemon {name} Reverse Holo {number} PSA 10"
    _site(monkeypatch, *[title] * 3, slug=f"{slug}-reverse-holo-{num}")
    sc, deal, _ = _process(tmp_path, {name: 1.0}, name=name.replace("'", ""), number=num, total=total,
                           hint=HINT + " - Reverse Foil", sub="Reverse Holofoil", kind=pl.KIND_SLAB)
    assert deal is not None, sc.reporter.unpriced
    assert (deal.ref_n_sales, deal.tcg_reference) == (3, 101.0)


def test_trainer_offer_with_another_ball_goes_to_check(monkeypatch, tmp_path):
    _to_check(*_process(tmp_path, {"Nest Ball": 80.0}, name="Nest Ball", hint=HINT + " - Poke Ball"))
    _to_check(*_process(tmp_path, {"Nest Ball (Poke Ball Pattern)": 80.0}, name="Nest Ball"))


# --- vizinhos bons ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name,variation,hint", [
    ("Eevee (Master Ball Pattern)", "Master Ball Pattern", HINT), ("Eevee", "", HINT + " - Master Ball Mirror Foil"),
    ("Eevee", "", HINT + " - Master Ball")])
def test_pattern_offer_keeps_the_price_of_its_own_product(monkeypatch, tmp_path, name, variation, hint):
    _site(monkeypatch)
    _, deal, _ = _process(tmp_path, {"Eevee": 5.0, MASTER: 80.0}, name=name, variation=variation, hint=hint)
    assert deal.tcg_reference == 80.0 and not deal.ref_variant_issue and not deal.card_variation


@pytest.mark.parametrize("name,products,hint", [
    ("Eevee", {"Eevee": 80.0, MASTER: 500.0}, HINT),
    ("Master Ball", {"Master Ball": 80.0}, TF_HINT),
    ("Team Rockets Great Ball", {"Team Rocket's Great Ball": 80.0}, HINT)])
def test_plain_offer_keeps_the_price_of_the_plain_product(monkeypatch, tmp_path, name, products, hint):
    _site(monkeypatch)
    _, deal, _ = _process(tmp_path, products, name=name, hint=hint, set_name=TF if hint == TF_HINT else PRE)
    assert deal.tcg_reference == 80.0 and not deal.ref_variant_issue


# --- 6. modo grading ------------------------------------------------------------------------------

def _summary(sc, tmp_path):
    sc.reporter.flush([], "t", stats=dict(sc.stats))
    payload = json.loads(next(tmp_path.glob("*_latest.json")).read_text(encoding="utf-8"))
    return comc_summary.build_markdown(payload)


@pytest.mark.parametrize("product", [MASTER, "Eevee (Energy Symbol Pattern)"])
def test_grading_pattern_without_page_reaches_the_summary(monkeypatch, tmp_path, product):
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 4)
    sc, deal, L = _process(tmp_path, {product: 80.0}, name=product, variation=product[7:-1], grading_mode=True)
    assert deal is None and sc.stats["grading_no_page"] == 1
    assert L.url in sc.reporter.unpriced
    assert L.url in _summary(sc, tmp_path)


def test_grading_summary_shows_the_unloaded_sibling_set(tmp_path, monkeypatch):
    bs2 = _char("bs2", "Pokemon Base Set 2 - Base")
    sc, _ = _run(tmp_path, monkeypatch, {"Jungle": 400.0, "Base Set": 900.0}, [*JUNGLE, bs2])
    sc.settings.grading_mode = True
    assert bs2.url in _summary(sc, tmp_path)
