"""Varredura (24/12/2026): todo termo de versão ou acabamento que o código conhece, sozinho e em pares, em cada campo da oferta,
no produto e nos dois lados, contra cada fonte de preço (TCGCSV, TCGdex, vendas de slab, vendas LP). Só sai aprovada a oferta que
diz, sem ambiguidade, a versão do preço. O significado de cada termo está escrito AQUI, à mão, e não vem do código. Preços inventados."""
import json
import re
from functools import lru_cache
from itertools import combinations

import pytest

from comc_scanner import matcher, tcgdex_client
from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.comc_scraper import _apply_variation
from comc_scanner.models import ComcListing
from comc_scanner.normalize import normalize_set
from comc_scanner.tcg_index import TcgIndex
from tests.test_precos_rodada_b_2312 import HINT, PRE, _site
from tests.test_revisao_2026_12_22 import _price, _prod, _settings

VAGUE, FILLER, SAME = "vago", "enchimento", "a própria carta"      # nunca diz a versão | só vale ao lado de quem diz | arte, raridade, dono
HOLO, REVERSE, PLAIN, FIRST, UNLIMITED = "holo", "reverse", "não holo", "1ª edição", "unlimited"
FINISHES = {HOLO, REVERSE, PLAIN, FIRST, UNLIMITED}

SAYS = {
    # acabamento e tiragem
    "Holo": {HOLO}, "Foil": {HOLO}, "Holofoil": {HOLO}, "Non-Holo": {PLAIN}, "Non-Foil": {PLAIN}, "Reverse": {REVERSE},
    "Reverse Holo": {REVERSE}, "1st Edition": {FIRST}, "First Edition": {FIRST}, "Unlimited": {UNLIMITED},
    # sozinhos não dizem a versão
    "Mirror": {VAGUE}, "Mirror Foil": {VAGUE}, "Pattern": {FILLER}, "Edition": {FILLER}, "Ed": {FILLER}, "Card": {FILLER},
    "Version": {FILLER}, "Print": {FILLER},
    # a carta é a mesma
    **{w: {SAME} for w in ("Full", "Alternate", "Alt", "Art", "Secret", "Rare", "Shiny", "Prime", "Ghetsis", "Giovanni", "Cyrus",
                           "Lysandre", "Full Art", "Secret Rare")},
    # versões com preço próprio
    **{w: {w.lower()} for w in ("Shadowless", "Staff", "Prerelease", "Cosmos", "Error", "Signed", "Promo", "Metal", "Jumbo", "Custom",
                                "Stamped", "Championship", "Winner", "Snowflake", "Sketch", "Confetti", "Altered", "Energy Symbol",
                                "Pokemon League", "Pokemon Center", "Prize Pack", "Cracked Ice", "Red Cheeks", "Toys R Us", "4th Print",
                                "Gold Border", "Off Center", "Build A Bear", "McDonald's", "GameStop", "Textured", "Glossy", "Sparkle", "Black Dot", "Deck Exclusive",
                                "EB Games", "E3")},
    "Classic Collection": {"classic"}, "Celebrations": {"classic"}, "Pre-Release": {"prerelease"}, "Misprint": {"error"},
    "Oversized": {"jumbo"}, "Proxy": {"custom"}, "Autographed": {"signed"}, "Miscut": {"printing error"}, "Crack Ice": {"cracked ice"},
    "Holo Bleed": {"printing error", HOLO}, "Galaxy Holo": {"galaxy holo", HOLO}, "Rocket Mirror": {"team rocket"},
    **{f"{b} Ball": {f"{b.lower()} ball"} for b in (
        "Master", "Ultra", "Great", "Friend", "Love", "Quick", "Dusk", "Heavy", "Level", "Lure", "Moon", "Fast", "Premier", "Luxury",
        "Timer", "Repeat", "Nest", "Net", "Dive", "Heal", "Beast", "Safari", "Dream", "Sport", "Park", "Cherish", "Dual", "GS",
        "Aqua", "Magma", "Poke")},
}
PAIRS = [t for t in SAYS if not t.endswith(" Ball") or t == "Master Ball"]       # as 31 bolas são a mesma regra: uma basta nos pares
SUBS = [("Holofoil",), ("Normal",), ("Normal", "Reverse Holofoil"), ("Holofoil", "Reverse Holofoil"), ("Normal", "Holofoil"),
        ("Normal", "Unlimited"), ("Unlimited", "1st Edition"), ("Unlimited Holofoil", "1st Edition Holofoil"),
        ("Reverse Holofoil",), ("1st Edition Holofoil",)]
NM, LP, SLAB = "TCGplayer NM", "vendas LP", "vendas slab"


