"""Sinais de referência duvidosa (Matheus, 2026-12-22: "Aplique os cinco", item 1): o market
do TCGplayer comparado com o preço médio e o menor anúncio do próprio TCGplayer, e a marca de
quando a checagem com vendas reais não rodou."""
from pathlib import Path

import pytest

import comc_summary

from comc_scanner import pipeline as pl
from comc_scanner.config import load_settings
from comc_scanner.grading_mode import classify_grading_row
from comc_scanner.models import ComcListing
from comc_scanner.pricecharting_client import PcError, SalesRef
from comc_scanner.reporter import classify_row, render_row_line, row_notes
from comc_scanner.tcg_index import TcgIndex


def _row(**over):
    row = {"version_doubts": "", "confidence": 0.95, "ref_source": "tcgplayer", "price_field": "market", "listing_type": "Raw NM",
           "condition": "NM", "tcg_reference": 100.0, "comc_price": 70.0, "margin_pct": 30.0,
           "tcg_low": 80.0, "tcg_mid": 105.0, "era": "recent"}
    return {**row, **over}


def test_healthy_reference_stays_ok():
    assert classify_row(_row()) == ("OK", []) and row_notes(_row()) == []


@pytest.mark.parametrize("over,reason", [
    ({"tcg_mid": 71.0}, "market÷médio(71.00)"),
    ({"tcg_low": 49.9}, "market÷menor-anúncio(49.90)"),
    ({"tcg_low": 49.9, "era": "unknown"}, "market÷menor-anúncio(49.90)")])
def test_inflated_market_goes_to_review(over, reason):
    status, reasons = classify_row(_row(**over))
    assert status == "MATCH_REVIEW" and reasons == [reason]


def test_thresholds_are_exclusive():
    assert classify_row(_row(tcg_mid=100 / 1.4 + 0.01, tcg_low=50.0))[0] == "OK"


@pytest.mark.parametrize("era", ["vintage", "middle"])
def test_old_set_low_listing_is_only_a_note(era):
    """Em set antigo o menor anúncio costuma ser cópia estragada: avisa sem rebaixar."""
    row = _row(tcg_low=20.0, era=era)
    assert classify_row(row)[0] == "OK" and "market÷menor-anúncio(20.00)" in row_notes(row)
    assert classify_row(_row(tcg_mid=50.0, era=era))[0] == "MATCH_REVIEW"
    assert row_notes(_row(tcg_low=65.0, era=era)) == []


@pytest.mark.parametrize("low,mid", [(None, None), (0.0, 0.0), ("", "")])
def test_missing_prices_are_no_signal(low, mid):
    row = _row(tcg_low=low, tcg_mid=mid)
    assert classify_row(row)[0] == "OK" and row_notes(row) == []


def test_cheaper_copy_on_tcgplayer_is_noted():
    row = _row(tcg_low=70.0)  # igual ao preço da COMC já conta
    assert classify_row(row)[0] == "OK" and row_notes(row) == ["TCGplayer-a-partir-de(70.00)"]
    assert row_notes(_row(tcg_low=70.01)) == []


def test_slab_and_fallback_price_have_no_such_signal():
    slab = _row(ref_source="pricecharting-sales", listing_type="PSA 10", ref_n_sales=5, tcg_low=1.0, tcg_mid=1.0)
    assert classify_row(slab)[0] == "OK"
    assert classify_row(_row(price_field="low", tcg_mid=10.0))[1] == ["preço:low"]


def test_grading_raw_value_uses_the_mid_signal():
    row = {"version_doubts": "", "confidence": 0.95, "price_field": "market", "tcg_reference": 100.0, "tcg_mid": 50.0,
           "grading_top_n_sales": 5, "grading_ev": 10.0, "grading_ev_roi_pct": 20.0}
    assert classify_grading_row(row) == ("MATCH_REVIEW", ["cru:market÷médio(50.00)"])
    assert classify_grading_row({**row, "tcg_mid": 95.0})[0] == "OK"
    assert classify_grading_row({**row, "price_field": "mid"})[1] == ["cru:mid"]


def _deal(monkeypatch, tmp_path, link, plausibility=None, era="recent", low=80.0, mid=105.0):
    s = load_settings(env_file=Path("/nonexistent.env"))
    s.results_dir = tmp_path
    idx = TcgIndex()
    idx.add_group(1, "Test Set", "TS",
                  [{"productId": 1, "name": "Mew", "url": "https://www.tcgplayer.com/product/1",
                    "extendedData": [{"name": "Number", "value": "1"}, {"name": "Rarity", "value": "Holo Rare"}]}],
                  [{"productId": 1, "subTypeName": "Holofoil", "marketPrice": 100.0, "lowPrice": low, "midPrice": mid}])
    monkeypatch.setattr(pl, "product_page_url", link)
    monkeypatch.setattr(pl, "raw_plausibility", plausibility or (lambda *a, **k: None))
    L = ComcListing(raw_name="Mew", price=70.0, url="https://www.comc.com/x", set_hint="Pokemon Test Set - Base",
                    number_hint="1", condition="NM", item_id="1")
    return pl.Scanner(s).process_listing(L, idx, "test set", "raw", era=era)


def _raise(*a, **k):
    raise PcError("fora do ar")


def test_row_says_when_the_sales_check_did_not_run(monkeypatch, tmp_path):
    """Antes a carta saía "OK" sem dizer que a trava de preço absurdo estava parada."""
    for link, plaus in ((_raise, None), (lambda *a, **k: "https://pc/x", _raise), (lambda *a, **k: None, None)):
        row = _deal(monkeypatch, tmp_path, link, plaus).as_row()
        assert "sem-checagem-de-vendas" in row_notes(row) and "sem-checagem-de-vendas" in render_row_line(row, 1)


def test_row_with_real_sales_check_has_no_warning(monkeypatch, tmp_path):
    link = lambda *a, **k: "https://pc/x"  # noqa: E731
    ref = SalesRef(price=95.0, n_sales=4, window_days=180, liquidity="ok", url="https://pc/x", label="vendas")
    row = _deal(monkeypatch, tmp_path, link, lambda *a, **k: ref).as_row()
    assert row["raw_check"] == "ok" and row_notes(row) == []
    row = _deal(monkeypatch, tmp_path, link).as_row()  # página existe, menos de 3 vendas
    assert row["raw_check"] == "missing" and row_notes(row) == ["sem-checagem-de-vendas"]


def test_delivery_says_how_many_rows_were_not_checked():
    rows = [_row(raw_check=c, name="Mew") for c in ("ok", "error", "missing", "")]
    text = comc_summary.build_markdown({"deals": rows})
    assert "não rodou em 2 de 3 cartas soltas" in text
    assert "não rodou em" not in comc_summary.build_markdown({"deals": rows[:1] + rows[3:]})


def test_scan_status_and_delivery_agree_on_era(monkeypatch, tmp_path):
    for era, status in (("recent", "MATCH_REVIEW"), ("vintage", "ABAIXO_DA_REGUA")):
        deal = _deal(monkeypatch, tmp_path, lambda *a, **k: None, era=era, low=20.0)
        assert deal.status == status == classify_row(deal.as_row())[0]
        assert deal.as_row()["tcg_low"] == 20.0 and deal.as_row()["tcg_mid"] == 105.0
