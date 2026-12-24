"""Match a COMC listing to a TCGCSV product with an explicit confidence tier.

Tiers (confidence):
  T1 0.95  set + collector number exact (unique; 0.85 = nome só parecido, MATCH_REVIEW)
  T1'0.90  set + number, multiple variants -> disambiguated by name/qualifier
           (0.85 = variante indecidível -> referência mais barata, MATCH_REVIEW)
  T2 0.85  set known, number present but no exact hit, name fuzzy >= 90 and clearly ahead of runner-up
  T3 0.70  set known, no number, name fuzzy >= 92 and clearly ahead of runner-up
  reject   set unknown / no confident name / no usable price
"""
from __future__ import annotations

import re
from urllib.parse import unquote

from .config import Settings
from .margin import gross_margin
from .models import ComcListing, Deal, TcgCard, TcgPrice, TcgProduct
from .normalize import (
    NON_HOLO_RE, fuzzy_ratio, is_non_holo, normalize_name, parse_number, parse_set_total, subtype_hint,
)
from .pricecharting_client import (
    clean_card_name, other_card_ball, pattern_tokens, strip_known_variants, variant_tokens,
)
from .tcg_index import TcgIndex

# Variantes que a referência do TCGplayer só cobre quando o PRODUTO as nomeia. "promo" e
# "classic" ficam fora (são nome de set); 1st/reverse são conferidas no subtipo.
_PRODUCT_VARIANTS = frozenset({"shadowless", "staff", "prerelease", "cosmos", "error",
                               "signed", "metal", "jumbo", "custom"})
_QUALIFIER_RE = re.compile(r"\(([^)]*)\)?")
_NAME_TIE = 3.0  # nomes a menos de 3 pontos do melhor são empate
# Palavras que não distinguem um padrão do outro: a COMC escreve "Master Ball Mirror Foil"
# onde o TCGplayer escreve "(Master Ball Pattern)".
_GENERIC_QUALIFIERS = frozenset({"pattern", "mirror", "foil", "holo", "reverse"})
# Sobras de uma variante já reconhecida ("Staff Stamp", "Black Star Promo", "Reverse Holofoil").
_VARIANT_LEFTOVERS = frozenset({"edition", "ed", "holofoil", "card", "version", "print"})
# Impressão que muda o preço e não tem token próprio: tem de estar nos dois lados ou em nenhum.
_PRINT_RE = {"stamped": re.compile(r"\bstamp(?:ed)?\b", re.I), "league": re.compile(r"\bleague\b", re.I),
             "championship": re.compile(r"\bchampionships?\b", re.I), "winner": re.compile(r"\bwinner\b", re.I),
             "pokemon center": re.compile(r"\bpok[eé]mon center\b", re.I), "prize pack": re.compile(r"\bprize pack\b", re.I)}
# Palavra de qualificador que descreve a própria carta (arte, raridade, dono do Supporter): não é outra impressão.
_SAME_CARD_WORDS = frozenset({"full", "alternate", "alt", "art", "secret", "rare", "shiny", "prime",
                              "ghetsis", "giovanni", "cyrus", "lysandre"})
# Raridade e arte por extenso dizem QUAL é a carta, não outra impressão; o carimbo ao lado continua contando.
_RARITY_RE = re.compile(
    r"\b(?:(?:special|illustration|ultra|super|hyper|mega|attack|double|secret|shiny|holo|art|amazing|rainbow|gold)\s+)*rare\b"
    r"|\b(?:full|special|alternate|alt)\s+art\b|\btrainer gallery\b|\b(?:un)?common\b", re.I)
# Etiqueta do slab: certificadora e nota ("CGC 8.5 NM/Mint+", "BGS 10 Black Label").
_GRADE_RE = re.compile(
    r"\b(?:psa|cgc|bgs|bvg|sgc|tag|mnt|ace|beckett|\d+(?:\.\d+)?|gem|mint|nmnt|nm|mt|near|ex|excellent|vg|very|good|gd|g|fair|fr"
    r"|poor|pr|pristine|perfect|black label|authentic)\b", re.I)
# A COMC escreve a versão depois do segmento "Base": "… - Jungle - [Base] - Pokemon League".
_HINT_TAIL_RE = re.compile(r"\bBase\b\]?\s+-\s+(.+)$", re.I)
_PRODUCT_QUAL_RE = re.compile(r"\([^)]*\)?|\[[^\]]*\]?")
_NAME_SURE = 80.0  # abaixo disto (e sem um nome contido no outro) é provável outra carta