def _may_approve(terms, version, subs, source, sub_used) -> bool:
    """A oferta com estes termos pode sair aprovada com o preço deste produto e acabamento?"""
    said = set().union(*(SAYS[t] for t in terms))
    named = said - FINISHES - {FILLER, SAME}
    if VAGUE in said or FILLER in said and said == {FILLER} or named != version:
        return False
    if PLAIN in said and said & {HOLO, REVERSE} or {FIRST, UNLIMITED} <= said:
        return False
    if all("Reverse" in s and REVERSE not in said or "1st" in s and FIRST not in said for s in subs):
        return False                    # só existe na versão que a oferta não diz
    fits = [s for s in subs if ("1st" in s) == (FIRST in said) and (UNLIMITED not in said or "Unlimited" in s) and (
        "Reverse" in s if REVERSE in said else "Holofoil" in s if HOLO in said
        else not re.search("Holofoil|Reverse", s) if PLAIN in said else "Reverse" not in s)]
    if source == NM:
        return fits == [sub_used]
    mixed = [s for s in subs if ("1st" in s) == (FIRST in said) and "Reverse" not in s]       # a página de vendas junta os dois
    return len(fits) == 1 and (REVERSE in said or len(mixed) == 1)


def _offers(terms, source, every_field):
    """A mesma oferta com os termos em cada campo que a COMC preenche."""
    text = " ".join(terms)
    desc = "2025 Pokemon Scarlet & Violet - Prismatic Evolutions - [Base]"
    fields = [{"hint": f"{HINT} - {text}"}]
    if every_field:
        fields += [{"name": f"Eevee ({text})"}, {"name": f"{text} - Eevee"}, {"description": f"{desc} - {text} #074"}]
        fields += [{"label": f"PSA 10 GEM MT {text}"}] if source == SLAB else []
    if len(terms) == 2:
        fields.append({"name": f"Eevee ({terms[0]})", "hint": f"{HINT} - {terms[1]}"})
    for f in fields:
        L = ComcListing(raw_name=f.get("name", "Eevee"), price=50.0, url="u", item_id="1", number_hint="74", set_hint=f.get("hint", HINT),
                        condition="LP" if source == LP else "NM", description=f.get("description", ""), language="en")
        if source == SLAB:
            L.graded, L.grade, L.condition, L.grade_label = True, "PSA 10", "Graded", f.get("label", "PSA 10 GEM MT")
        _apply_variation(L)
        yield L


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    """Funções puras de texto, chamadas milhares de vezes com os mesmos textos: guarda a resposta."""
    for name in ("_plain", "_split_patterns", "strip_known_variants", "print_tokens", "beyond_name", "variant_tokens", "other_card_ball", "extra_prints"):
        cached = lru_cache(None)(getattr(pc, name))
        monkeypatch.setattr(pc, name, cached)
        if hasattr(matcher, name):
            monkeypatch.setattr(matcher, name, cached)
    for name in ("parse_sales", "parse_grade_prices"):
        monkeypatch.setattr(pc, name, lru_cache(None)(getattr(pc, name)))


@pytest.fixture
def scan(monkeypatch, tmp_path, checked_by_sales):
    """Passa a oferta pelo funil inteiro. A página de vendas é a da carta comum e tem vendas com e sem os termos."""
    sc = pl.Scanner(_settings(tmp_path, lp_with_reference=True, iconic_only=False, chase_only=False))
    seen = {}

    def run(index, listing, source, sold=""):
        if sold not in seen:
            seen[sold] = _site(monkeypatch, *[f"Eevee{x} 074/131 {c}" for x in {"", f" {sold}".rstrip()} for c in ("PSA 10", "LP") for _ in range(4)])
            seen[sold] = pc.fetch_page
        monkeypatch.setattr(pc, "fetch_page", seen[sold])
        return sc.process_listing(listing, index, normalize_set(PRE), pl.KIND_SLAB if source == SLAB else pl.KIND_RAW, era="modern")
    return run


def _index(names, subs, price=100.0):
    idx = TcgIndex()
    idx.add_group(1, PRE, "X", [_prod(i, n, "074/131") for i, n in enumerate(names)],
                  [_price(i, s, price) for i in range(len(names)) for s in subs])
    return idx


def test_todo_termo_do_codigo_esta_na_varredura():
    known = ({t for t, _ in pc._VARIANT_PATTERNS} | set(pc._PATTERN_NAMES) | set(pc._PRINT_RE) | matcher._GENERIC_QUALIFIERS
             | matcher._VARIANT_LEFTOVERS | matcher._SAME_CARD_WORDS)
    told = {t.lower() for t in SAYS} | set().union(*SAYS.values()) | {"1st"}
    assert {k.lower() for k in known} <= told, f"diga o que significa: {sorted({k.lower() for k in known} - told)}"


