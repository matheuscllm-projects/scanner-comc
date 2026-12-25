"""Reporting: console markdown table + JSON/CSV files (fonte ÚNICA do formato de linha).

A tabela canônica de entrega (modelo MYP, cross-scanner) tem UMA fonte: as funções
`render_rows_table`/`render_row_line` daqui. `comc_summary.py` (a ferramenta de
entrega) só reparte as linhas em baldes e reusa estas funções — nunca montar
tabela à mão.

Colunas: # | Margem venda % | ROI aquisição % | COMC$ | Ref$ | Spread$ | Pokémon | Carta | Set |
Idioma | Tipo | Ref | Conf | Status | Links
- `Margem venda %` = (ref − COMC)/ref; `Spread$` = ref − COMC (bruto, sem taxas);
  `ROI aquisição %` = spread/COMC (nomenclatura do operador, 2026-09-02);
- `Carta` = nome + número de coleção ("Pikachu 173/165");
- `Tipo` = "Raw NM" / "Raw LP" (EX-NM só na revisão sem preço) ou o rótulo da nota do slab ("PSA 10",
  "CGC 10 Pristine", "BGS 10 Black Label");
- `Ref` = de onde veio o preço de referência: "TCG market|mid|low" (TCGplayer via
  tcgcsv, raw NM) ou "PC vendas <nota|LP> (n=…, mês..mês)" (PriceCharting: mediana
  de vendas concluídas da mesma carta, variante, certificadora e nota — ou LP);
  JSON antigo: "PC coluna <nota> (antigo)";
- `Status` = OK ou MATCH_REVIEW (a conferir: sem margem, ROI, spread, ranking nem Top N) + motivos (confiança < trust, slab×ref-raw,
  preço mid/low, vendas<3, coluna÷vendas, formato antigo) + notas que NÃO mudam
  o status (`baixa-liquidez(365d)`);
- `Links` = "[oferta](url COMC) · [referência](url onde conferir o preço)".

Compatibilidade de leitura: JSONs gravados antes da PR A trazem `profit_abs` (usado
como spread) e `ref_source` "pricecharting"/"pricecharting-proxy" (marcados como
antigos, nunca OK).
"""
from __future__ import annotations

from .chat_format import reference_price

import csv
import json
import logging
import time
from collections import Counter
from pathlib import Path

from .config import Settings
from .grading_mode import MARKET_OVER_MID_MAX, classify_grading_row, grading_row_notes, is_grading_row
from .models import STATUS_BELOW_RULE, STATUS_OK, STATUS_REVIEW, Deal, card_doubts, stored_review
from .ranking import sort_rows

log = logging.getLogger("comc_scanner.reporter")

# Confidence at/above which a match is treated as solid; below it the row is
# MATCH_REVIEW so the operator double-checks the card↔reference pairing.
TRUST_CONFIDENCE = 0.90
# TCGplayer reference chain market -> mid -> low ("market" = real observed sale).
TRUSTED_PRICE_FIELD = "market"
# Mínimo de vendas comparáveis para a mediana valer como referência OK (1–2 = "thin").
MIN_COMPARABLE_SALES = 3
# Coluna exata do PriceCharting (informativa) mais longe que isto da mediana de vendas
# → sanidade falhou → revisar.
COLUMN_DEVIATION_MAX = 0.30
# Referência raw NM (TCGplayer market) mais longe que isto da mediana de vendas de carta
# solta no PriceCharting → plausibilidade falhou → revisar (o preço NÃO muda).
UNCHECKED = ("error", "missing", "off")       # `raw_check` de quem não foi comparado com ≥3 vendas reais
UNVERIFIED_LIQUIDITY = "liquidez-não-verificada"
RAW_SALES_DEVIATION_MAX = 0.40
# Referência duvidosa com dados do próprio TCGplayer (2026-12-22): market acima de 1,4× o
# preço médio dos anúncios, ou acima de 2× o menor anúncio (mesmo limite dos scanners de
# Dragon Ball e One Piece). O menor anúncio vale para QUALQUER condição: em set antigo costuma
# ser uma cópia estragada, então ali o segundo sinal é só nota. Era desconhecida = revisa.
MARKET_OVER_LOW_MAX = 2.0
OLD_ERAS = ("vintage", "middle")
# Desconto (%) a partir do qual a linha é "boa demais": vai para MATCH_REVIEW, nunca é
# descartada (0 desliga). O run grava o valor usado no JSON (`extreme_discount_percent`).
EXTREME_DISCOUNT_PERCENT = 60