def _same_name(listing_name: str, product_name: str, score: float) -> bool:
    """Nomes seguramente da mesma carta: parecidos (≥80) ou um contido no outro
    ("Special Art Rare - Zapdos ex" ⊃ "Zapdos ex"). "Leafeon" × "Flareon" dá 71.
    O nome do TCGplayer perde antes o número ("Zapdos ex - 202/165") e o apóstrofo, que
    a COMC omite ("Erikas Invitation")."""
    ta, tb = _words(listing_name), _words(clean_card_name(product_name))
    return score >= _NAME_SURE or bool(ta and tb and (ta <= tb or tb <= ta))


def _set_total_ok(listing_number: str | None, product_number: str | None) -> bool:
    """False only when listing and product BOTH carry a set-total and they disagree.

    A collector number like '4/102' fingerprints its set via the '/102' denominator.
    When the COMC listing and a candidate product both expose a set-total and the two
    differ, the candidate is from a different print run/set than the listing — a
    corroborating-signal MISMATCH, so it is rejected (guards loose set resolution and
    keeps the supranumerary '226/217' case honest). A missing total on either side is
    no signal -> allowed; a bare number is never penalized.

    Cross-convention safety: subsets number the denominator differently from the main
    set (Trainer Gallery 'TG12/TG30', Galarian Gallery 'GG01/GG70', Shiny Vault). If
    COMC supplies a numeric main-set total ('TG12/172') while TCGCSV carries the subset
    total ('TG12/TG30'), the two are INCOMPARABLE (digits vs letter-prefixed) -> no
    signal, never reject (avoids dropping a legit TG/GG match).
    """
    lt = parse_set_total(listing_number)
    pt = parse_set_total(product_number)
    if lt is None or pt is None:
        return True
    if lt.isdigit() != pt.isdigit():
        return True  # convenções de denominador diferentes -> incomparável, sem sinal
    return lt == pt


def _best_name(
    cards: list[TcgCard], norm_name: str, listing_number: str | None = None,
) -> tuple[TcgCard | None, float, float]:
    """Return (best_card, best_score, runner_up_score), skipping set-total conflicts."""
    best: TcgCard | None = None
    best_score = -1.0
    runner = -1.0
    for card in cards:
        if not _set_total_ok(listing_number, card.product.number):
            continue  # different set-total -> wrong set/print run, not a candidate
        score = fuzzy_ratio(norm_name, normalize_name(card.product.name))
        if score > best_score:
            runner = best_score
            best, best_score = card, score
        elif score > runner:
            runner = score
    return best, max(best_score, 0.0), max(runner, 0.0)


def _signal(listing: ComcListing) -> str:
    """Tudo o que a oferta diz da carta: título, versão, set, etiqueta do slab e descrição. Toda comparação lê daqui;
    campo novo da oferta entra aqui. O apelido do vendedor fica de fora: "Pokemon League Cards" é nome de loja."""
    return " | ".join(filter(None, (listing.raw_name, listing.variation, listing.set_hint, listing.grade_label,
                                    listing.description)))


def _pick_variant(
    cards: list[TcgCard], listing: ComcListing, norm_name: str, index: TcgIndex,
) -> tuple[TcgCard, float, bool]:
    """(carta, score, ambíguo) entre produtos do MESMO set+número.

    O TCGplayer lista variantes com o mesmo número ("Eevee", "Eevee (Master Ball
    Pattern)") e o nome da COMC empata em 100 com todas. No empate: qualificador entre
    parênteses citado na listagem > produto sem qualificador > qualificador que a listagem
    não cita. Se ainda sobrar mais de um, a referência mais BARATA e ``ambíguo=True``."""
    scored = [(fuzzy_ratio(norm_name, normalize_name(c.product.name)), c) for c in cards]
    best = max(s for s, _ in scored)
    said = set(normalize_name(_signal(listing)).split())
    said |= {w for t in pattern_tokens(_signal(listing)) for w in t.split()}       # "Masterball" = "Master Ball"

    def rank(card: TcgCard) -> int:
        quals = {t for q in _QUALIFIER_RE.findall(card.product.name)
                 for t in normalize_name(q).split()
                 if not t.isdigit() and t not in _GENERIC_QUALIFIERS}
        return 1 if not quals else (2 if quals <= said else 0)

    tied = [c for s, c in scored if best - s < _NAME_TIE]
    top = max(rank(c) for c in tied)
    final = [c for c in tied if rank(c) == top]

    def ref(card: TcgCard) -> float:
        r = index.reference_price(card, subtype_hint(_signal(listing), listing.condition,
                                                     card.product.rarity))
        return r[0] if r else float("inf")

    return min(final, key=ref), best, len(final) > 1 or (top == 0 and len(tied) > 1)