@pytest.mark.parametrize("source", [NM, LP, SLAB])
def test_nenhum_termo_ambiguo_sai_aprovado_com_o_preco_da_comum(scan, source):
    wrong, approved = [], 0
    pairs = list(combinations(PAIRS, 2))         # cada par numa fonte só: a varredura inteira cabe em meio minuto
    pairs = {NM: pairs[::2], LP: pairs[1::4], SLAB: pairs[3::4]}[source]
    for k, subs in enumerate(SUBS):
        index = _index(["Eevee"], subs)
        for terms in [(), *((t,) for t in SAYS), *(pairs[k::len(SUBS)])]:         # cada par cai em uma das tabelas
            for L in _offers(terms, source, every_field=len(terms) < 2) if terms else _offers(("",), source, False):
                if not terms:
                    L.set_hint = HINT
                deal = scan(index, L, source, " ".join(terms) if len(terms) == 1 else "")
                if deal is None or deal.status != "OK":
                    continue
                approved += 1
                if not _may_approve(terms, set(), subs, source, deal.sub_type_used):
                    wrong.append((terms, L.raw_name, L.set_hint[-30:], subs, deal.sub_type_used))
    assert not wrong, f"{len(wrong)}: {wrong[:12]}"
    assert approved > 20        # a varredura não prova nada se tudo for recusado


@pytest.mark.parametrize("source,subs", [(s, x) for s in (NM, SLAB) for x in SUBS] + [(LP, x) for x in SUBS[1::4]], ids=str)
def test_termo_no_produto_ou_nos_dois_lados(scan, source, subs):
    """Produto "Eevee (termo)", sozinho ou ao lado da comum: só vale para a oferta que diz o mesmo, e nunca se o termo é vago."""
    wrong = []
    for term in PAIRS:
        version = SAYS[term] - {SAME} - (FINISHES if SAYS[term] - FINISHES else set())
        for names in ([f"Eevee ({term})"], ["Eevee", f"Eevee ({term})"]):
            index = _index(names, subs)
            for terms in ((), (term,), ("Stamped",)):
                L = next(iter(_offers(terms or ("",), source, False)))
                L.set_hint = L.set_hint if terms else HINT
                deal = scan(index, L, source)
                if deal is None or deal.status != "OK":
                    continue
                want = version if deal.product.name != "Eevee" else set()
                if want & FINISHES:                  # "Eevee (Reverse Holo)": a oferta tem de dizer o mesmo acabamento
                    if terms != (term,):
                        wrong.append((term, terms, deal.product.name, subs, deal.sub_type_used))
                elif not _may_approve(terms, want, subs, source, deal.sub_type_used):
                    wrong.append((term, terms, deal.product.name, subs, deal.sub_type_used))
    assert not wrong, f"{len(wrong)}: {wrong[:12]}"


@pytest.mark.parametrize("finishes", [("holofoil",), ("normal", "holofoil"), ("holofoil", "reverse-holofoil"), ("unlimited-holofoil", "1st-edition-holofoil")])
def test_fonte_reserva_nao_confirma_versao(scan, finishes):
    """O TCGdex dá a carta sem o nome da versão: a oferta que diz uma vai a conferir."""
    product, prices = tcgdex_client._adapt_card({"name": "Eevee", "localId": "074", "rarity": "Rare", "pricing": {"tcgplayer": {
        "unit": "USD", **{f: {"productId": 7, "marketPrice": 100.0} for f in finishes}}}})
    index = TcgIndex()
    index.add_group(1, PRE, "X", [product], prices)
    subs = tuple(p["subTypeName"] for p in prices)
    wrong = [(t, L.raw_name, subs) for t in SAYS for L in _offers((t,), NM, True)
             if (d := scan(index, L, NM)) is not None and d.status == "OK" and not _may_approve((t,), set(), subs, NM, d.sub_type_used)]
    assert not wrong, f"{len(wrong)}: {wrong[:12]}"


# --- o que tem de continuar limpo e o motivo de cada dúvida -----------------------------------------

@pytest.mark.parametrize("terms,subs,product", [
    ((), ("Holofoil",), "Eevee"), ((), ("Normal", "Reverse Holofoil"), "Eevee"), (("Non-Holo",), ("Normal", "Holofoil"), "Eevee"),
    (("Holo",), ("Normal", "Holofoil"), "Eevee"), (("Reverse Holo",), ("Normal", "Reverse Holofoil"), "Eevee"),
    (("Secret Rare",), ("Holofoil",), "Eevee"), (("Promo",), ("Holofoil",), "Eevee (Promo)"), (("Staff",), ("Holofoil",), "Eevee (Staff)")])
def test_termo_confirmado_pelo_preco_segue_limpo(scan, terms, subs, product):
    L = next(iter(_offers(terms or ("",), NM, False)))
    L.set_hint = L.set_hint if terms else HINT
    deal = scan(_index([product], subs), L, NM)
    assert deal.status == "OK", deal.review_reasons


@pytest.mark.parametrize("term,subs,reason", [
    ("Foil", ("Holofoil", "Reverse Holofoil"), "Foil com mais de um acabamento possível"),
    ("", ("Normal", "Holofoil"), "sem rótulo, mais de um acabamento possível"),
    ("", ("Normal", "Unlimited"), "sem rótulo, mais de um acabamento possível"),
    ("Mirror", ("Holofoil",), "Mirror não diz qual é a versão"), ("Promo", ("Holofoil",), "promo sem preço próprio"),
    ("Non-Holo", ("Holofoil",), "non-holo sem preço próprio")])