_SALES_SOURCE_PREFIX = "pricecharting-sales"   # "pricecharting-sales" | "pricecharting-sales-lp"
_LEGACY_COLUMN_SOURCE = "pricecharting"        # JSON antigo: coluna do PC como referência
_LEGACY_PROXY_SOURCE = "pricecharting-proxy"   # JSON antigo: bucket genérico / nota vizinha

_TABLE_COLS = [
    ("rank", "#"),
    ("margin_pct", "Margem venda %"),
    ("roi_pct", "ROI aquisição %"),
    ("comc_price", "COMC$"),
    ("tcg_reference", "Ref$"),
    ("spread_abs", "Spread$"),
    ("pokemon", "Pokémon"),
    ("card_number", "Carta"),
    ("set", "Set"),
    ("language", "Idioma"),
    ("listing_type", "Tipo"),
    ("ref_label", "Ref"),
    ("confidence", "Conf"),
    ("status", "Status"),
    ("seller", "Vendedor"),
    ("acquisition_review", "Revisão aquisição"),
    ("links", "Links"),
]
_MAXW = {"card_number": 34, "set": 26, "listing_type": 20, "pokemon": 14,
         "grading_type": 28}

# Rótulos do funil (spec §13) — usados no log final e no cabeçalho da entrega.
# Ordem = ordem lógica do funil (triagem → match → referência → limiar → baldes).
FUNNEL_LABELS = [
    ("seen", "Listagens analisadas"),
    ("skip_graded_in_raw", "Ignoradas: gradada na passada raw"),
    ("skip_raw_in_slab", "Ignoradas: solta na passada de slabs"),
    ("skip_grade_unparsed", "Ignoradas: nota do slab não reconhecida"),
    ("skip_grade_out_of_scope", "Ignoradas: nota fora do escopo"),
    ("skip_other_set", "Sem preço: carta de OUTRO set, não carregado neste run (conferir)"),
    ("skip_condition", "Ignoradas: condição fora do permitido (NM em todas as eras; "
                       "EX-NM vai para revisão sem preço; LP só com referência LP)"),
    ("skip_language", "Ignoradas: idioma não selecionado"),
    ("foreign_discovery", "Não-inglês: descobertas sem referência equivalente"),
    ("skip_price_floor", "Ignoradas: abaixo do piso US$"),
    ("skip_price_ceiling", "Ignoradas: acima do teto US$ (--max-price)"),
    ("skip_not_iconic", "Ignoradas: Pokémon fora da lista"),
    ("condition_review", "EX-NM separadas para revisão sem preço presumido"),
    ("match_failed", "Matches rejeitados (carta não identificada)"),
    ("pattern_mismatch", "Sem preço: padrão especial (bola, Energy Symbol) só na oferta ou só na "
                         "referência (conferir)"),
    ("skip_rarity", "Ignoradas: raridade (chase-only)"),
    ("slab_no_reference", "Slabs sem vendas comparáveis (mesma certificadora+nota+variante) "
                          "— sem referência"),
    ("slab_pc_error", "Slabs com ERRO na fonte PriceCharting (rede/bloqueio/layout)"),
    ("slab_page_not_saved", "Slabs SEM AVALIAÇÃO: falta salvar a página do PriceCharting"),
    ("slab_grade_malformed", "Slabs com nota ilegível"),
    ("lp_prefilter", "Raw LP acima do pré-filtro (COMC > ref NM × (1 − desconto mín.))"),
    ("lp_no_reference", "Raw LP sem ≥3 vendas LP comparáveis — sem referência"),
    ("lp_pc_error", "Raw LP com ERRO na fonte PriceCharting"),
    ("lp_page_not_saved", "Raw LP SEM AVALIAÇÃO: falta salvar a página do PriceCharting"),
    ("below_discount", "Descartadas: desconto abaixo do mínimo"),
    ("grading_pc_error", "Grading: ERRO na fonte PriceCharting (rede/bloqueio/layout)"),
    ("grading_page_not_saved", "Grading SEM AVALIAÇÃO: falta salvar a página do PriceCharting"),
    ("grading_no_page", "Grading: sem página da carta/variante no PriceCharting"),
    ("grading_no_top_reference", "Grading: nota máxima sem venda comparável — sem referência"),
    ("grading_top_below_cost", "Grading: nem a nota máxima paga o custo total (COMC + graduar)"),
    ("pc_link_missing", "Raw aprovadas sem página no PriceCharting (link [referência] = TCGplayer)"),
    ("pc_link_error", "Raw aprovadas com ERRO na fonte PriceCharting ao buscar o link (= TCGplayer)"),
    ("raw_page_not_saved", "Raw aprovadas sem conferência: falta salvar a página do PriceCharting"),
    ("raw_plausibility_ok", "Raw aprovadas com plausibilidade (mediana de vendas de carta solta) calculada"),
    ("raw_plausibility_missing", "Raw aprovadas sem ≥3 vendas de carta solta para plausibilidade"),
    ("raw_plausibility_error", "Raw aprovadas com ERRO na fonte PriceCharting na plausibilidade"),
    ("ok", "Aprovadas OK (antes da dedupe)"),
    ("below_rule", "Só abaixo da régua (antes da dedupe)"),
    ("review", "A conferir, fora do cálculo (antes da dedupe)"),
    ("low_confidence", "Balde low-confidence (antes da dedupe)"),
    ("dedup_dropped", "Duplicadas removidas (mesma listagem vista mais de uma vez)"),
    ("listing_errors", "Listagens com erro interno (puladas)"),
    ("reference_errors", "FONTE DE PREÇO (TCGplayer/tcgcsv) FORA DO AR — grupo não varrido"),
    ("sets_wrong_path", "Sets NÃO varridos: caminho do catálogo aponta para outro set"),
    ("sets_other_language_only", "Sets em que NENHUMA carta estava no idioma pedido (conferir o caminho)"),
    ("sets_empty", "Sets com a vitrine VAZIA na COMC (conferir o caminho do catálogo)"),
    ("sets_without_reference", "Sets SEM nenhuma fonte de preço (cartas não avaliadas)"),
    ("comc_errors", "Sets/passadas que a COMC bloqueou ou não carregou"),
    ("comc_aborted", "RUN ABORTADO (browser fechado / COMC inacessível) — sets restantes não varridos"),
    ("run_stopped_early", "RUN PARADO ANTES DO FIM (tempo máximo ou interrupção) — sets restantes não varridos"),
    ("comc_partial_sets", "Sets/passadas truncados (bloqueio/falha no meio)"),
    ("sets_capped_max_english", "Sets/passadas cortados por --max-selected"),
]
_KNOWN_FUNNEL_KEYS = {k for k, _ in FUNNEL_LABELS}