def pattern_issue(listing: ComcListing, product_name: str) -> str:
    """Padrão especial (bola, Energy Symbol…) só na oferta ou só no produto → motivo, ou "".
    São produtos diferentes, com preços diferentes: não há comparação possível."""
    # Cada campo repete o nome da carta no máximo uma vez, então é lido em separado. Os
    # outros não trazem o nome: "Nest Ball" em "… - Base - Nest Ball" seria o padrão.
    if other_card_ball(listing.raw_name, product_name):
        return "bola no nome de outra carta"
    said = {t for text in (listing.raw_name, listing.grade_label)
            for t in pattern_tokens(text, product_name)}
    said |= pattern_tokens(" | ".join(filter(None, (listing.variation, listing.set_hint, listing.description))))
    ref = pattern_tokens(product_name, product_name)
    if "pattern" in said | ref:  # sem nome conhecido não há como dizer que é o mesmo
        return "padrão especial sem nome conhecido"
    return ", ".join([f"{t} só na oferta" for t in sorted(said - ref)]
                     + [f"{t} só na referência" for t in sorted(ref - said)])


def _variant_issue(listing: ComcListing, card: TcgCard, sub_type: str) -> str:
    """Impressão da listagem ≠ impressão da referência usada → texto do motivo, ou ""."""
    said = variant_tokens(_signal(listing))
    sub = sub_type.lower()
    out = []
    for token, in_ref in (("1st", "1st" in sub), ("reverse", "reverse" in sub)):
        if (token in said) != in_ref:
            out.append(f"{token} só na {'referência' if in_ref else 'oferta'}")
    if is_non_holo(_signal(listing)) and "holo" in sub:
        out.append("non-holo só na oferta")
    covered = variant_tokens(f"{card.product.name} {card.product.set_name}")
    out.extend(f"{t} só na oferta" for t in sorted((said & _PRODUCT_VARIANTS) - covered))
    # O contrário só pede revisão: "Eevee" casada com o produto "Eevee (Staff)".
    out.extend(f"{t} só na referência"
               for t in sorted((variant_tokens(card.product.name) & _PRODUCT_VARIANTS) - said))
    named, offer = _prints(card.product.name), _prints(_signal(listing))
    in_set = {t for t, rx in _PRINT_RE.items() if rx.search(card.product.set_name)}
    out.extend(f"{t} só na oferta" for t in sorted(offer - named - in_set))
    out.extend(f"{t} só na referência" for t in sorted(named - offer - in_set))
    out.extend(filter(None, [pattern_issue(listing, card.product.name)]))
    return ", ".join(out)


def _prints(text: str) -> set[str]:
    """Carimbo, liga, campeonato… citados. "Staff Stamp" = "(Staff)": o token de staff/prerelease já o confere."""
    found = {t for t, rx in _PRINT_RE.items() if rx.search(text)}
    return found - {"stamped"} if variant_tokens(text) & {"staff", "prerelease"} else found


def _words(text: str) -> set[str]:
    """Palavras sem apóstrofo, que a COMC omite ("Erikas Invitation")."""
    return set(normalize_name(re.sub(r"['’]", "", text)).split())


def _odd_words(text: str, product: TcgProduct) -> set[str]:
    """Palavras de um qualificador que podem ser outra impressão. Não são: variante com token próprio, padrão
    especial, arte/raridade, letra solta ("Unown (A)") e o número da própria carta."""
    tokens = variant_tokens(text)
    words = _words(NON_HOLO_RE.sub(" ", strip_known_variants(_RARITY_RE.sub(" ", text))))
    words -= _GENERIC_QUALIFIERS | _VARIANT_LEFTOVERS | _SAME_CARD_WORDS | {"unlimited"}
    if tokens & {"staff", "prerelease"}:
        words -= {"stamp", "stamped"}
    if "promo" in tokens:
        words -= {"black", "star"}
    own = {parse_number(product.number), parse_set_total(product.number)}
    return {w for w in words if not (len(w) == 1 and w.isalpha()) and parse_number(w) not in own}