@pytest.mark.parametrize("source", [NM, LP, SLAB])
def test_motivo_da_duvida_em_cada_fonte(scan, source, term, subs, reason):
    L = next(iter(_offers((term,), source, False)))
    L.set_hint = L.set_hint if term else HINT
    # vendas com o termo no título, para a página não ser o motivo
    deal = scan(_index(["Eevee"], subs), L, source, term if term == "Promo" else "")
    assert deal.status == "MATCH_REVIEW" and reason in deal.review_reasons, deal.review_reasons


def test_acabamento_sem_preco_no_dia_tambem_conta(scan):
    """O índice nasce da resposta da fonte, pelo construtor de verdade: TCGCSV com a linha sem preço, TCGdex com o acabamento nulo."""
    L = lambda: next(iter(_offers(("Secret",), NM, False)))
    empty = {"productId": 0, "subTypeName": "Holofoil", **dict.fromkeys(("lowPrice", "midPrice", "highPrice", "marketPrice", "directLowPrice"))}
    index = TcgIndex()
    index.add_group(1, PRE, "X", [_prod(0, "Eevee", "074/131")], [_price(0, "Normal", 100.0), empty])
    assert scan(index, L(), NM).review_reasons == ("sem rótulo, mais de um acabamento possível",)
    for blank in (None, {"productId": 7, "marketPrice": None}, {"marketPrice": None}):
        product, prices = tcgdex_client._adapt_card({"name": "Eevee", "localId": "074", "rarity": "Rare", "pricing": {"tcgplayer": {
            "unit": "USD", "updated": "2026-12-24", "normal": {"productId": 7, "marketPrice": 100.0}, "holofoil": blank}}})
        index = TcgIndex()
        index.add_group(1, PRE, "X", [product], prices)
        assert scan(index, L(), NM).review_reasons == ("sem rótulo, mais de um acabamento possível",)


@pytest.mark.parametrize("source", [NM, LP, SLAB])
@pytest.mark.parametrize("label", ["Cosmos Holo", "Stamped Holo", "Holo Staff", "Master Ball Foil", "Prize Pack Holo"])
def test_holo_no_rotulo_nao_esconde_a_versao(scan, source, label):
    """O "Holo" casa com a carta comum e a versão ao lado não: em cada campo da oferta e em cada fonte, vai a conferir."""
    terms = tuple(t for t in SAYS if re.search(rf"\b{t}\b", label))
    assert len(terms) >= 2
    for L in (o for t in (terms, terms[::-1]) for o in _offers(t, source, True)):
        deal = scan(_index(["Eevee"], ("Holofoil",)), L, source, label)
        assert deal is None or deal.status == "MATCH_REVIEW", (L.raw_name, L.set_hint, L.description)


def _priced(prices, name="Eevee"):
    index = TcgIndex()
    index.add_group(1, PRE, "X", [_prod(i, n, "074/131") for i, n in enumerate(prices)],
                    [_price(i, s, p) for i, subs in enumerate(prices.values()) for s, p in subs.items()])
    return index


@pytest.mark.parametrize("term,prices,reason", [
    ("Reverse Holo", {"Eevee": {"Normal": 10.0, "Reverse Holofoil": 100.0}}, "Reverse mais cara: conferir à mão"),
    ("Reverse Holo", {"Eevee": {"Normal": None, "Reverse Holofoil": 100.0}}, "Reverse mais cara: conferir à mão"),
    ("1st Edition", {"Eevee": {"Unlimited": 10.0, "1st Edition": 100.0}}, "versão mais cara que a mais barata da carta"),
    ("Master Ball", {"Eevee": {"Holofoil": 10.0}, "Eevee (Master Ball Pattern)": {"Holofoil": 100.0}}, "versão mais cara que a mais barata da carta"),
    ("Reverse Holo", {"Eevee": {"Normal": 120.0, "Reverse Holofoil": 100.0}}, None),
    ("Holo", {"Eevee": {"Normal": 5.0, "Holofoil": 100.0}}, "versão mais cara que a mais barata da carta"),
    ("Foil", {"Eevee": {"Normal": None, "Holofoil": 100.0}}, "versão mais cara que a mais barata da carta"),
    ("Non-Holo", {"Eevee": {"Normal": 100.0, "Holofoil": 5.0}}, "versão mais cara que a mais barata da carta"),
    ("Holo", {"Eevee": {"Normal": 120.0, "Holofoil": 100.0}}, None)])
def test_versao_mais_cara_vai_a_conferir(scan, term, prices, reason):
    deal = scan(_priced(prices), next(iter(_offers((term,), NM, False))), NM)
    assert deal.review_reasons == ((reason,) if reason else ())


