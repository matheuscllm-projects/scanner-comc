"""Data models shared across the scanner."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote

from .ranking import UNRANKED, compute_metrics

STATUS_OK = "OK"
STATUS_REVIEW = "MATCH_REVIEW"
STATUS_BELOW_RULE = "ABAIXO_DA_REGUA"   # sem dúvida nenhuma, só não alcança o corte: margem à vista, fora do ranking e dos totais
# "Na dúvida, excluir a oferta do cálculo de arbitragem" (Matheus, 24/12/2026): a linha em revisão sai sem estes campos.
CALC_FIELDS = frozenset({
    "margin_pct", "roi_pct", "spread_abs", "profit_abs", "grading_breakeven_pct", "grading_spread_top",
    "grading_spread_second", "grading_ev", "grading_ev_roi_pct", "grading_pts_pokemon", "grading_pts_scarcity",
    "grading_pts_demand", "grading_pts_economy", "grading_score"})


def without_calc(row: dict) -> dict:
    return {k: None if k in CALC_FIELDS else v for k, v in row.items()}


OLD_ROW = "gravada antes da regra: refazer o scan"


def stored_review(row: dict) -> list[str]:
    """Motivos já gravados na linha em revisão. Sem a margem, recalcular perderia o "desconto-extremo" e a daria por OK.
    Linha de arquivo anterior a 24/12/2026 não traz `version_doubts`: ninguém conferiu a versão, então não vale como limpa."""
    if row.get("status") == STATUS_REVIEW:
        return str(row.get("review_reasons") or "motivo não gravado").split(" · ")
    return [] if "version_doubts" in row or row.get("unpriced_reason") else [OLD_ROW]


def card_doubts(row: dict) -> list[str]:
    """Dúvida de carta, versão ou acabamento: a mesma para carta solta, LP, slab e graduação."""
    named = [f"versão-especial({row['card_variation']})"] if row.get("card_variation") else []
    return named + [d for d in str(row.get("version_doubts") or "").split(" · ") if d]


# Chave da nota (como gravada em ComcListing.grade) → rótulo de entrega.
_GRADE_QUALIFIER_LABELS = (
    ("BGS 10 BLACK", "BGS 10 Black Label"),
    ("CGC 10 PRISTINE", "CGC 10 Pristine"),
    ("CGC 10 GEM", "CGC 10 Gem Mint"),
)


def grade_label(grade_key: str) -> str:
    """Rótulo legível da chave da nota: "BGS 10 BLACK" → "BGS 10 Black Label",
    "CGC 10 PRISTINE" → "CGC 10 Pristine", "CGC 10 GEM" → "CGC 10 Gem Mint";
    demais chaves ("PSA 10", "TAG 9.5", "BGS 10") ficam como estão."""
    key = (grade_key or "").strip()
    for raw, label in _GRADE_QUALIFIER_LABELS:
        if key.upper() == raw:
            return label
    return key


@dataclass(slots=True)
class TcgProduct:
    product_id: int
    group_id: int
    set_name: str
    name: str
    clean_name: str
    number: str | None = None
    rarity: str | None = None
    card_type: str | None = None
    url: str = ""
    image_url: str = ""


@dataclass(slots=True)
class TcgPrice:
    product_id: int
    sub_type: str
    low: float | None = None
    mid: float | None = None
    high: float | None = None
    market: float | None = None
    direct_low: float | None = None


@dataclass(slots=True)
class TcgCard:
    """A product joined with its per-subtype prices."""
    product: TcgProduct
    subtypes: dict[str, TcgPrice] = field(default_factory=dict)


@dataclass(slots=True)
class ComcListing:
    raw_name: str
    price: float
    url: str
    set_hint: str | None = None
    number_hint: str | None = None
    condition: str = ""
    graded: bool = False
    grader: str | None = None      # PSA / CGC / BGS / TAG ... (slab)
    grade: str | None = None       # chave da nota, ex. "PSA 10", "CGC 10 PRISTINE" (slab)
    grade_label: str = ""          # texto do título da COMC, ex. "PSA 10 GEM MT"
    quantity: int = 1
    seller: str | None = None
    image_url: str | None = None
    item_id: str | None = None
    description: str = ""  # full COMC description line (set + printing/edition signal)
    variation: str = ""    # versão especial da MESMA carta: "Pokemon League", "#49.2" (vazio = comum)
    language: str = ""     # en/ja/ko/zh/...; inferred when absent in source markup

    @property
    def offer_id(self) -> str:
        """Identidade da OFERTA: o endereço, numa grafia só (relativo ou completo, %C3%A9 ou %c3%a9, maiúscula, barra final).
        O ``item_id`` é da CARTA: a solta, a PSA 10 e a PSA 9 têm o mesmo. Parâmetro ("?…") nunca apareceu e fica como está."""
        path = re.sub(r"^https?://(?:www\.)?comc\.com(?=/)", "", unquote(self.url or "").casefold()).rstrip("/")
        return f"https://www.comc.com{path}" if path.startswith("/") else path or self.item_id or ""


@dataclass(slots=True)
class Deal:
    listing: ComcListing
    product: TcgProduct
    price: TcgPrice
    tcg_reference: float          # preço de referência usado (raw NM: TCGplayer; slab/LP: mediana PC)
    price_field_used: str         # raw NM: market/mid/low; slab/LP: label da SalesRef ("vendas PSA 9 (n=5, …)")
    sub_type_used: str
    margin: float                 # desconto como fração: (ref − comc)/ref
    match_confidence: float
    match_reason: str
    era: str = ""
    pokemon: str = ""             # Pokémon icônico casado (lista do operador)
    pokemon_rank: int = UNRANKED
    # "tcgplayer" (raw NM) | "pricecharting-sales" (slab: mediana de vendas da
    # mesma certificadora+nota+variante) | "pricecharting-sales-lp" (raw LP: mediana de
    # vendas LP). Valores antigos ("pricecharting" = coluna, "pricecharting-proxy") só
    # aparecem em JSON gravado antes da PR A — a entrega os lê e marca como antigos.
    ref_source: str = "tcgplayer"
    ref_url: str = ""             # página onde conferir o preço de referência
    ref_sales_median: float | None = None  # mediana das vendas comparáveis (= ref, slabs/LP)
    ref_n_sales: int = 0          # nº de vendas comparáveis na janela usada
    ref_liquidity: str = ""       # "ok" (≥3 em 180d) | "low" (≥3 só em 365d) | "thin" (1–2)
    ref_window_days: int = 0      # janela da referência: 180 | 365 (0 = não se aplica)
    ref_column_price: float | None = None  # coluna exata do PC (só informativa/sanidade)
    # Plausibilidade da referência raw NM (2026-09-06): mediana de vendas de carta solta
    # no PriceCharting — SÓ sinal (divergência > RAW_SALES_DEVIATION_MAX → MATCH_REVIEW);
    # nunca substitui o TCGplayer market. None = sem amostra/desligado.
    raw_sales_median: float | None = None
    raw_sales_n: int = 0
    raw_sales_label: str = ""
    # A checagem acima rodou? "ok" | "missing" (sem ≥3 vendas/sem página) | "error" (fonte
    # fora) | "" (não se aplica/desligada). Sem ela a linha sai anotada, nunca calada.
    raw_check: str = ""
    # Impressão da oferta ≠ da referência raw usada (1st/reverse/jumbo…) → MATCH_REVIEW.
    ref_variant_issue: str = ""
    # Versão especial da oferta que a referência (raw OU slab) não nomeia → MATCH_REVIEW.
    card_variation: str = ""
    # Mirror, promo, acabamento sem preço próprio ou mais de um possível, versão mais cara → MATCH_REVIEW em qualquer fonte.
    version_doubts: tuple[str, ...] = ()
    finishes: tuple[str, ...] = ()   # acabamentos que o catálogo lista para a carta, com ou sem preço no dia
    below_cut: bool = False       # não passou no corte de preço: só serve para a dúvida vencer outra leitura da mesma oferta
    status: str = STATUS_OK       # OK | MATCH_REVIEW (match/preço não confiável o bastante)
    review_reasons: tuple[str, ...] = ()
    # Modo grading (2026-11-16): a conta de graduar esta listagem
    # (``grading_mode.GradingCase``). None = scan de arbitragem normal.
    grading: object | None = None

    @property
    def listing_type(self) -> str:
        """'Raw NM' / 'Raw EX-NM' / 'Raw LP' ou o rótulo da nota do slab
        ('PSA 10', 'CGC 10 Pristine', 'CGC 10 Gem Mint', 'BGS 10 Black Label')."""
        if self.listing.graded and self.listing.grade:
            return grade_label(self.listing.grade)
        return f"Raw {self.listing.condition or ''}".strip()

    def as_row(self) -> dict[str, object]:
        """Flat dict for CSV/JSON/markdown output."""
        m = compute_metrics(self.tcg_reference, self.listing.price)
        row = {
            "margin_pct": m.discount_pct,
            "roi_pct": m.roi_pct,
            "comc_price": round(self.listing.price, 2),
            "tcg_reference": round(self.tcg_reference, 2),
            "spread_abs": m.spread_abs,
            "pokemon": self.pokemon,
            "pokemon_rank": self.pokemon_rank,
            "card": self.product.name,
            "number": self.product.number or "",
            # Pokémon name followed by its collector number, e.g. "Pikachu 173/165".
            # Some TCGCSV product names already embed the number — avoid doubling it.
            "card_number": (
                self.product.name if (self.product.number or "") in self.product.name
                else f"{self.product.name} {self.product.number or ''}".strip()
            ),
            "set": self.product.set_name,
            "rarity": self.product.rarity or "",
            "listing_type": self.listing_type,
            "condition": self.listing.condition,
            "language": self.listing.language or "en",
            "sub_type": self.sub_type_used,
            "price_field": self.price_field_used,
            "ref_source": self.ref_source,
            "ref_sales_median": self.ref_sales_median,
            "ref_n_sales": self.ref_n_sales,
            "ref_liquidity": self.ref_liquidity,
            "ref_window_days": self.ref_window_days,
            "ref_column_price": self.ref_column_price,
            "raw_sales_median": self.raw_sales_median,
            "raw_sales_n": self.raw_sales_n,
            "raw_sales_label": self.raw_sales_label,
            "raw_check": self.raw_check,
            # Menor anúncio (qualquer condição) e preço médio do TCGplayer, do MESMO subtipo da
            # referência: só sinal de referência duvidosa, nunca viram preço.
            "tcg_low": self.price.low if self.ref_source == "tcgplayer" else None,
            "tcg_mid": self.price.mid if self.ref_source == "tcgplayer" else None,
            "ref_variant_issue": self.ref_variant_issue,
            "card_variation": self.card_variation,
            "version_doubts": " · ".join(self.version_doubts),
            "era": self.era,
            "confidence": round(self.match_confidence, 2),
            "match_reason": self.match_reason,
            "status": self.status,
            "review_reasons": " · ".join(self.review_reasons),
            "quantity": self.listing.quantity,
            "seller": self.listing.seller,
            "image_url": self.listing.image_url,
            "acquisition_review": "fotos/condição, vendedor e custos pendentes" + ("; população não verificada" if self.listing.graded else ""),
            "comc_url": self.listing.url,
            "tcg_url": self.product.url,
            "ref_url": self.ref_url or self.product.url,
        }
        if self.grading is not None:
            row.update(self.grading.as_row())
        return without_calc(row) if self.status == STATUS_REVIEW else row