def _offer_odd_words(listing: ComcListing, product: TcgProduct) -> set[str]:
    """Versão sem carimbo conhecido ("Red Cheeks") no título, no fim do set ou na etiqueta sem a nota. Um campo por vez:
    o "Staff" do nome "League Staff" não explica o "Stamped" do set."""
    tail = _HINT_TAIL_RE.search(listing.set_hint or "")
    fields = (listing.raw_name, tail.group(1) if tail else "", _GRADE_RE.sub(" ", listing.grade_label or ""))
    return set().union(*(_odd_words(f, product) for f in fields))


def _product_quals(product: TcgProduct) -> str:
    """Qualificadores do nome no TCGplayer, sem o professor de "Professor's Research (Professor Oak)"."""
    quals = _PRODUCT_QUAL_RE.findall(product.name)
    if normalize_name(product.name).startswith("professor"):
        quals = [q for q in quals if not normalize_name(q).startswith("professor ")]
    return " ".join(quals)


def _variation_issue(listing: ComcListing, card: TcgCard) -> str:
    """Versão que só um dos lados nomeia, ou "". Vale em qualquer fonte de preço (carta solta, LP e slab): do lado
    da oferta, ``listing.variation``, o fim do set ("… - Base - Pokemon League") e o carimbo em qualquer campo;
    do lado do produto, o que está entre parênteses ("Pikachu (Red Cheeks)")."""
    product = card.product
    prints = _prints(_signal(listing)) - _prints(f"{product.name} {product.set_name}")
    if variant_tokens(product.name) & {"staff", "prerelease"}:
        prints.discard("stamped")
    only_offer = prints | (_offer_odd_words(listing, product) - _words(f"{product.name} {product.set_name}"))
    unnamed = _unnamed_variation(listing, card)
    only_offer = {t for t in only_offer if not set(t.split()) <= _words(unnamed)}
    quals = _product_quals(product)
    said = _signal(listing)
    only_ref = variant_tokens(quals) - variant_tokens(said)
    only_ref |= _odd_words(quals, product) - _words(said)
    if variant_tokens(said) & {"staff", "prerelease"}:
        only_ref -= {"stamp", "stamped"}
    return ", ".join(filter(None, [
        unnamed,
        *(f"{t} só na oferta" for t in sorted(only_offer)), *(f"{t} só na referência" for t in sorted(only_ref))]))


def sales_page_issue(listing: ComcListing, product: TcgProduct, url: str) -> str:
    """LP e slab: a oferta e o produto podem dizer "(Stamped)" e o preço vir da página da carta COMUM. O que os
    dois nomeiam tem de estar no endereço da página que deu o preço. Staff, 1st e afins ficam fora: a venda já
    precisa repetir o token deles no título."""
    slug = _words(unquote(url or "").rsplit("/", 1)[-1])
    words = _odd_words(_product_quals(product), product) | _offer_odd_words(listing, product)
    words -= _words(f"{clean_card_name(product.name)} {product.set_name}")
    in_set = _prints(product.set_name) | _prints(clean_card_name(product.name))       # "Unfair Stamp" é o nome da carta
    words |= {p for p in _prints(f"{_signal(listing)} {product.name}") - in_set if not set(p.split()) <= slug}
    missing = sorted(words - slug)
    return f"página de vendas sem {', '.join(missing)}" if missing else ""


def _unnamed_variation(listing: ComcListing, card: TcgCard) -> str:
    """Versão especial da oferta (``listing.variation``) que o produto não nomeia, ou "".
    1st/staff/prerelease… e o padrão especial saem do texto: já são conferidos à parte
    (``_variant_issue``). O que sobra ("Pokemon League") ainda precisa estar no produto."""
    said = _words(strip_known_variants(_RARITY_RE.sub(" ", listing.variation))) - _GENERIC_QUALIFIERS
    tokens = variant_tokens(listing.variation)
    if tokens or pattern_tokens(listing.variation):
        said -= _VARIANT_LEFTOVERS
    if tokens & {"staff", "prerelease"}:
        said -= {"stamp", "stamped"}
    if "promo" in tokens:
        said -= {"black", "star"}
    return listing.variation if said - _words(card.product.name) else ""