def test_reverse_mais_cara_aparece_na_conta_do_resumo(scan, tmp_path):
    """Dois motivos na mesma oferta: ela conta uma vez só."""
    from comc_summary import build_markdown
    index, deals = _priced({"Eevee": {"Normal": 10.0, "Reverse Holofoil": 100.0}}), []
    for i, term in enumerate(("Reverse Holo", "Reverse Holo", "Pokemon League Reverse Holo")):
        SAYS.setdefault(term, set())
        L = next(iter(_offers((term,), NM, False)))
        L.item_id = L.url = str(i)
        deals.append(scan(index, L, NM))
    del SAYS["Pokemon League Reverse Holo"]
    rep = pl.Reporter(_settings(tmp_path))
    printed = rep.flush(deals, "t")
    saved = json.loads((tmp_path / "comc_deals_t_latest.json").read_text(encoding="utf-8"))
    for text in (printed, build_markdown(saved)):
        assert "Reverse mais cara: conferir à mão: 2 · versão-especial: 1" in text
    assert saved["count"] == 0 and len(saved["review"]) == 3 and "A conferir, fora do cálculo: 3" in build_markdown(saved)


# --- duas leituras da mesma oferta -------------------------------------------------------------------

@pytest.mark.parametrize("doubt_first", [False, True])
@pytest.mark.parametrize("kind", ["dúvida", "confiança baixa", "outra carta"])
def test_a_leitura_com_duvida_vence_nas_duas_ordens(scan, kind, doubt_first):
    index = _index(["Eevee"], ("Holofoil",))
    clean, doubt = (scan(index, next(iter(_offers(("Secret",), NM, False))), NM) for _ in range(2))
    doubt.status, doubt.margin = "MATCH_REVIEW", clean.margin - 0.2        # a dúvida derrubou a margem: nem por isso ela some
    if kind == "confiança baixa":
        doubt.match_confidence = 0.5
    if kind == "outra carta":
        doubt.product = _index(["x", "Eevee"], ("Holofoil",)).cards_by_product[1].product
    best = pl.BestDeals(0)
    added = [best.add(d, 0.8, clean.margin - (0.3 if doubt_first else 0.1)) for d in ((doubt, clean) if doubt_first else (clean, doubt))]
    assert added == [True, False] and [*best.qualifying(), *best.low_conf()] == [doubt]


def test_leitura_sem_preco_tira_a_limpa_e_nunca_some(scan, tmp_path):
    index, rep = _index(["Eevee"], ("Holofoil",)), pl.Reporter(_settings(tmp_path))
    L = next(iter(_offers(("Secret",), NM, False)))
    deal = scan(index, L, NM)
    rep.add_unpriced(L, "slab: pc_error")
    for status, where in (("OK", "unpriced_review"), ("ABAIXO_DA_REGUA", "unpriced_review"), ("MATCH_REVIEW", "review")):
        deal.status = status
        rep.flush([deal], "t")
        saved = json.loads((tmp_path / "comc_deals_t_latest.json").read_text(encoding="utf-8"))
        assert {k: len(saved[k]) for k in ("deals", "below_rule", "review", "unpriced_review") if saved[k]} == {where: 1}


def test_linha_gravada_em_revisao_sem_motivo_nao_volta_a_ok():
    from comc_summary import split_buckets
    ok, _, review, _ = split_buckets({"deals": [{"status": "MATCH_REVIEW", "confidence": 1, "margin_pct": 50.0}]})
    assert ok == [] and review[0]["review_reasons"] == "motivo não gravado"


def test_arquivo_gravado_antes_da_regra_nao_volta_limpo(scan):
    """JSON velho com a linha "OK", de arbitragem ou de graduação: sem `version_doubts`, ninguém conferiu a versão."""
    from comc_summary import build_markdown, split_buckets, split_grading_buckets
    row = scan(_index(["Eevee"], ("Holofoil",)), next(iter(_offers(("Secret",), NM, False))), NM).as_row()
    assert len(split_buckets({"deals": [row]})[0]) == 1
    old = {k: v for k, v in row.items() if k != "version_doubts"}
    for payload, split in (({"deals": [old]}, split_buckets), ({"mode": "grading", "deals": [{**old, "mode": "grading"}]}, split_grading_buckets)):
        ok, below, review, _ = split(payload)
        assert ok == below == [] and review[0]["review_reasons"] == "gravada antes da regra: refazer o scan" and review[0]["margin_pct"] is None
        assert "gravada antes da regra: refazer o scan: 1" in build_markdown(payload)


@pytest.mark.parametrize("extra", [{}, {"listing_type": "PSA 10", "ref_source": "pricecharting-sales", "ref_n_sales": 5},
                                   {"listing_type": "Raw LP", "ref_source": "pricecharting-sales-lp", "ref_n_sales": 5}, {"mode": "grading"}])
