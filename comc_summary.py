#!/usr/bin/env python
"""comc_summary.py — ferramenta de ENTREGA canônica do scanner COMC.

Espelho do ``myp_summary.py`` do MYP scanner: lê o JSON gravado pelo Reporter
(``results/comc_deals_<escopo>_latest.json``) e gera o markdown de entrega que o
agente cola VERBATIM no chat — nunca montar tabela à mão.

Uso:
    python comc_summary.py results/comc_deals_grupo1_latest.json \
        -o results/comc-grupo1-2026-09-02.md [--group 1] [--sensitivity 10,15,20]

O formato da tabela tem UMA fonte de verdade: ``comc_scanner/reporter.py``
(``render_rows_table``/``render_row_line``). Este script só divide as linhas em
baldes — 🟢 OK, na ordem do ranking (ROI bruto → desconto → spread → popularidade do
Pokémon), e ⚠️ A conferir (MATCH_REVIEW), fora do cálculo: sem margem, ROI, spread,
ranking, Top N nem contagem por limiar —, e escreve o cabeçalho com o funil do scan. Todas as linhas aparecem; links vêm das colunas
``comc_url``/``ref_url`` do JSON. Sem recomendação de compra.

``--sensitivity 10,15,20`` (modo diagnóstico): o MAIOR limiar é o operacional
(faixa ≥20% = candidato comercial OK); as faixas abaixo (15–19,99%, 10–14,99%)
são só diagnóstico — NÃO são oportunidade —, mais uma tabela de contagens por
limiar. Só linhas OK; as "a conferir" saem na lista delas. Faixa = coluna Margem venda % (``margin_pct``).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from comc_scanner import groups
from comc_scanner.models import STATUS_BELOW_RULE, STATUS_OK, STATUS_REVIEW, without_calc
from comc_scanner.ranking import sort_rows
from comc_scanner.grading_mode import classify_grading_row, plan_for
from comc_scanner.reporter import (BELOW_RULE_TITLE, EXTREME_DISCOUNT_PERCENT, TRUST_CONFIDENCE, classify_row,
                                   funnel_lines, render_grading_table, render_rows_table, review_intro)

CLEAN_TITLE = "## 🟢 Oportunidades OK (match confiável + preço de referência real)"
REVIEW_TITLE = "## ⚠️ A conferir (fora do cálculo de arbitragem)"
EMPTY_BUCKET = "_(nenhuma linha neste balde)_"


def _trust(payload: dict) -> float:
    """Limiar de confiança DO RUN (gravado no JSON pelo Reporter). A entrega usa o
    mesmo limiar que o scan usou — nunca o default do módulo — para um deal
    classificado MATCH_REVIEW no scan jamais virar OK na tabela."""
    try:
        return float(payload.get("trust_confidence") or TRUST_CONFIDENCE)
    except (TypeError, ValueError):
        return TRUST_CONFIDENCE


def _extreme(payload: dict) -> int:
    """Teto de desconto "bom demais" DO RUN (gravado no JSON); JSON antigo → default."""
    try:
        return int(payload.get("extreme_discount_percent", EXTREME_DISCOUNT_PERCENT))
    except (TypeError, ValueError):
        return EXTREME_DISCOUNT_PERCENT


def _split(payload: dict, classify) -> tuple[list[dict], list[dict], list[dict], int]:
    """(ok em ranking, só abaixo da régua, a conferir sem a conta, n_low_confidence)."""
    low_conf = list(payload.get("low_confidence") or [])
    ok: list[dict] = []
    below: list[dict] = []
    review: list[dict] = []
    for row in [*(payload.get("deals") or []), *(payload.get("below_rule") or []), *(payload.get("review") or []), *low_conf]:
        status, reasons = classify(row)
        if status != STATUS_REVIEW and not any(row is r for r in low_conf):
            (ok if status == STATUS_OK else below).append(row)
        else:   # JSON antigo ainda traz a margem: sai aqui, com o motivo gravado
            review.append({**without_calc(row), "status": STATUS_REVIEW, "review_reasons": " · ".join(reasons or ["confiança baixa"])})
    return sort_rows(ok), below, review, len(low_conf)


def split_buckets(payload: dict) -> tuple[list[dict], list[dict], list[dict], int]:
    """(ok, só abaixo da régua, a conferir, n_low_confidence): OK = status OK pela mesma regra do reporter (com o
    `trust_confidence` do run), na ordem do ranking; todo o resto (MATCH_REVIEW + balde low_confidence)
    vai para "A conferir", sem margem e na ordem do arquivo — nunca é dropado."""
    trust, extreme = _trust(payload), _extreme(payload)
    return _split(payload, lambda row: classify_row(row, trust=trust, extreme_pct=extreme))


def _section(title: str, rows: list[dict], trust: float,
             extreme: int = EXTREME_DISCOUNT_PERCENT) -> list[str]:
    lines = [title, ""]
    if title == REVIEW_TITLE and rows:
        lines += [review_intro(rows, trust, extreme), ""]
    lines.append(render_rows_table(rows, trust, extreme) if rows else EMPTY_BUCKET)
    lines.append("")
    return lines


def _unpriced_section(payload: dict, trust: float, extreme: int = EXTREME_DISCOUNT_PERCENT) -> list[str]:
    """Ofertas em "conferir": sem preço de referência, com o motivo."""
    rows = payload.get("unpriced_review") or []
    return _section("## 🔎 Revisão sem referência — não são oportunidades aprovadas",
                    rows, trust, extreme) if rows else []


def _missing_pages_warning(payload: dict) -> str | None:
    """Modo ``--paginas-salvas``: carta sem página salva não foi avaliada, e isso não é "sem oferta"."""
    funnel = payload.get("funnel") or {}
    missing = sum(int(funnel.get(k) or 0) for k in
                  ("slab_page_not_saved", "lp_page_not_saved", "grading_page_not_saved"))
    if not missing:
        return None
    return (f"- ⚠️ FALTARAM PREÇOS: {missing} oferta(s) SEM AVALIAÇÃO porque a página da carta no "
            "PriceCharting ainda não foi salva (lista em abrir.html). Ausência aqui não é ausência de oferta.")


def _top_n_warning(payload: dict) -> str | None:
    top_n = payload.get("top_n")
    count = payload.get("count")
    if isinstance(top_n, int) and isinstance(count, int) and 0 < top_n <= count:
        return (f"- ⚠️ Lista cheia no teto top_n={top_n} — pode haver mais deals acima "
                "do threshold que foram cortados; re-rode o scan com --top-n maior.")
    return None


# ── modo diagnóstico --sensitivity ──────────────────────────────────────────────

def parse_sensitivity(text: str) -> list[int]:
    """"10,15,20" → [10, 15, 20]: inteiros positivos, estritamente crescentes (o maior é
    o limiar operacional). Qualquer outra coisa é erro de argumento."""
    try:
        vals = [int(p.strip()) for p in str(text).split(",") if p.strip()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"--sensitivity espera inteiros separados por vírgula, ex. 10,15,20 (recebi {text!r})"
        ) from exc
    if not vals or any(v <= 0 for v in vals) or any(b <= a for a, b in zip(vals, vals[1:])):
        raise argparse.ArgumentTypeError(
            f"--sensitivity espera inteiros positivos em ordem crescente, ex. 10,15,20 "
            f"(recebi {text!r})")
    return vals


def _discount(row: dict) -> float:
    try:
        return float(row.get("margin_pct") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _pct_br(value: float) -> str:
    """19.99 → "19,99"; 20 → "20" (vírgula decimal, sem zeros à toa)."""
    txt = f"{value:.2f}".rstrip("0").rstrip(".")
    return txt.replace(".", ",")


def sensitivity_bands(thresholds: list[int]) -> list[tuple[int, int | None]]:
    """[10, 15, 20] → [(20, None), (15, 20), (10, 15)]: faixas [lo, hi) da maior para a
    menor; a primeira (hi=None) é a operacional."""
    asc = sorted(thresholds)
    bands: list[tuple[int, int | None]] = [(asc[-1], None)]
    for lo, hi in zip(reversed(asc[:-1]), reversed(asc[1:])):
        bands.append((lo, hi))
    return bands


def _in_band(row: dict, lo: int, hi: int | None) -> bool:
    d = _discount(row)
    return d >= lo and (hi is None or d < hi)


def sensitivity_counts(ok: list[dict], thresholds: list[int]) -> list[str]:
    """Tabela `| Limiar | OK |` acumulada (≥20, ≥15, ≥10)."""
    lines = ["| Limiar | OK |", "| --- | --- |"]
    lines += [f"| ≥{t}% | {sum(1 for r in ok if _discount(r) >= t)} |" for t in sorted(thresholds, reverse=True)]
    return lines


def sensitivity_sections(ok: list[dict], thresholds: list[int], trust: float,
                         extreme: int = EXTREME_DISCOUNT_PERCENT) -> list[str]:
    """Seções do modo diagnóstico, só com linhas OK, sempre via `render_rows_table` — nunca tabela à mão."""
    lines: list[str] = []
    for lo, hi in sensitivity_bands(thresholds):
        if hi is None:
            lines += _section(f"## 🟢 ≥{lo}% — candidato comercial (sujeito às demais validações)",
                              [r for r in ok if _in_band(r, lo, hi)], trust, extreme)
        else:
            rows = [r for r in ok if _in_band(r, lo, hi)]
            lines += _section(f"## 🔬 Diagnóstico {lo}–{_pct_br(hi - 0.01)}% — NÃO é oportunidade",
                              rows, trust, extreme)
    return lines


# ── modo grading (2026-11-16) ──────────────────────────────────────────────────

GRADING_OK_TITLE = ("## 🟢 Candidatas OK (carta identificada, nota máxima com ≥3 vendas, "
                    "censo utilizável, valor esperado ≥ 0)")


def is_grading_payload(payload: dict) -> bool:
    return str(payload.get("mode") or "") == "grading"


def split_grading_buckets(payload: dict) -> tuple[list[dict], list[dict], list[dict], int]:
    """(ok, só abaixo da régua, a conferir, n_low_confidence) do modo grading, pela mesma regra do scan
    (`classify_grading_row` com o `trust_confidence` do run). Nada é dropado."""
    trust = _trust(payload)
    return _split(payload, lambda row: classify_grading_row(row, trust=trust))


def _grading_section(title: str, rows: list[dict], trust: float) -> list[str]:
    intro = [review_intro(rows, trust), ""] if title == REVIEW_TITLE and rows else []
    return [title, "", *intro, render_grading_table(rows, trust) if rows else EMPTY_BUCKET, ""]


def build_grading_markdown(payload: dict, group: int | None = None) -> str:
    """Entrega do modo grading: cabeçalho (rota, custo, teto, funil), três listas
    (só o OK em ranking) e o rodapé com as hipóteses da conta. Sem recomendação de compra."""
    ok, below, review, n_low = split_grading_buckets(payload)
    trust = _trust(payload)
    scope = payload.get("scope") or "?"
    grupo = f"grupo {group}" if group else f"escopo {scope}"
    grader = str(payload.get("grading_grader") or "PSA")
    plan = plan_for(grader)
    cost = payload.get("grading_cost_usd")
    cap = payload.get("max_comc_price")
    floor = payload.get("min_comc_price")
    header = [
        "# COMC → graduar: cartas soltas NM candidatas a grading — entrega do scan",
        "",
        f"- Snapshot: {payload.get('generated_utc', '?')} (UTC) · {grupo}",
        f"- OK: {len(ok)} · Só abaixo da régua: {len(below)} · A conferir, fora do cálculo: {len(review)} "
        f"(sendo {n_low} do balde low-confidence)",
        f"- Rota: {plan.top.label} (2ª nota: {plan.second.label}) · custo de graduar: "
        f"US${cost} por carta · teto COMC: US${cap if cap else 'sem teto'} · piso: "
        f"US${floor if floor else 'sem piso'} · condição: NM · idiomas: "
        f"{', '.join(payload.get('languages') or ['en'])} · Pokémon: "
        f"{'lista icônica' if payload.get('iconic_only') else 'todos'}",
    ]
    funnel = payload.get("funnel") or {}
    if funnel:
        header.append("- Funil: " + " · ".join(funnel_lines(funnel)))
    header.extend(w for w in (_missing_pages_warning(payload), _top_n_warning(payload)) if w)
    header.append("")
    body = (_grading_section(GRADING_OK_TITLE, ok, trust)
            + (_grading_section(f"## 🟡 {BELOW_RULE_TITLE}", below, trust) if below else [])
            + _grading_section(REVIEW_TITLE, review, trust)
            + _unpriced_section(payload, trust))
    coverage = payload.get("coverage") or {}
    for cov_scope, info in coverage.items():
        missing = info.get("without_validated_path") or []
        if missing:
            body.extend([f"Cobertura {cov_scope}: {len(missing)} sets sem caminho COMC validado: "
                         + ", ".join(missing), ""])
    footer = [
        "_Como ler: **Custo$** = preço COMC + custo de graduar. **Nota máx$** e **2ª nota$** = "
        "mediana de vendas concluídas da mesma carta, variante, certificadora e nota "
        "(PriceCharting; `Ref` mostra quantas vendas e de quando). **Crua$** = referência da "
        "carta solta NM (TCGplayer market). **Taxa nota máx%** = notas máximas ÷ total "
        "graduado da carta no censo. **Empate%** = chance mínima de nota máxima para a conta "
        "fechar. **Retorno esperado%** = valor esperado ÷ custo, onde valor esperado = taxa da "
        "nota máxima × Nota máx$ + taxa da 2ª nota × 2ª nota$ + resto × Crua$ − Custo$. "
        "**Pontos** (0–100) = Pokémon 25 + escassez 25 + procura 25 + economia 25; ordena a "
        "tabela (pontos → retorno esperado → spread da nota máxima)._",
        "",
        "_Limites: a taxa do censo é HISTÓRICA — quem gradua escolhe as melhores cópias, então "
        "ela não é a chance desta cópia; confira frente e verso no link da oferta. O censo vem "
        "do PriceCharting, é mensal e pode atrasar em set recente. No valor esperado, nota "
        "abaixo da 2ª vale o valor cru, e 2ª nota sem ≥3 vendas também (`2ª-nota-sem-ref`). "
        "`Vendas/mês` com `≥` é piso (amostra de 180 dias; a página lista só ~30 vendas por "
        "nota). Valores brutos: sem taxa de venda, frete ou imposto além do custo de graduar. "
        "A pontuação é régua de ordenação, não previsão. `retorno-extremo` = retorno esperado "
        "bom demais (≥300%): conferir as vendas da nota máxima antes de confiar. "
        "`cru:market÷médio` = o valor cru está muito acima (1,4×) do preço médio dos anúncios do "
        "TCGplayer. `baixa-liquidez(365d)` é nota, não muda o status. O scanner reporta dados; não é "
        "recomendação de compra._",
        "",
    ]
    return "\n".join(header + body + footer)


def build_markdown(payload: dict, group: int | None = None,
                   sensitivity: list[int] | None = None) -> str:
    if is_grading_payload(payload):
        return build_grading_markdown(payload, group=group)
    ok, below, review, n_low = split_buckets(payload)
    scope = payload.get("scope") or payload.get("era", "?")
    grupo = f"grupo {group}" if group else f"escopo {scope}"
    graded = payload.get("graded_allow") or []
    languages = payload.get("languages") or ["en"]
    conditions = payload.get("raw_conditions") or ["nm", "lp", "ex-nm"]
    conditions = [c for c in ("nm", "lp", "ex-nm") if c in conditions]
    min_discount = payload.get("min_discount_percent", "?")
    header = [
        "# COMC → referência (TCGplayer raw · PriceCharting slabs/LP) — entrega do scan",
        "",
        f"- Snapshot: {payload.get('generated_utc', '?')} (UTC) · {grupo}",
        f"- OK: {len(ok)} · Só abaixo da régua: {len(below)} · A conferir, fora do cálculo: {len(review)} (sendo {n_low} do balde low-confidence)"
        + (" — todas as faixas; contagem por limiar abaixo, só das OK" if sensitivity else ""),
        f"- Desconto mínimo: {min_discount}% · piso US$"
        f"{payload.get('min_comc_price', '?')} · condições: {', '.join(c.upper() for c in conditions)}; "
        f"EX-NM sem preço presumido; LP só com referência LP · idiomas: {', '.join(languages)} · "
        f"Pokémon: {'lista icônica' if payload.get('iconic_only', True) else 'todos'}",
        f"- Slabs aceitos: {', '.join(graded) if graded else '—'}",
    ]
    funnel = payload.get("funnel") or {}
    if funnel:
        header.append("- Funil: " + " · ".join(funnel_lines(funnel)))
    header.extend(w for w in (_missing_pages_warning(payload), _top_n_warning(payload)) if w)
    checked = [row for row in ok + below + review if row.get("raw_check")]
    unchecked = sum(row["raw_check"] != "ok" for row in checked)
    if unchecked:
        header.append(f"- ⚠️ Comparação com vendas reais (PriceCharting) não rodou em {unchecked} "
                      f"de {len(checked)} cartas soltas NM: nelas o preço de referência é só o do TCGplayer")
    trust, extreme = _trust(payload), _extreme(payload)
    if sensitivity:
        operational = max(sensitivity)
        header.append(f"- Modo diagnóstico: scan com desconto mínimo {min_discount}% · "
                      f"limiar operacional {operational}%")
        try:
            scan_min = float(min_discount)
        except (TypeError, ValueError):
            scan_min = None
        if scan_min is not None and scan_min > min(sensitivity):
            header.append(f"- ⚠️ O scan rodou com desconto mínimo {_pct_br(scan_min)}% > menor "
                          f"limiar {min(sensitivity)}%: faixas abaixo de {_pct_br(scan_min)}% "
                          "ficam vazias por construção (re-rode o scan com --min-discount "
                          f"{min(sensitivity)} para enxergá-las).")
        header.append("")
        header.extend(sensitivity_counts(ok, sensitivity))
        header.append("")
        body = sensitivity_sections(ok, sensitivity, trust, extreme)
    else:
        header.append("")
        body = _section(CLEAN_TITLE, ok, trust, extreme)
    if below:
        body += _section(f"## 🟡 {BELOW_RULE_TITLE}", below, trust, extreme)
    body += _section(REVIEW_TITLE, review, trust, extreme)
    body += _unpriced_section(payload, trust, extreme)
    coverage = payload.get("coverage") or {}
    for scope, info in coverage.items():
        missing = info.get("without_validated_path") or []
        if missing:
            body.extend([f"Cobertura {scope}: {len(missing)} sets sem caminho COMC validado: " + ", ".join(missing), ""])
    footer = [
        "_OK valida a correspondência e a referência de preço; aquisição continua pendente de fotos, condição física, vendedor e custos. População não é verificada automaticamente. Valores são brutos._",
        "",
        f"_MATCH_REVIEW (a conferir, fora do cálculo) = confiança de match < {trust:.2f}, preço de referência "
        "mid/low (fallback do TCGplayer, não é venda real), `vendas<3` (mediana com só "
        "1–2 vendas comparáveis) ou `coluna÷vendas` (coluna informativa do PriceCharting "
        ">30% longe da mediana de vendas), `TCG÷vendas-raw` (raw NM: TCGplayer market >40% "
        "longe da mediana de vendas de carta solta no PriceCharting — só plausibilidade, o "
        "preço não muda) ou `desconto-extremo` (desconto ≥ teto do run: bom demais, "
        "revisar) — conferir manualmente antes de qualquer "
        "decisão. `market÷médio` e `market÷menor-anúncio` = o preço de mercado do TCGplayer está "
        "muito acima do preço médio (1,4×) ou do menor anúncio (2×) de lá: referência duvidosa; em set "
        "antigo (até 2019) `market÷menor-anúncio` é só aviso, porque a cópia mais barata costuma "
        "ser estragada. "
        "`liquidez-não-verificada` (`sem-checagem-de-vendas`) = não deu para comparar com pelo menos 3 vendas reais: "
        "a margem fica à vista, fora do ranking e dos totais. "
        "`TCGplayer-a-partir-de` (nota) = lá já há cópia, de qualquer condição, por esse preço. "
        "`baixa-liquidez(365d)` é nota, não muda o status: ≥3 vendas só em 365 "
        "dias (não em 180). "
        "`PC vendas <nota|LP> (n=…, mês..mês)` = mediana de ≥3 vendas concluídas da mesma "
        "carta, variante, certificadora e nota (ou LP explícito, para raw LP). "
        "Link [referência] = página da carta no PriceCharting (vendas eBay, gráfico, PSA 10/9) também para cartas soltas; o preço raw continua o TCGplayer market (TCG market|mid|low). "
        "Margem venda % = (ref − COMC)/ref; Spread$ = ref − COMC (bruto, sem taxas); "
        "ROI aquisição % = spread/COMC. "
        "Ranking: ROI bruto → desconto % → spread US$ → popularidade do Pokémon. "
        "O scanner reporta dados; não é recomendação de compra._",
        "",
    ]
    return "\n".join(header + body + footer)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("json_path", help="JSON do Reporter (results/comc_deals_<escopo>_latest.json)")
    ap.add_argument("-o", "--output", required=True,
                    help="arquivo .md de saída (obrigatório), ex.: results/comc-grupo1-<data>.md")
    ap.add_argument("--group", type=int, choices=tuple(groups.VALID_GROUP_NUMBERS),
                    help="número do grupo escaneado (só rótulo do cabeçalho)")
    ap.add_argument("--sensitivity", type=parse_sensitivity, default=None, metavar="10,15,20",
                    help="modo diagnóstico: limiares de desconto crescentes; o maior é o "
                         "operacional, os demais viram faixas 'NÃO é oportunidade'")
    args = ap.parse_args(argv)

    payload = json.loads(Path(args.json_path).read_text(encoding="utf-8-sig"))
    md = build_markdown(payload, group=args.group, sensitivity=args.sensitivity)

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")

    if hasattr(sys.stdout, "reconfigure"):  # Windows console: emoji precisam de UTF-8
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass
    print(md)
    print(f"[comc_summary] markdown gravado em {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