def _build_deal(
    listing: ComcListing, card: TcgCard, index: TcgIndex, settings: Settings,
    confidence: float, reason: str,
) -> Deal | None:
    # Edition/foil signal lives in the COMC set name + description, not the clean card
    # name, so feed those in too (e.g. "...- Base - 1st Edition", "Reverse Holofoil").
    prefer = subtype_hint(_signal(listing), listing.condition, card.product.rarity)
    ref = index.reference_price(card, prefer)
    if ref is None:
        if not listing.graded:
            return None
        # Slab não usa preço de carta solta: segue só com a IDENTIDADE da carta. A
        # referência 0 nunca aprova nada; o pipeline a troca pela mediana de vendas.
        return Deal(listing=listing, product=card.product,
                    price=TcgPrice(product_id=card.product.product_id, sub_type=prefer),
                    tcg_reference=0.0, price_field_used="", sub_type_used=prefer,
                    margin=float("-inf"), match_confidence=confidence, match_reason=reason,
                    card_variation=_variation_issue(listing, card))
    ref_price, sub_used, field_used = ref
    margin = gross_margin(ref_price, listing.price)
    return Deal(
        listing=listing,
        product=card.product,
        price=card.subtypes[sub_used],
        tcg_reference=ref_price,
        price_field_used=field_used,
        sub_type_used=sub_used,
        margin=margin,
        match_confidence=confidence,
        match_reason=reason,
        ref_variant_issue=_variant_issue(listing, card, sub_used),
        card_variation=_variation_issue(listing, card),
    )


def match(
    listing: ComcListing, index: TcgIndex, settings: Settings,
    context_set_key: str | None = None,
) -> Deal | None:
    """Best-effort match; returns a Deal (with margin computed) or None."""
    set_key = index.resolve_set(listing.set_hint, context_set_key) or context_set_key
    if not set_key:
        return None

    norm_name = normalize_name(listing.raw_name)
    number_key = parse_number(listing.number_hint)

    # Tier 1: exact set + number. A unique set+number is normally decisive, but a
    # mis-resolved set + a coincidental number must not pass with a wildly different
    # name (real COMC "Pokemon" listings include Topps/Bandai/etc. whose set strings
    # can resolve loosely). Require a minimal name affinity as a sanity floor.
    _NAME_FLOOR = 45.0
    # Minimum lead of the best name over the runner-up for a fuzzy (no-exact-hit)
    # match to be trusted. Tier 3 already required this; Tier 2 did not, so an
    # ambiguous near-tie (two products in the set with almost-equal names) was
    # accepted at 0.85 — a likely wrong-card match. Found via ASI-Evolve
    # (comc_tiers): adding this gap to Tier 2 took eval precision 0.90 -> 1.0 with
    # recall unchanged (vs the F1-max candidate that lowered cutoffs and dropped
    # precision to 0.81). Conservative/precision-first: ambiguous -> no deal.
    _NAME_GAP = 3.0
    if number_key:
        exact = index.by_set_number.get((set_key, number_key))
        if exact:
            # Drop exact-numerator hits whose set-total contradicts the listing's
            # (a coincidental numerator from a mis-resolved set / different print run).
            exact = [c for c in exact
                     if _set_total_ok(listing.number_hint, c.product.number)]
        if exact:
            if len(exact) == 1:
                product_name = exact[0].product.name
                score = fuzzy_ratio(norm_name, normalize_name(product_name))
                if not norm_name or _same_name(listing.raw_name, product_name, score):
                    return _build_deal(listing, exact[0], index, settings, 0.95, "set+number exact")
                if score >= _NAME_FLOOR:  # mesmo número, nome só parecido → MATCH_REVIEW
                    return _build_deal(listing, exact[0], index, settings, 0.85,
                                       f"set+number, nome DIFERENTE {score:.0f}")
            else:
                card, score, ambiguous = _pick_variant(exact, listing, norm_name, index)
                if score >= _NAME_FLOOR:
                    ambiguous = ambiguous or not _same_name(
                        listing.raw_name, card.product.name, score)
                    return _build_deal(
                        listing, card, index, settings, 0.85 if ambiguous else 0.90,
                        f"set+number, {'variante AMBÍGUA' if ambiguous else 'disambiguated by name'} "
                        f"{score:.0f}",
                    )

    candidates = index.by_set.get(set_key, [])
    if not candidates:
        return None

    card, score, runner = _best_name(candidates, norm_name, listing.number_hint)
    if card is None:
        return None

    # Tier 2: number present but no exact hit -> strong name match required,
    # and clearly ahead of the runner-up (gap gate; reject ambiguous near-ties).
    if number_key and score >= 90 and (score - runner) >= _NAME_GAP:
        return _build_deal(listing, card, index, settings, 0.85, f"name fuzzy {score:.0f} within set")

    # Tier 3: no number -> very strong, unambiguous name match
    if not number_key and score >= 92 and (score - runner) >= _NAME_GAP:
        return _build_deal(listing, card, index, settings, 0.70, f"name fuzzy {score:.0f} (no number)")

    return None