@pytest.mark.parametrize("doubt", [{"version_doubts": "Mirror não diz qual é a versão"}, {"card_variation": "staff só na oferta"}, {"confidence": 0.5}])
def test_uma_porta_so_para_carta_solta_slab_lp_e_graduacao(extra, doubt):
    from comc_scanner.reporter import classify_row
    row = {"confidence": 1.0, "price_field": "market", "tcg_reference": 100.0, "version_doubts": "", **extra}
    assert classify_row(row)[0] == "OK" and classify_row({**row, **doubt})[0] == "MATCH_REVIEW"


@pytest.mark.parametrize("mode", ["", "grading"])
def test_todo_aviso_do_arquivo_aparece_no_texto(mode):
    """Aviso que está no CSV ou no JSON e some no markdown engana quem só lê o texto."""
    from comc_scanner.reporter import render_grading_table, render_rows_table
    row = {"confidence": 1.0, "price_field": "mid", "tcg_reference": 100.0, "comc_price": 50.0, "version_doubts": "Mirror não diz qual é a versão",
           "card_variation": "staff só na oferta", "ref_variant_issue": "reverse só na oferta", "acquisition_review": "fotos pendentes; população não verificada",
           "raw_check": "error", "ref_liquidity": "low", "grading_top_liquidity": "low", "grading_pop_issue": "censo n/d", "mode": mode}
    text = (render_grading_table if mode else render_rows_table)([row])
    for seen in ("Mirror não diz", "staff só na oferta", "reverse só na oferta", "população não verificada", "baixa-liquidez", "mid",
                 *(("censo n/d",) if mode else ("sem-checagem-de-vendas",))):
        assert seen in text, seen


# --- liquidez não verificada --------------------------------------------------------------------------

@pytest.mark.parametrize("check", ["error", "missing", "off"])
def test_liquidez_nao_verificada_mostra_a_margem_fora_do_ranking(scan, tmp_path, check):
    from comc_scanner.reporter import classify_row
    from comc_summary import build_markdown
    deal = scan(_index(["Eevee"], ("Holofoil",)), next(iter(_offers(("Secret",), NM, False))), NM)
    deal.raw_check = check
    deal.status, reasons = classify_row(deal.as_row())
    deal.review_reasons = tuple(reasons)
    assert deal.status == "ABAIXO_DA_REGUA" and reasons == ["liquidez-não-verificada"]
    printed = pl.Reporter(_settings(tmp_path)).flush([deal], "t")
    saved = json.loads((tmp_path / "comc_deals_t_latest.json").read_text(encoding="utf-8"))
    assert saved["count"] == 0 == len(saved["deals"]) and saved["below_rule"][0]["margin_pct"] == 50.0
    for text in (printed, build_markdown(saved), build_markdown({**saved, "deals": saved["below_rule"], "below_rule": []})):   # JSON antigo
        assert "Só abaixo da régua" in text and "liquidez-não-verificada" in text and "| 50.0 |" in text


@pytest.mark.parametrize("qual", ["Confetti", "Galaxy Holo", "Gold Border", "Altered", "Off Center", "Off-Centered", "Crack Ice", "Holo Bleed",
                                  "Build A Bear", "McDonald's", "GameStop"])
def test_venda_de_outra_impressao_sai_da_mediana(monkeypatch, qual):
    _site(monkeypatch, f"Eevee {qual} 074/131 PSA 10", "Eevee 074/131 PSA 10")
    assert [s["title"] for s in pc._card_sales(pc.fetch_page("page"), "Eevee", PRE)] == ["Eevee 074/131 PSA 10"]


# --- a identidade é da oferta, não da carta -----------------------------------------------------------

BASE_URL = "https://www.comc.com/Cards/Pokemon/2025/Pok%c3%a9mon_-_Base/74/Eevee/123"


def _read(scan, url, source=NM, terms=("Secret",), price=50.0):
    L = next(iter(_offers(terms, source, False)))
    L.url, L.item_id, L.price = url, "123", price
    return scan(_index(["Eevee"], ("Holofoil",)), L, source)


@pytest.mark.parametrize("raw_first", [True, False])
@pytest.mark.parametrize("slab_terms", [("Secret",), ("Mirror",)], ids=["slab limpo", "slab em dúvida"])
def test_solta_e_slab_da_mesma_carta_ficam_as_duas(scan, slab_terms, raw_first):
    """Na COMC o `item_id` é da carta: a solta e a PSA 10 têm o mesmo, com endereços diferentes."""
    raw, slab = _read(scan, f"{BASE_URL}/Ungraded/COMC/NM"), _read(scan, f"{BASE_URL}/Graded/PSA/10", SLAB, slab_terms)
    assert raw.listing.item_id == slab.listing.item_id and raw.status == "OK"
    best = pl.BestDeals(0)
    assert [best.add(d, 0.8, 0.0) for d in ((raw, slab) if raw_first else (slab, raw))] == [True, True]
    assert {d.listing.url: d.status for d in best.qualifying()} == {raw.listing.url: "OK", slab.listing.url: slab.status}


