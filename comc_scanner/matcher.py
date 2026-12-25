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
    RARITY_RE, beyond_name, clean_card_name, extra_prints, other_card_ball, pattern_tokens, print_tokens, spelled_out,
    strip_known_variants, variant_tokens,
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
# Palavra de qualificador que descreve a própria carta (arte, raridade, dono do Supporter): não é outra impressão.
_SAME_CARD_WORDS = frozenset({"full", "alternate", "alt", "art", "secret", "rare", "shiny", "prime",
                              "ghetsis", "giovanni", "cyrus", "lysandre"})
# Etiqueta do slab: certificadora e nota ("CGC 8.5 NM/Mint+", "BGS 10 Black Label").
_GRADE_RE = re.compile(
    r"\b(?:psa|cgc|bgs|bvg|sgc|tag|mnt|ace|beckett|\d+(?:\.\d+)?|gem|mint|nmnt|nm|mt|near|ex|excellent|vg|very|good|gd|g|fair|fr"
    r"|poor|pr|pristine|perfect|black label|authentic)\b", re.I)
# Na descrição ("1999 Pokemon Jungle - [Base] #49.2"): ano, número e as palavras de toda página.
_METADATA_RE = re.compile(r"#\s*\S+|\b(?:19|20)\d{2}\b|\b(?:tcg|base|set)\b", re.I)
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
    said = _words(spelled_out(_signal(listing)))                  # "Masterball" = "Master Ball", na oferta e no produto

    def rank(card: TcgCard) -> int:
        quals = {t for q in _QUALIFIER_RE.findall(card.product.name)
                 for t in _words(spelled_out(q))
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
    out.extend(filter(None, [pattern_issue(listing, card.product.name)]))
    return ", ".join(out)


def _words(text: str) -> set[str]:
    """Palavras sem apóstrofo, que a COMC omite ("Erikas Invitation")."""
    return set(normalize_name(re.sub(r"['’]", "", text)).split())


def _odd_words(text: str, product: TcgProduct) -> set[str]:
    """Palavras de um qualificador que podem ser outra impressão. Não são: variante com token próprio, padrão
    especial, arte/raridade e o número da própria carta."""
    tokens = variant_tokens(text)
    words = _words(strip_known_variants(RARITY_RE.sub(" ", NON_HOLO_RE.sub(" ", text))))
    words -= _GENERIC_QUALIFIERS | _VARIANT_LEFTOVERS | _SAME_CARD_WORDS | {"unlimited", "pokemon", "and"}
    if tokens & {"staff", "prerelease"}:
        words -= {"stamp", "stamped"}
    if "promo" in tokens:
        words -= {"black", "star"}
    own = {parse_number(product.number), parse_set_total(product.number)}
    return {w for w in words if parse_number(w) not in own}


def _offer_odd_words(listing: ComcListing, product: TcgProduct) -> set[str]:
    """Versão sem carimbo conhecido ("Red Cheeks") em cada campo da oferta, sem o que é metadado: a nota na etiqueta;
    ano, set e número na descrição. Um campo por vez: o "Staff" do nome "League Staff" não explica o "Stamped" do set."""
    tail = _HINT_TAIL_RE.search(listing.set_hint or "")
    fields = (listing.raw_name, listing.variation, tail.group(1) if tail else "", _GRADE_RE.sub(" ", listing.grade_label or ""))
    about = _METADATA_RE.sub(" ", listing.description or "")
    return set().union(*(_odd_words(f, product) for f in fields), _odd_words(about, product) - _words(listing.set_hint or ""))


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
    prints = extra_prints(_signal(listing), product.name, product.set_name)
    known = _words(f"{product.name} {product.set_name} {' '.join(prints)}")
    only_offer = prints | (_offer_odd_words(listing, product) - known)
    quals = _product_quals(product)
    said = _signal(listing)
    only_ref = (variant_tokens(quals) | print_tokens(beyond_name(product.name, product.name))) - variant_tokens(said) - print_tokens(
        f"{said} {product.set_name}")
    only_ref |= {w for w in _odd_words(quals, product) if len(w) > 1 or not w.isalpha()} - _words(f"{said} {' '.join(only_ref)}")
    if variant_tokens(said) & {"staff", "prerelease"}:
        only_ref -= {"stamp", "stamped"}
    return ", ".join([f"{t} só na oferta" for t in sorted(only_offer)] + [f"{t} só na referência" for t in sorted(only_ref)])


def sales_page_issue(listing: ComcListing, product: TcgProduct, url: str) -> str:
    """LP e slab: a oferta e o produto podem dizer "(Stamped)" e o preço vir da página da carta COMUM. O que os
    dois nomeiam tem de estar no endereço da página que deu o preço. Staff, 1st e afins ficam fora: a venda já
    precisa repetir o token deles no título."""
    slug = _words(unquote(url or "").rsplit("/", 1)[-1])
    words = {w for w in _odd_words(_product_quals(product), product) if len(w) > 1 or not w.isalpha()} | _offer_odd_words(listing, product)
    words -= _words(f"{clean_card_name(product.name)} {product.set_name}")
    words |= {p for p in extra_prints(f"{_signal(listing)} | {product.name}", clean_card_name(product.name), product.set_name)
              if not _words(p) - {"pokemon"} <= slug}
    missing = sorted(words - slug)
    return f"página de vendas sem {', '.join(missing)}" if missing else ""


# Motivos próprios na lista a conferir, para contar cada um (definição do dono, 24/12/2026).
FOIL_MANY = "Foil com mais de um acabamento possível"
PLAIN_MANY = "sem rótulo, mais de um acabamento possível"
PRICIER_REVERSE = "Reverse mais cara: conferir à mão"      # condição para liberar: CLAUDE.md
_ONLY_NAMES = {"reverse": "Reverse", "1st": "1ª edição"}
_HOLO_RE = re.compile(r"\b(?:holo(?:foil|graphic)?|foil)\b", re.I)
_UNLIMITED_RE = re.compile(r"\bunlimited\b", re.I)
_METADATA_NUMBER_RE = re.compile(r"\s*#\s*\S+")
_VAGUE_WORDS = _VARIANT_LEFTOVERS - {"holofoil"}


def _said_finish(text: str) -> set[str]:
    """Acabamento e tiragem que o texto diz: "plain" (Non-Holo), "holo", "reverse", "1st", "unlimited"."""
    said = set(variant_tokens(text) & {"reverse", "1st"})
    if is_non_holo(text):
        said.add("plain")
    if _HOLO_RE.search(strip_known_variants(NON_HOLO_RE.sub(" ", text))):      # o "Foil" de "Master Ball Mirror Foil" é do padrão
        said.add("holo")
    if _UNLIMITED_RE.search(text):
        said.add("unlimited")
    return said


def _fitting(said: set[str], finishes: tuple[str, ...]) -> list[str]:
    """Os acabamentos da carta que combinam com o que foi dito. Sem rótulo, Reverse e 1ª edição ficam fora: viriam ditas."""
    fits = [f for f in finishes if ("1st" in f.lower()) == ("1st" in said)]
    if "unlimited" in said:
        fits = [f for f in fits if "unlimited" in f.lower()]
    if "plain" in said:
        return [f for f in fits if not re.search("holo|reverse", f.lower())]
    if "reverse" in said:
        return [f for f in fits if "reverse" in f.lower()]
    if "holo" in said:
        return [f for f in fits if "holo" in f.lower()]
    return [f for f in fits if "reverse" not in f.lower()]


def plain_card(finishes: tuple[str, ...]) -> bool:
    """A versão comum da carta não é holo? Aí a venda "Non Holo" é dela mesma (caso real: Charmander de Evolutions)."""
    common = [f for f in finishes if "reverse" not in f.lower()]
    return bool(common) and not any("holo" in f.lower() for f in common)


def _finish_doubts(said: set[str], finishes: tuple[str, ...], sub_used: str, rarity: str = "") -> list[str]:
    """O que a oferta diz do acabamento aponta UM acabamento da carta, com preço próprio?
    Acabamento sem preço no dia também conta como possível."""
    if "plain" in said and said & {"holo", "reverse"} or {"1st", "unlimited"} <= said:
        return ["a oferta se contradiz no acabamento"]
    unsaid = [{t for t in ("reverse", "1st") if t in f.lower()} - said for f in finishes]
    if unsaid and all(unsaid):                          # nenhuma versão comum no catálogo para ser a da oferta calada
        names = " ou ".join(sorted({_ONLY_NAMES[t] for u in unsaid for t in u}))
        return [f"a carta só existe em {names} no catálogo, e a oferta não diz"]
    fits = _fitting(said, finishes)
    if len(fits) > 1:
        return [FOIL_MANY if "holo" in said else PLAIN_MANY if not said else "mais de um acabamento possível"]
    own = sorted(said - {"1st", "reverse"})             # as duas já são conferidas na referência e na página de vendas
    if not finishes and "holo" in rarity.lower():       # slab sem linha de preço no catálogo: a raridade diz que é holo
        own = [t for t in own if t != "holo"]
    if own and (not fits or sub_used and sub_used != fits[0]):
        return [f"{' '.join(own).replace('plain', 'non-holo')} sem preço próprio"]
    return []


def sales_finish_doubt(listing: ComcListing, finishes: tuple[str, ...]) -> list[str]:
    """LP, slab e graduação: a página de vendas junta os acabamentos da carta, salvo Reverse e 1ª edição."""
    said = _said_finish(_signal(listing))
    if finishes and said & {"1st", "reverse"} and not _fitting(said, finishes):
        return ["o catálogo não tem o acabamento da oferta"]
    mixed = [f for f in finishes if ("1st" in f.lower()) == ("1st" in said) and "reverse" not in f.lower()]
    return ["a página de vendas não separa o acabamento"] if len(mixed) > 1 and "reverse" not in said else []


def _version_doubts(listing: ComcListing, card: TcgCard, index: TcgIndex, sub_used: str) -> list[str]:
    """Dúvidas de versão e acabamento que valem em qualquer fonte de preço, com o motivo escrito."""
    product, text, said = card.product, _signal(listing), _said_finish(_signal(listing))
    quals = _product_quals(product)
    named = variant_tokens(quals) - {"reverse", "1st"} | pattern_tokens(quals) | _odd_words(quals, product)
    out = []
    if "mirror" in _words(" ".join(beyond_name(t, product.name) for t in (text, product.name))):       # "Silver Mirror" é o nome
        out.append("Mirror não diz qual é a versão")
    known = variant_tokens(f"{product.name} {product.set_name} {product.rarity or ''}")
    sales = listing.graded or (listing.condition or "").strip().lower() == "lp"      # na carta solta NM, `_variant_issue` já confere os outros
    own_product = {"promo", "classic"} | (_PRODUCT_VARIANTS if sales else set())
    out += [f"{t} sem preço próprio" for t in sorted(variant_tokens(text) & own_product - known)]
    tails = [m.group(1) for t in (listing.set_hint, _METADATA_NUMBER_RE.sub("", listing.description or "")) if (m := _HINT_TAIL_RE.search(t or ""))]
    vague = [w for field in (*_QUALIFIER_RE.findall(listing.raw_name), beyond_name(listing.raw_name, product.name), listing.variation, *tails,
                             _GRADE_RE.sub(" ", listing.grade_label or "")) if (w := _words(field)) and w <= _VAGUE_WORDS]
    only_ref = _said_finish(quals) - said - ({"holo"} if named else set())      # "(Cosmos Holo)" = "Cosmos"
    if only_ref or any((w := _words(q)) and w <= _VAGUE_WORDS for q in _PRODUCT_QUAL_RE.findall(product.name)):
        out.append(f"a versão na referência é {quals}, e a oferta não confirma")
    if vague:
        out.append(f"{' '.join(sorted(vague[0]))} não diz qual é a versão")
    out += _finish_doubts(said, tuple(card.subtypes), sub_used, product.rarity or "")
    if named or said:                                   # compara com os outros produtos da carta E com os outros acabamentos do próprio
        name = normalize_name(clean_card_name(product.name))
        same = [c for c in index.by_set_number.get((index.resolve_set(product.set_name), parse_number(product.number)), [])
                if normalize_name(clean_card_name(c.product.name)) == name]
        prices = [index.finish_price(p) for c in (same or [card]) for p in c.subtypes.values()]
        own = index.finish_price(card.subtypes[sub_used]) if sub_used else None
        if len(prices) > 1 and (own is None or None in prices or own[0] > min(p[0] for p in prices) + 0.005):
            only_reverse = "reverse" in said and "1st" not in said and not named
            out.append(PRICIER_REVERSE if only_reverse else "versão mais cara que a mais barata da carta")
    return out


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
                    card_variation=_variation_issue(listing, card), finishes=tuple(card.subtypes),
                    version_doubts=tuple(_version_doubts(listing, card, index, "")))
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
        finishes=tuple(card.subtypes),
        version_doubts=tuple(_version_doubts(listing, card, index, sub_used)),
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