def funnel_lines(counts: dict) -> list[str]:
    """Linhas 'rótulo: N' do funil (só as com valor > 0, mais 'analisadas'); contadores
    sem rótulo conhecido aparecem como 'outros: k=v' (nunca somem da entrega)."""
    out = []
    for key, label in FUNNEL_LABELS:
        n = int(counts.get(key, 0) or 0)
        if n or key == "seen":
            out.append(f"{label}: {n}")
    extra = {k: v for k, v in counts.items() if k not in _KNOWN_FUNNEL_KEYS and v}
    if extra:
        out.append("outros: " + ", ".join(f"{k}={v}" for k, v in sorted(extra.items())))
    return out


def _price_field(row: dict) -> str:
    return "" if row.get("price_field") is None else str(row.get("price_field")).strip()


def _source(row: dict) -> str:
    return str(row.get("ref_source") or "tcgplayer")


def _float_or_none(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def reference_doubts(row: dict) -> tuple[list[str], list[str]]:
    """(motivos, notas) de referência raw duvidosa, só com o que o TCGplayer já informa.
    Dado ausente ou zero = sem sinal."""
    if _source(row) != "tcgplayer" or _price_field(row) != TRUSTED_PRICE_FIELD:
        return [], []
    ref = _float_or_none(row.get("tcg_reference")) or 0.0
    low, mid = _float_or_none(row.get("tcg_low")), _float_or_none(row.get("tcg_mid"))
    reasons: list[str] = []
    notes: list[str] = []
    if mid and mid > 0 and ref > mid * MARKET_OVER_MID_MAX:
        reasons.append(f"market÷médio({mid:.2f})")
    old = str(row.get("era") or "") in OLD_ERAS
    if low and low > 0:
        if ref > low * MARKET_OVER_LOW_MAX:
            text = f"market÷menor-anúncio({low:.2f})"
            (notes if old else reasons).append(text)
        elif not old and low <= (_float_or_none(row.get("comc_price")) or 0.0):
            notes.append(f"TCGplayer-a-partir-de({low:.2f})")
    return reasons, notes


def classify_row(row: dict, trust: float = TRUST_CONFIDENCE,
                 extreme_pct: int = EXTREME_DISCOUNT_PERCENT) -> tuple[str, list[str]]:
    """(status, motivos) de uma linha: a única porta que separa limpa de "a conferir", na coleta, no relatório e no JSON
    relido (a de graduação segue para `classify_grading_row`). OK só quando: confiança ≥ trust E a referência é
    (raw NM) preço 'market' real do TCGplayer, ou (slab/LP) mediana de ≥3 vendas
    comparáveis cuja coluna informativa (se houver) não destoa >30%.

    Motivos de MATCH_REVIEW:
    - `confiança<x`      — match carta↔referência abaixo do limiar do run;
    - `slab×ref-raw`     — slab com referência de carta solta (nunca OK);
    - `preço:mid|low`    — TCGplayer sem preço market (fallback, não é venda real);
    - `vendas<3(n=…)`    — mediana com 1–2 vendas ("thin"); n ausente = desconhecido, não flaga;
    - `coluna÷vendas(c)` — coluna exata do PC >30% longe da mediana de vendas;
    - `ref~proxy` / `ref=coluna(antigo)` — JSON gravado antes da PR A (formato antigo);
    - `TCG÷vendas-raw(m)`  — raw NM: TCGplayer market >40% longe da mediana de vendas de
      carta solta (plausibilidade; o preço NÃO é trocado);
    - `impressão≠ref(…)`   — raw NM: oferta e referência são impressões diferentes (1st
      edition, reverse, shadowless, cosmos, staff, prerelease, jumbo…);
    - `versão-especial(…)` — a oferta é uma versão da carta que a referência não nomeia
      ("Pokemon League", "#49.2"): raw, LP e slab;
    - `Mirror não diz qual é a versão`, `… sem preço próprio`, `mais de um acabamento possível`, `versão mais cara…` —
      termo ou acabamento que a referência não confirma, em qualquer fonte de preço (`matcher._version_doubts`);
    - `market÷médio(m)`    — raw NM: TCGplayer market acima de 1,4× o preço médio dos anúncios;
    - `market÷menor-anúncio(m)` — idem, acima de 2× o menor anúncio (em set antigo é nota);
    - `desconto-extremo(≥N%)` — desconto ≥ `extreme_pct`: bom demais, revisar (nunca descartar).
    ABAIXO_DA_REGUA: `liquidez-não-verificada` sozinha (a comparação com vendas não rodou ou achou menos de 3).
    Baixa liquidez (≥3 vendas só em 365 dias) NÃO entra aqui — é nota (`row_notes`).
    """
    if is_grading_row(row):
        return classify_grading_row(row, trust=trust)
    if stored := stored_review(row):
        return STATUS_REVIEW, stored
    reasons: list[str] = []
    if row.get("unpriced_reason"):
        reasons.append(str(row["unpriced_reason"]))
    if _source(row) == "tcgplayer" and str(row.get("condition") or "").strip().lower() == "ex-nm":
        reasons.append("EX-NM≠NM")
    try:
        conf = float(row.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    if conf < trust:
        reasons.append(f"confiança<{trust:.2f}")
    source = _source(row)
    field = _price_field(row)
    listing_type = str(row.get("listing_type") or "")
    if source == "tcgplayer" and listing_type and not listing_type.startswith("Raw"):
        reasons.append("slab×ref-raw")  # slab com referência de carta solta: nunca OK
    if source == "tcgplayer" and field and field != TRUSTED_PRICE_FIELD:
        reasons.append(f"preço:{field}")
    if source.startswith(_SALES_SOURCE_PREFIX):
        raw_n = row.get("ref_n_sales")
        if raw_n is not None:  # ausente = desconhecido (JSON antigo), não zero
            try:
                n = int(raw_n)
            except (TypeError, ValueError):
                n = None
            if n is not None and n < MIN_COMPARABLE_SALES:
                reasons.append(f"vendas<{MIN_COMPARABLE_SALES}(n={n})")
    col = _float_or_none(row.get("ref_column_price"))
    ref = _float_or_none(row.get("tcg_reference")) or 0.0
    if col is not None and ref > 0 and abs(col - ref) / ref > COLUMN_DEVIATION_MAX:
        reasons.append(f"coluna÷vendas({col:.2f})")
    if source == _LEGACY_PROXY_SOURCE:
        reasons.append("ref~proxy")
    elif source == _LEGACY_COLUMN_SOURCE:
        reasons.append("ref=coluna(antigo)")
    reasons.extend(card_doubts(row))
    if source == "tcgplayer" and row.get("ref_variant_issue"):
        reasons.append(f"impressão≠ref({row['ref_variant_issue']})")
    raw_med = _float_or_none(row.get("raw_sales_median"))
    if source == "tcgplayer" and raw_med and ref > 0 and \
            abs(ref - raw_med) / ref > RAW_SALES_DEVIATION_MAX:
        reasons.append(f"TCG÷vendas-raw({raw_med:.2f})")
    reasons.extend(reference_doubts(row)[0])
    disc = _float_or_none(row.get("margin_pct"))
    if extreme_pct and disc is not None and disc >= extreme_pct:
        reasons.append(f"desconto-extremo(≥{int(extreme_pct)}%)")
    if not reasons and str(row.get("raw_check") or "") in UNCHECKED:      # carta e preço certos: só não se sabe se vende
        return STATUS_BELOW_RULE, [UNVERIFIED_LIQUIDITY]
    return (STATUS_REVIEW if reasons else STATUS_OK), reasons


def row_notes(row: dict) -> list[str]:
    """Notas informativas que NÃO mudam o status: `baixa-liquidez(365d)` quando a
    referência só juntou ≥3 vendas na janela de 365 dias (`ref_liquidity == "low"`);
    `sem-checagem-de-vendas` quando o market do TCGplayer não pôde ser comparado com vendas;
    `TCGplayer-a-partir-de(m)` quando lá já há cópia, de qualquer condição, pelo preço da
    COMC ou menos (só set recente); `market÷menor-anúncio(m)` em set antigo."""
    notes: list[str] = []
    if str(row.get("ref_liquidity") or "") == "low":
        notes.append("baixa-liquidez(365d)")
    if str(row.get("raw_check") or "") in UNCHECKED:
        notes.append("sem-checagem-de-vendas")
    notes.extend(reference_doubts(row)[1])
    return notes


def _status_cell(row: dict, trust: float = TRUST_CONFIDENCE,
                 extreme_pct: int = EXTREME_DISCOUNT_PERCENT) -> str:
    status, reasons = classify_row(row, trust=trust, extreme_pct=extreme_pct)
    return " · ".join([status, *reasons, *row_notes(row)])


def _ref_label(row: dict) -> str:
    """Coluna `Ref`: "PC vendas PSA 9 (n=5, 2026-03..2026-08)" / "PC vendas LP (n=4, …)"
    (mediana de vendas), "TCG market|mid|low" (TCGplayer) ou, em JSON antigo,
    "PC coluna PSA 10 (antigo)" / "PC GRADE 9.5~ (antigo)"."""
    if row.get("unpriced_reason"):
        return "Sem referência equivalente"
    field = _price_field(row)
    source = _source(row)
    if source.startswith(_SALES_SOURCE_PREFIX):
        return f"PC {field}".strip()
    if source == _LEGACY_PROXY_SOURCE:
        return f"PC {field}~ (antigo)"
    if source == _LEGACY_COLUMN_SOURCE:
        return f"PC coluna {field} (antigo)"
    return f"TCG {field}".strip()


def _links_cell(row: dict) -> str:
    """Coluna `Links`: "[oferta](comc_url) · [referência](ref_url|tcg_url)".

    `oferta` = listagem na COMC; `referência` = página da carta no PriceCharting (raw, LP e
    slab; raw cai no TCGplayer se não houver página ou a fonte falhar). Lidos do deal, nunca
    inventados; "—" se nenhum. URLs percent-encodadas (espaço/parênteses quebram o
    markdown).
    """
    from urllib.parse import quote
    parts = []
    comc_url = "" if row.get("comc_url") is None else str(row.get("comc_url"))
    ref_url = row.get("ref_url") or row.get("tcg_url")
    ref_url = "" if ref_url is None else str(ref_url)
    if comc_url:
        parts.append(f"[oferta]({quote(comc_url, safe='%/?&=:+,*')})")
    if ref_url:
        parts.append(f"[referência]({quote(ref_url, safe='%/?&=:+,*')})")
    return " · ".join(parts) if parts else "—"


def _cell(key: str, value: object) -> str:
    if key == "links":
        return "" if value is None else str(value)
    s = "" if value is None else str(value)
    w = _MAXW.get(key)
    if w and len(s) > w:
        s = s[: w - 1] + "…"
    return s.replace("|", "/")


def table_header_lines() -> list[str]:
    header = "| " + " | ".join(label for _, label in _TABLE_COLS) + " |"
    sep = "| " + " | ".join("---" for _ in _TABLE_COLS) + " |"
    return [header, sep]


def render_row_line(row: dict, rank: int, trust: float = TRUST_CONFIDENCE,
                    extreme_pct: int = EXTREME_DISCOUNT_PERCENT) -> str:
    """One canonical table line from a flat deal row (Deal.as_row() or the same
    dict re-read from the Reporter JSON/CSV). `trust` = the run's TRUST_CONFIDENCE
    (gravado no JSON) so the delivery never re-classifies with a different bar.
    JSON antigo (só `profit_abs`): o valor antigo preenche a coluna Spread$."""
    row = dict(row)
    row["rank"] = rank
    if "spread_abs" not in row and "profit_abs" in row:
        row["spread_abs"] = row["profit_abs"]
    row["status"] = _status_cell(row, trust, extreme_pct)
    if row["status"].startswith(STATUS_REVIEW):
        row.update(margin_pct="—", roi_pct="—", spread_abs="—")
    row["ref_label"] = _ref_label(row)
    row["links"] = _links_cell(row)
    row["seller"] = row.get("seller") or "não identificado"
    row["acquisition_review"] = row.get("acquisition_review") or "fotos/condição, vendedor e custos pendentes"
    row["tcg_reference"] = reference_price(row.get("tcg_reference"), row.get("tcg_url") if _source(row) == "tcgplayer" else row.get("ref_url") or row.get("tcg_url"))
    return "| " + " | ".join(_cell(k, row.get(k, "")) for k, _ in _TABLE_COLS) + " |"


def render_rows_table(rows: list[dict], trust: float = TRUST_CONFIDENCE,
                      extreme_pct: int = EXTREME_DISCOUNT_PERCENT) -> str:
    lines = table_header_lines()
    lines.extend(render_row_line(row, rank, trust, extreme_pct) for rank, row in enumerate(rows, 1))
    return "\n".join(lines)


# --- modo grading (2026-11-16) -------------------------------------------------
# Tabela própria: a pergunta deixa de ser "está barata contra a referência?" e vira
# "vale mandar graduar?". Fonte ÚNICA do formato, como a tabela de arbitragem.
_GRADING_COLS = [
    ("rank", "#"),
    ("grading_score", "Pontos"),
    ("grading_ev_roi", "Retorno esperado%"),
    ("grading_total_cost", "Custo$"),
    ("comc_price", "COMC$"),
    ("grading_top", "Nota máx$"),
    ("grading_second", "2ª nota$"),
    ("grading_raw_value", "Crua$"),
    ("grading_gem_rate", "Taxa nota máx%"),
    ("grading_breakeven", "Empate%"),
    ("grading_pop", "Pop nota máx/total"),
    ("grading_sales", "Vendas/mês"),
    ("grading_copies", "Cópias COMC"),
    ("pokemon", "Pokémon"),
    ("card_number", "Carta"),
    ("set", "Set"),
    ("grading_type", "Tipo"),
    ("grading_ref", "Ref"),
    ("confidence", "Conf"),
    ("status", "Status"),
    ("acquisition_review", "Revisão aquisição"),
    ("links", "Links"),
]


def _fmt(value: object, digits: int = 2, dash: str = "n/d") -> str:
    v = _float_or_none(value)
    return dash if v is None else f"{v:.{digits}f}"


def grading_table_header_lines() -> list[str]:
    header = "| " + " | ".join(label for _, label in _GRADING_COLS) + " |"
    sep = "| " + " | ".join("---" for _ in _GRADING_COLS) + " |"
    return [header, sep]


def _grading_status_cell(row: dict, trust: float = TRUST_CONFIDENCE) -> str:
    status, reasons = classify_row(row, trust=trust)
    return " · ".join([status, *reasons, *grading_row_notes(row)])


def render_grading_row_line(row: dict, rank: int, trust: float = TRUST_CONFIDENCE) -> str:
    """Uma linha da tabela do modo grading, a partir da linha plana (Deal.as_row() ou o
    mesmo dict relido do JSON). Valor ausente vira "n/d" — nunca zero inventado."""
    row = dict(row)
    row["rank"] = rank
    top, second = row.get("grading_top_label") or "nota máx", row.get("grading_second_label") or "2ª"
    row["grading_ev_roi"] = _fmt(row.get("grading_ev_roi_pct"), 1)
    row["grading_top"] = f"{_fmt(row.get('grading_top_price'))} ({top})"
    row["grading_second"] = (f"{_fmt(row.get('grading_second_price'))} ({second})"
                             if row.get("grading_second_price") is not None else f"n/d ({second})")
    row["grading_gem_rate"] = _fmt(row.get("grading_gem_rate_pct"), 1)
    row["grading_breakeven"] = _fmt(row.get("grading_breakeven_pct"), 1)
    pop_top, pop_total = row.get("grading_pop_top"), row.get("grading_pop_total")
    row["grading_pop"] = "n/d" if pop_top is None or pop_total is None else f"{pop_top}/{pop_total}"
    sales = _float_or_none(row.get("grading_sales_per_month"))
    row["grading_sales"] = "n/d" if sales is None else (
        f"≥{sales:g}" if row.get("grading_sales_source") == "amostra-180d" else f"{sales:g}")
    sub_type = str(row.get("sub_type") or "").strip()
    row["grading_type"] = " · ".join(p for p in (str(row.get("listing_type") or ""), sub_type) if p)
    row["acquisition_review"] = row.get("acquisition_review") or "fotos/condição, vendedor e custos pendentes"
    row["grading_ref"] = f"PC {row.get('grading_top_ref_label') or ''}".strip()
    row["status"] = _grading_status_cell(row, trust)
    if row["status"].startswith(STATUS_REVIEW):
        row.update(grading_score="—", grading_ev_roi="—", grading_breakeven="—")
    row["links"] = _links_cell(row)
    return "| " + " | ".join(_cell(k, row.get(k, "")) for k, _ in _GRADING_COLS) + " |"


def render_grading_table(rows: list[dict], trust: float = TRUST_CONFIDENCE) -> str:
    lines = grading_table_header_lines()
    lines.extend(render_grading_row_line(row, rank, trust) for rank, row in enumerate(rows, 1))
    return "\n".join(lines)


BELOW_RULE_TITLE = "Só abaixo da régua (carta e preços certos; fora do ranking e dos totais)"


def review_intro(rows: list[dict], trust: float = TRUST_CONFIDENCE,
                 extreme_pct: int = EXTREME_DISCOUNT_PERCENT) -> str:
    """Topo da lista "A conferir": quantas linhas por motivo. Com mais de um motivo, a linha conta só no primeiro."""
    first = Counter(classify_row(r, trust, extreme_pct)[1][0]
                    .split("(")[0] for r in rows)
    return ("> Sem margem nem ROI: confira a carta e o preço nos dois links. Motivo na coluna Status.\n"
            "> Por motivo (o primeiro de cada linha): " + " · ".join(f"{reason}: {n}" for reason, n in first.most_common()))


def render_markdown(deals: list[Deal], label: str, top_n: int,
                    trust: float = TRUST_CONFIDENCE,
                    extreme_pct: int = EXTREME_DISCOUNT_PERCENT) -> str:
    all_rows = [d.as_row() for d in deals]
    grading = bool(all_rows) and all(is_grading_row(r) for r in all_rows)

    def table(rows: list[dict]) -> str:
        return render_grading_table(rows, trust) if grading else render_rows_table(rows, trust, extreme_pct)

    by_status: dict[str, list[dict]] = {STATUS_OK: [], STATUS_BELOW_RULE: [], STATUS_REVIEW: []}
    for r in all_rows:
        by_status[classify_row(r, trust, extreme_pct)[0]].append(r)
    review = by_status[STATUS_REVIEW]
    rows = sort_rows(by_status[STATUS_OK])[:top_n or None]
    title = (f"### COMC grading — {label} — {len(rows)} candidatas (pontos → retorno esperado → spread da nota máxima)"
             if grading else f"### COMC deals — {label} — top {len(rows)} (ROI bruto → desconto → spread)")
    lines = [title, "", table(rows) if rows else "_(nenhum deal acima do limiar ainda)_"]
    if by_status[STATUS_BELOW_RULE]:
        lines += ["", f"### {BELOW_RULE_TITLE} — {len(by_status[STATUS_BELOW_RULE])}", "", table(by_status[STATUS_BELOW_RULE])]
    if review:
        lines += ["", f"### A conferir (fora do cálculo de arbitragem) — {len(review)}", "",
                  review_intro(review, trust, extreme_pct), "", table(review)]
    return "\n".join(lines)


class Reporter:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.unpriced: dict[str, dict] = {}
        self.coverage: dict[str, dict] = {}
        self.settings.results_dir.mkdir(parents=True, exist_ok=True)

    def add_unpriced(self, listing, reason: str) -> None:
        reason = reason.replace("no_reference", "sem vendas comparáveis suficientes").replace("pc_error", "fonte de vendas indisponível").replace("not_saved", "falta salvar a página do PriceCharting").replace("malformed", "nota não reconhecida")
        self.unpriced[listing.offer_id] = {
            "card_number": f"{listing.raw_name} {listing.number_hint or ''}".strip(),
            "set": listing.set_hint or "", "condition": listing.condition,
            "language": listing.language or "en",
            "listing_type": listing.grade or f"Raw {listing.condition}",
            "comc_price": listing.price, "tcg_reference": None,
            "margin_pct": None, "roi_pct": None, "spread_abs": None,
            "ref_source": "unavailable", "ref_url": "", "tcg_url": "",
            "confidence": None, "unpriced_reason": reason, "comc_url": listing.url,
            "seller": listing.seller, "image_url": listing.image_url,
            "acquisition_review": "fotos/condição, vendedor e custos pendentes" + ("; população não verificada" if listing.graded else ""),
        }

    @staticmethod
    def _write_csv(rows: list[dict], path: Path) -> None:
        if not rows:
            path.write_text("", encoding="utf-8")
            return
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            for row in rows:   # apelido que começa como fórmula ganha apóstrofo: o Excel o lê como texto
                seller = str(row.get("seller") or "")
                writer.writerow({**row, "seller": "'" + seller} if seller.startswith(("=", "+", "-", "@", "\t", "\r")) else row)

    @staticmethod
    def _write_json(payload: dict, path: Path) -> None:
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def flush(self, deals: list[Deal], label: str, low_confidence: list[Deal] | None = None,
              stats: dict | None = None) -> str:
        """Write latest + timestamped CSV/JSON and print the markdown table."""
        # Duas leituras da mesma oferta: a que ficou em dúvida vence a limpa, e a oferta aparece uma vez só.
        deals = [d for d in deals if d.status == STATUS_REVIEW or d.listing.offer_id not in self.unpriced]
        priced = {d.listing.offer_id for d in [*deals, *(low_confidence or [])]}
        rows = sort_rows([d.as_row() for d in deals if d.status == STATUS_OK])[: self.settings.top_n or None]
        rows = [{"rank": i, **r} for i, r in enumerate(rows, 1)]
        # Fora do Top N, na ordem da coleta: só abaixo da régua (com a conta) e a conferir (sem a conta).
        below, review = ([{"rank": None, **d.as_row()} for d in deals if d.status == s] for s in (STATUS_BELOW_RULE, STATUS_REVIEW))
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        rdir = self.settings.results_dir

        self._write_csv(rows + below + review, rdir / f"comc_deals_{label}_latest.csv")
        self._write_csv(rows + below + review, rdir / f"comc_deals_{label}_{stamp}.csv")
        payload = {
            "scope": label,
            "generated_utc": stamp,
            "min_discount_percent": self.settings.min_discount_percent,
            "min_comc_price": self.settings.min_comc_price,
            "graded_allow": sorted(self.settings.graded_allow),
            "languages": sorted(self.settings.languages),
            "raw_conditions": sorted(self.settings.raw_conditions),
            "iconic_only": self.settings.iconic_only,
            "trust_confidence": self.settings.trust_confidence,
            "extreme_discount_percent": self.settings.extreme_discount_percent,
            "raw_plausibility": self.settings.raw_plausibility,
            "mode": "grading" if self.settings.grading_mode else "arbitrage",
            "grading_grader": self.settings.grading_grader if self.settings.grading_mode else None,
            "grading_cost_usd": self.settings.grading_cost_usd if self.settings.grading_mode else None,
            "max_comc_price": self.settings.max_comc_price,
            "top_n": self.settings.top_n,
            "count": len(rows),
            "funnel": dict(stats or {}),
            "deals": rows,
            "below_rule": below,
            "review": review,
            "unpriced_review": [r for url, r in self.unpriced.items() if url not in priced],
            "coverage": self.coverage,
            "scan_raw": self.settings.scan_raw, "scan_slabs": self.settings.scan_slabs,
            "low_confidence": [d.as_row() for d in (low_confidence or [])],
        }
        self._write_json(payload, rdir / f"comc_deals_{label}_latest.json")
        self._write_json(payload, rdir / f"comc_deals_{label}_{stamp}.json")

        table = render_markdown(deals, label, self.settings.top_n,
                                trust=self.settings.trust_confidence,
                                extreme_pct=self.settings.extreme_discount_percent)
        print("\n" + table + "\n")
        if stats:
            print("Funil: " + " · ".join(funnel_lines(stats)) + "\n")
        return table