@pytest.mark.parametrize("page,total", [("base", 58), ("151", 77), ("evs_auction", 96)])
def test_nenhuma_oferta_das_paginas_salvas_some_na_juncao(scan, page, total):
    from pathlib import Path

    from comc_scanner.comc_scraper import parse_page
    offers = parse_page((Path(__file__).parent / "fixtures" / f"comc_graded_{page}_capture.html").read_text(encoding="utf-8"))
    best, deal = pl.BestDeals(0), _read(scan, "x")
    from dataclasses import replace
    assert len(offers) == total == sum(best.add(replace(deal, listing=L), 0.8, 0.0) for L in offers) == len(best.qualifying())


def test_a_mesma_oferta_com_o_endereco_escrito_de_outro_jeito():
    def key(url):
        return ComcListing(raw_name="Eevee", price=1.0, url=url, item_id="123").offer_id
    url = f"{BASE_URL}/Ungraded/COMC/NM"
    for same in (url.replace("https://www.comc.com", ""), url.replace("www.", ""), url.replace("%c3%a9", "%C3%A9"), url.replace("%c3%a9", "é"),
                 url + "/", url.upper().replace("HTTPS://WWW.COMC.COM", "https://www.comc.com")):
        assert key(same) == key(url), same
    for other in (url.replace("/NM", "/LP"), url.replace("/123/", "/124/"), url.replace("Ungraded/COMC/NM", "Graded/PSA/10"), url + "?x=1"):
        assert key(other) != key(url), other
    assert key("") == "123"


@pytest.mark.parametrize("doubt_first", [False, True])
@pytest.mark.parametrize("source,price", [(NM, 90.0), (SLAB, 90.0), (LP, 90.0)])
def test_duvida_abaixo_do_corte_vence_a_leitura_limpa(scan, source, price, doubt_first):
    """A mesma oferta limpa a US$ 50 e depois "Mirror" acima do corte: a segunda leitura não pode sumir antes da junção."""
    url = f"{BASE_URL}/x"
    clean, doubt = _read(scan, url, source), _read(scan, url, source, ("Mirror",), price)
    assert clean.status == "OK" and doubt.below_cut and doubt.status == "MATCH_REVIEW"
    best = pl.BestDeals(0)
    assert [best.add(d, 0.8, 0.3) for d in ((doubt, clean) if doubt_first else (clean, doubt))] == ([False, True] if doubt_first else [True, False])
    assert best.qualifying() == [doubt] and doubt.as_row()["margin_pct"] is None
    alone = pl.BestDeals(0)                       # sozinha, continua fora da entrega: não passou no corte
    alone.add(doubt, 0.8, 0.3)
    assert alone.qualifying() == [] == alone.low_conf()
    assert _read(scan, url, source, ("Secret",), price) is None       # limpa e acima do corte: morre no funil, como antes


@pytest.mark.parametrize("doubt_first", [False, True])
def test_duvida_abaixo_do_corte_no_scan_inteiro(tmp_path, monkeypatch, checked_by_sales, doubt_first):
    from tests.test_precos_rodada_b_2312 import _char, _run
    clean = _char("a", "Pokemon Base Set - Base", price=50.0)
    doubt = _char("a", "Pokemon Base Set - Base - Mirror", price=90.0)
    page = [doubt, clean] if doubt_first else [clean, doubt]
    others = [_char(f"b{i}", "Pokemon Base Set - Base", price=50.0) for i in range(8)]
    sc, _ = _run(tmp_path, monkeypatch, {"Base Set": 100.0}, [*page, *others])
    saved = json.loads((tmp_path / "comc_deals_t_latest.json").read_text(encoding="utf-8"))
    assert (saved["count"], len(saved["review"])) == (8, 1) and "Mirror não diz" in saved["review"][0]["review_reasons"]
    assert sc.stats["below_discount"] == 1 and sc.stats["dedup_dropped"] == 0


# --- vendas de outra impressão e carta sem versão comum -----------------------------------------------

SOLD = [t for t in SAYS if SAYS[t] - {FILLER, SAME, HOLO, UNLIMITED}]       # "Holo" e "Unlimited" são a própria carta comum


@pytest.mark.parametrize("term", SOLD)
def test_venda_com_termo_conhecido_fica_fora_da_mediana_da_comum(monkeypatch, term):
    """Todo termo de versão que a classificação conhece também tira a venda da conta: solta, LP e slab."""
    plain = ["Eevee 074/131 PSA 10", "Eevee 074/131 LP", "Eevee 074/131"]
    _site(monkeypatch, *plain, *(t.replace("Eevee", f"Eevee {term}") for t in plain))
    sales = pc._card_sales(pc.fetch_page("page"), "Eevee", PRE)
    kept = [*pc.comparable_sales(sales, "PSA", 10.0), *pc.lp_sales(sales), *pc.ungraded_sales(sales)]
    assert {s["title"] for s in kept} == set(plain)


@pytest.mark.parametrize("card,title,stays", [
    ("Eevee (Textured)", "Eevee Textured PSA 10", True), ("Eevee (Glossy)", "Eevee Glossy PSA 10", True),
    ("Silver Mirror", "Silver Mirror 89/122 PSA 10", True), ("Silver Mirror", "Silver Mirror Mirror Foil PSA 10", False),
    ("Eevee (Non-Holo)", "Eevee Non-Holo PSA 10", True), ("Pikachu (E3 Stamped)", "Pikachu E3 Stamped PSA 10", True),
    ("Pikachu", "Pikachu E3 Promo PSA 10", False), ("Pikachu", "Pikachu #E3 PSA 10", True), ("Pikachu", "Pikachu TG-E3/E30 PSA 10", True)])
def test_termo_que_e_da_propria_carta_nao_tira_a_venda(monkeypatch, card, title, stays):
    _site(monkeypatch, title)
    assert len(pc._card_sales(pc.fetch_page("page"), card, PRE)) == stays


@pytest.mark.parametrize("finishes,kept", [(("Normal", "Reverse Holofoil"), 6), (("Holofoil",), 3)])
def test_venda_non_holo_conta_na_carta_que_nao_e_holo(monkeypatch, finishes, kept):
    """Caso real das páginas salvas: "Charmander PSA 7 Non Holo" é a própria carta comum. Numa carta holo, é a de deck."""
    from comc_scanner.matcher import plain_card
    _site(monkeypatch, *["Eevee 074/131 PSA 10"] * 3, *["Eevee 074/131 Non Holo PSA 10"] * 3)
    from comc_scanner.grading import parse_grade
    ref = pc.graded_reference("Eevee", "074/131", PRE, parse_grade("PSA", "10"), plain=plain_card(finishes))
    assert ref.n_sales == kept


def test_a_solta_a_lp_e_o_slab_leem_as_vendas_pelo_acabamento_da_carta(scan, monkeypatch):
    seen = []
    real = pc._card_sales
    monkeypatch.setattr(pc, "_card_sales", lambda page, name, label="", plain=False: seen.append(plain) or real(page, name, label, plain))
    for subs, plain in ((("Normal",), True), (("Holofoil",), False)):
        for source in (LP, SLAB):
            scan(_index(["Eevee"], subs), next(iter(_offers(("Secret",), source, False))), source)
            assert seen.pop() is plain and not seen


@pytest.mark.parametrize("sub,name", [("Reverse Holofoil", "Reverse"), ("1st Edition Holofoil", "1ª edição"), ("1st Edition", "1ª edição")])
@pytest.mark.parametrize("terms", [("Secret",), ("Holo",)])
def test_carta_so_reverse_ou_1a_edicao_com_oferta_calada(scan, sub, name, terms):
    for source in (NM, LP, SLAB):
        deal = scan(_index(["Eevee"], (sub,)), next(iter(_offers(terms, source, False))), source)
        assert deal.review_reasons[0] == f"a carta só existe em {name} no catálogo, e a oferta não diz", source


@pytest.mark.parametrize("reverse", ["reverse", "reverse-holofoil"])
def test_tcgdex_no_formato_da_documentacao(scan, reverse):
    """Exemplo de tcgdex.dev/markets-prices: carta com Normal e Reverse, sem a chave `holofoil`. A oferta sem rótulo segue limpa.
    O exemplo não mostra `productId`; o código o exige e, sem ele, a carta fica sem preço (igual à main)."""
    def card(extra):
        price = {"lowPrice": 90.0, "midPrice": 105.0, "highPrice": 200.0, "marketPrice": 100.0, "directLowPrice": 95.0, **extra}
        return tcgdex_client._adapt_card({"name": "Eevee", "localId": "074", "rarity": "Rare", "pricing": {"tcgplayer": {
            "updated": "2026-12-24", "unit": "USD", "normal": price, reverse: price}}})
    product, prices = card({"productId": 7})
    index = TcgIndex()
    index.add_group(1, PRE, "X", [product], prices)
    deal = scan(index, next(iter(_offers(("Secret",), NM, False))), NM)
    assert deal.status == "OK" and [f[:7] for f in deal.finishes] == ["Normal", "Reverse"], deal.review_reasons
    assert card({}) is None


def test_mirror_no_nome_da_carta_nao_e_versao(scan):
    """"Silver Mirror" é o nome da carta; "Silver Mirror - Mirror Foil" diz uma versão."""
    index = _index(["Silver Mirror"], ("Holofoil",))
    for terms, clean in ((("Secret",), True), (("Mirror",), False)):
        L = next(iter(_offers(terms, NM, False)))
        L.raw_name = "Silver Mirror"
        assert ("Mirror não diz qual é a versão" not in scan(index, L, NM).review_reasons) is clean
