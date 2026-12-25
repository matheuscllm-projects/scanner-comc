"""Orquestração do scanner único COMC → referência de preço → funil → entrega.

Fluxo por set (catálogo ``comc_set_slugs.json``, agrupado em ``groups.py``):

    COMC set-path browse (2 passadas: cartas soltas ``aUngraded`` + slabs ``aGraded``)
    → funil ``process_listing`` (tipo/condição NM/idioma EN/piso US$/Pokémon icônico)
    → ``matcher.match`` (identifica a carta no TCGplayer; confiança 0-1)
    → referência: raw NM = TCGplayer market (tcgcsv/TCGdex; EX-NM vai para revisão sem
      preço); raw LP = mediana de
      vendas LP (PriceCharting, ≥3, nunca vs NM); slab = mediana de vendas concluídas da
      MESMA certificadora+nota+variante (PriceCharting; coluna/nota vizinha nunca é referência)
    → desconto ≥ ``MIN_DISCOUNT_PERCENT`` → status OK / MATCH_REVIEW
    → ``BestDeals`` (dedupe) → ``Reporter.flush`` (JSON/CSV + tabela)

Sem estado entre dias: nenhum cursor de retomada; snapshot tcgcsv e cache
PriceCharting são do dia; cada run começa do zero (decisão do operador).
"""
from __future__ import annotations

import datetime
import json
import logging
import re
import signal
import time
from collections import Counter
from itertools import zip_longest
from pathlib import Path
from types import SimpleNamespace

from .comc_scraper import ComcAccessError, ComcBlockedError, ComcScraper, _deslug
from .config import Settings
from .groups import is_scannable
from .grading import Grade
from .grading_mode import build_case, effective_cost, plan_for
from .iconic import match_iconic
from .languages import detect_language, language_label
from .margin import gross_margin
from .matcher import match, pattern_issue, plain_card, sales_finish_doubt, sales_page_issue
from .models import STATUS_BELOW_RULE, STATUS_OK, STATUS_REVIEW, Deal
from .normalize import normalize_set, set_aliases
from .pricecharting_client import (PcError, PcPageNotSaved, graded_reference, grading_snapshot, has_pattern, page_words,
                                   product_page_url, raw_condition_reference, raw_plausibility,
                                   variant_tokens)
from .ranking import sort_key
from .reporter import Reporter, classify_row
from .saved_pages import SavedPages
from .segments import TcgSet, select_sets, to_sets
from .tcg_index import TcgIndex
from .tcgcsv_client import TcgCsvClient
from .tcgdex_client import TcgdexClient

log = logging.getLogger("comc_scanner.pipeline")

KIND_RAW = "raw"
KIND_SLAB = "slab"
TODO_LIMIT = 25  # páginas pedidas por vez em abrir.html
_VERSION_LABEL = {"reverse": "Reverse Holo", "1st": "1st Edition", "shadowless": "Shadowless"}


class FunnelStats(Counter):
    """Contadores do funil (spec §13): quantas listagens entraram e por que saíram."""

    def bump(self, key: str) -> None:
        self[key] += 1


class BestDeals:
    """Deals aprovados (e os de confiança baixa), deduplicados por listagem."""

    def __init__(self, top_n: int):
        self.top_n = top_n
        self.best: dict[tuple, Deal] = {}
        self.low: dict[tuple, Deal] = {}
        self.unlisted: dict[tuple, Deal] = {}      # em dúvida e abaixo do corte: só entra se a oferta também saiu limpa

    @staticmethod
    def _key(deal: Deal) -> tuple:
        """Chave única: a OFERTA da COMC (spec §12), mesmo que a segunda leitura case com outra carta."""
        ident = deal.listing.offer_id
        return (ident,) if ident else (
            deal.product.product_id, deal.listing_type, f"{deal.listing.raw_name}:{round(deal.listing.price, 2)}")

    def add(self, deal: Deal, gate: float, threshold: float) -> bool:
        """True = listagem NOVA; False = duplicata (mesma listagem vista de novo, ex.
        paginação com empate de preço) — o chamador conta em `dedup_dropped` para o
        funil bater com a tabela. Das duas leituras fica a que tem dúvida; entre iguais, a de maior margem."""
        def rank(d: Deal) -> tuple[bool, bool, float]:
            return d.match_confidence < gate, d.status == STATUS_REVIEW, d.margin

        key = self._key(deal)
        listed = self.best.get(key) or self.low.get(key)
        if listed is None and (deal.below_cut or deal.margin < threshold):
            if deal.status == STATUS_REVIEW:
                self.unlisted[key] = deal
            return False
        cur = listed or self.unlisted.get(key)
        winner = deal if cur is None or rank(deal) > rank(cur) else cur
        if winner is not listed:
            self.best.pop(key, None)
            self.low.pop(key, None)
            (self.low if winner.match_confidence < gate else self.best)[key] = winner
        return listed is None

    def qualifying(self) -> list[Deal]:
        """As OK na ordem do ranking; depois as outras (abaixo da régua e "a conferir"), na ordem da coleta."""
        rest = [d for d in self.best.values() if d.status != STATUS_OK]
        return sorted((d for d in self.best.values() if d.status == STATUS_OK), key=lambda d: sort_key(d.as_row())) + rest

    def low_conf(self) -> list[Deal]:
        return list(self.low.values())


def _grade_from_key(key: str | None) -> Grade | None:
    """'CGC 10 PRISTINE' → Grade (a chave normalizada gravada no listing)."""
    if not key:
        return None
    parts = key.split(" ")
    try:
        return Grade(grader=parts[0], value=float(parts[1]),
                     qualifier=parts[2] if len(parts) > 2 else "")
    except (IndexError, ValueError):
        return None


class Scanner:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = TcgCsvClient(settings)
        # Fallback price source (TCGdex) — used only if TCGCSV fails for a set.
        self._tcgdex = TcgdexClient(settings) if settings.tcgdex_fallback else None
        self.saved_pages = SavedPages(settings.saved_pages_dir) if settings.saved_pages_dir else None
        self._wanted_pages: dict[str, dict] = {}  # páginas que faltam salvar → por que valem
        self.reporter = Reporter(settings)
        self.stats = FunnelStats()
        self._own_set_urls: set[str] = set()    # ofertas já avaliadas com o preço do próprio set
        self._other_set_urls: set[str] = set()  # em "conferir" só porque o set delas não estava carregado
        self._stop = False
        self._pc_errors = 0      # falhas SEGUIDAS do PriceCharting
        self._pc_down = False    # ≥PC_MAX_CONSECUTIVE_ERRORS → slabs suspensos no run
        self.aborted = False     # run interrompido (browser fechado / COMC inacessível)
        self._paths: dict[tuple[int, str], list[str]] = {}  # (group_id, caminho) → a tentar, em ordem
        self._catalog_index: TcgIndex | None = None  # só NOMES de todos os sets do catálogo
        self._pc_link_errors = 0  # falhas SEGUIDAS do link [referência] (cosmético)
        self._pc_link_down = False  # ≥PC_LINK_MAX_ERRORS → só o link é suspenso
        try:
            signal.signal(signal.SIGINT, self._on_signal)
            signal.signal(signal.SIGTERM, self._on_signal)
        except (ValueError, OSError):
            pass  # not in main thread

    def _on_signal(self, *_a) -> None:
        log.warning("Stop requested; will flush what was found so far.")
        self._stop = True

    # --- index helpers ---------------------------------------------------
    def _ensure_index(self, sets: list[TcgSet], index: TcgIndex) -> None:
        for ts in sets:
            if index.has_group(ts.group_id):
                continue
            products, prices = self._fetch_set_data(ts)
            if not products:
                self.stats.bump("sets_without_reference")
                continue  # no source could price this set; skip (already logged)
            index.add_group(ts.group_id, ts.name, ts.abbreviation, products, prices)

    def _fetch_set_data(self, ts: TcgSet) -> tuple[list[dict] | None, list[dict] | None]:
        """Set products/prices from TCGCSV, falling back to TCGdex on failure/empty."""
        try:
            products = self.client.products(ts.group_id)
            prices = self.client.prices(ts.group_id)
            if products and prices:
                return products, prices
            log.warning("TCGCSV returned no data for set '%s' (group %s); trying TCGdex.",
                        ts.name, ts.group_id)
        except RuntimeError as exc:
            log.warning("TCGCSV unavailable for set '%s' (%s); trying TCGdex fallback.",
                        ts.name, exc)
        if self._tcgdex is None:
            return None, None
        try:
            p2, pr2 = self._tcgdex.set_products_prices(ts.name, ts.abbreviation)
        except RuntimeError as exc:
            log.warning("TCGdex fallback also failed for set '%s' (%s).", ts.name, exc)
            return None, None
        if p2:
            log.warning("Set '%s' priced via TCGdex fallback (%d products) — TCGCSV was "
                        "unavailable; this set was SLOW (1 request/card).", ts.name, len(p2))
            return p2, pr2
        log.warning("No price source could provide set '%s'; skipping.", ts.name)
        return None, None

    def _alias_map(self, sets: list[TcgSet]) -> dict[str, TcgSet]:
        amap: dict[str, TcgSet] = {}
        for ts in sets:
            for a in set_aliases(ts.name) | {normalize_set(ts.abbreviation)}:
                if a:
                    amap.setdefault(a, ts)
        return amap

    # --- utilities -------------------------------------------------------
    def capture(self, url: str, out_path: str) -> None:
        """Save a rendered COMC page to disk (for offline selector tuning / fixtures)."""
        try:
            with ComcScraper(self.settings) as scraper:
                scraper.capture(url, out_path)
        except (ImportError, ComcAccessError) as exc:
            log.error("Capture unavailable: %s", exc)

    def warm_profile(self, wait_s: int = 30, url: str | None = None) -> bool:
        """Headful warm-up: clear Cloudflare once so the persistent profile stores the
        cf_clearance cookie. Re-run when the cookie expires (CF challenges again)."""
        self.settings.comc_headless = False
        try:
            with ComcScraper(self.settings) as scraper:
                ok = scraper.warm(url=url, wait_s=wait_s)
        except (ImportError, ComcAccessError) as exc:
            log.error("Warm-up unavailable: %s", exc)
            return False
        log.info("Profile dir: %s", self.settings.comc_profile_dir)
        return ok

    def _load_slug_catalog(self, path: Path | None = None) -> dict:
        p = path or (Path(__file__).resolve().parent / "comc_set_slugs.json")
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                log.error("Catálogo de slugs CORROMPIDO/ilegível (%s): %s", p, exc)
                return {}
        return {}

    MIN_OWN_SET_SHARE = 0.8  # página 1 tem de ser do PRÓPRIO set (subsets dele contam)

    _KEY_STRONG = frozenset({"pokemon", "the", "and", "tcg"})
    _KEY_WEAK = frozenset({"base", "set"})      # sufixo/edição genéricos ("… - Base")
    _KEY_SERIES = ("ex", "xy", "sm", "swsh", "sv")
    _KEY_ALIAS = (("sm", frozenset({"sun", "moon"})), ("swsh", frozenset({"sword", "shield"})),
                  ("sv", frozenset({"scarlet", "violet"})))

    @classmethod
    def _alias(cls, toks: set[str]) -> set[str]:
        for sigla, extenso in cls._KEY_ALIAS:
            if sigla in toks:
                toks = (toks - {sigla}) | set(extenso)  # "SM Base Set" ↔ "Sun  Moon - Base"
        return toks

    @classmethod
    def _tokens(cls, text: str, alias: bool = True) -> set[str]:
        import re as _re
        import unicodedata
        t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
        t = t.replace("&", " ").replace("-", " ").replace(":", " ").replace("_", " ")
        toks = set(_re.findall(r"[a-z0-9]+", t)) - cls._KEY_STRONG
        return cls._alias(toks) if alias else toks

    @classmethod
    def _set_key(cls, text: str) -> tuple[frozenset[str], bool]:
        """(chave, exata). Chave = tokens distintivos do nome do set. Quando o nome só tem
        palavras genéricas/de série ("Base Set", "XY Base Set", "SM Base Set") ou só
        dígitos ("Base Set 2"), a comparação é EXATA (núcleo do hint == chave), senão
        {base} casaria qualquer slug "…_-_Base" de uma categoria-pai (review PR B)."""
        import re as _re
        toks = cls._tokens(text, alias=False)  # decisão sobre as siglas originais
        series_re = _re.compile(r"(" + "|".join(cls._KEY_SERIES) + r")\d*")
        distinct = {w for w in toks - cls._KEY_WEAK if not series_re.fullmatch(w)}
        if distinct and not all(w.isdigit() for w in distinct):
            return frozenset(cls._alias(distinct)), False
        return frozenset(cls._alias(toks - cls._KEY_WEAK)), True

    @classmethod
    def _hint_tokens(cls, text: str) -> set[str]:
        """Tokens do `set_hint` da listagem (mesma normalização/aliases da chave)."""
        return cls._tokens(text)

    @classmethod
    def own_set_share(cls, set_name: str, listings) -> float:
        """Fração das listagens cujo `set_hint` é do próprio set: chave ⊆ hint (subsets
        do set — Reverse Foil, idioma — contam; OUTRO set não); nomes genéricos exigem
        núcleo do hint (sem base/set) IGUAL à chave."""
        key, exact = cls._set_key(set_name)
        if not listings:
            return 0.0
        if exact:
            hits = sum(1 for L in listings if (cls._hint_tokens(L.set_hint) - cls._KEY_WEAK) == set(key))
        else:
            hits = sum(1 for L in listings if key <= cls._hint_tokens(L.set_hint))
        return hits / len(listings)

    # Palavras que só dizem tiragem/acabamento/idioma: "Sun Moon - Base - Reverse Foil" segue sendo SM Base.
    _HINT_NOISE = re.compile(
        r"\b(?:reverse|foil|holo(?:foil)?|mirror|1st|edition|shadowless|unlimited|german|french"
        r"|spanish|italian|portuguese|japanese|korean|chinese|thai|indonesian|dutch|russian"
        r"|polish|non|cosmos|staff|pre[\s-]?release|stamped|jumbo)\b", re.I)

    @staticmethod
    def _index_of_names(names) -> TcgIndex:
        idx = TcgIndex()
        for i, name in enumerate(names):
            idx.add_group(i, name, "", [], [])
        return idx

    def _belongs(self, set_name: str, set_hint: str | None) -> bool:
        """A listagem é do próprio set? Compara o nome da COMC com TODOS os sets do
        catálogo: "Pokemon Platinum - Arceus - Base" é Arceus, não Platinum (só procurar
        "platinum" no texto não bastava). Nome que não casa set nenhum → `own_set_share`."""
        if self._catalog_index is None:
            self._catalog_index = self._index_of_names(
                n for n, i in self._load_slug_catalog().items() if isinstance(i, dict) and i.get("slug"))
        if not set_hint:
            return True  # vitrine sem nome de set: sem sinal, vale o caminho aberto
        real = self._catalog_index.resolve_set(set_hint)
        if real:
            return real == normalize_set(set_name)
        clean = SimpleNamespace(set_hint=self._HINT_NOISE.sub(" ", set_hint or ""))
        return self.own_set_share(set_name, [clean]) == 1.0

    def _own_pages(self, scraper, ts: TcgSet, year: str, slug: str, graded: bool):
        """Páginas do set, só se a página 1 for mesmo dele (≥`MIN_OWN_SET_SHARE`).

        Caminho errado na COMC não dá erro: abre OUTRO set ou o ano inteiro, e as cartas
        seriam comparadas com os preços deste. Aqui o caminho reprovado é trocado pelo
        alternativo do catálogo (`alt_slugs`); sem nenhum bom, o set sai contado como não
        varrido. O caminho que serviu na 1ª passada é o único usado na seguinte."""
        paths = self._paths.setdefault((ts.group_id, slug), [slug])
        rejected = False
        for path in list(paths):
            pages = scraper.iter_listings(
                search_term=None, era_path=f"{year}/{path}" if year else path,
                max_pages=self.settings.max_pages_per_set, graded=graded)
            first = next(pages, None)
            if first is None:
                if getattr(scraper, "incomplete", None):
                    return  # a página falhou: não prova que o caminho está errado
                continue
            listings = first[1]
            share = sum(self._belongs(ts.name, L.set_hint) for L in listings) / max(len(listings), 1)
            if share < self.MIN_OWN_SET_SHARE:
                rejected = True
                log.error("Set '%s': o caminho '%s' abre outro conjunto de cartas (só %.0f%% do "
                          "próprio set).", ts.name, path, share * 100)
                paths.remove(path)
                continue
            self._paths[(ts.group_id, slug)] = [path]
            yield first
            yield from pages
            return
        if rejected:
            self.stats.bump("sets_wrong_path")

    def validate_slugs(self, revalidate: bool = False,
                       catalog_path: Path | None = None) -> dict[str, int]:
        """Live-validate catalog slugs still `validated: false` (page-1 scrape each).
        Returns {set_name: page-1 listing count} (-1 = Cloudflare block, 0 = empty).
        Só valida se ≥MIN_OWN_SET_SHARE da página 1 for do próprio set: slug errado ou
        acentuado cai numa categoria-pai da COMC (ano inteiro) e mistura sets."""
        path = catalog_path or (Path(__file__).resolve().parent / "comc_set_slugs.json")
        slugs = self._load_slug_catalog(path)
        pending = [
            (name, info) for name, info in slugs.items()
            if not name.startswith("_") and isinstance(info, dict) and info.get("slug")
            and (revalidate or not info.get("validated"))
        ]
        self._catalog_index = self._index_of_names(n for n, _ in slugs.items() if not n.startswith("_"))
        results: dict[str, int] = {}
        if not pending:
            log.info("Slug catalog: nothing pending validation.")
            return results
        log.info("Validating %d catalog slugs (one page-1 scrape each).", len(pending))
        today = datetime.date.today().isoformat()
        try:
            with ComcScraper(self.settings) as scraper:
                for name, info in pending:
                    year = str(info.get("year", ""))
                    count, share = 0, 0.0
                    era_path = info["slug"]
                    try:
                        # O caminho principal e, se ele não servir, os prováveis (`alt_slugs`).
                        for slug in [info["slug"], *info.get("alt_slugs", [])]:
                            era_path = f"{year}/{slug}" if year else slug
                            _page, page1 = next(iter(scraper.iter_listings(
                                search_term=None, era_path=era_path, max_pages=1)), (1, []))
                            own = round(sum(self._belongs(name, L.set_hint) for L in page1)
                                        / max(len(page1), 1), 2)
                            if own >= share and page1:
                                count, share = len(page1), own
                            if page1 and own >= self.MIN_OWN_SET_SHARE:
                                info["slug"] = slug
                                break
                    except ComcBlockedError:
                        log.warning("Slug '%s' (%s): Cloudflare block; left unvalidated.",
                                    name, era_path)
                        results[name] = -1
                        continue
                    results[name] = count
                    info["page1_own_share"] = share
                    if count > 0 and share >= self.MIN_OWN_SET_SHARE:
                        info["validated"] = True
                        info.pop("provisional", None)
                        info.pop("alt_slugs", None)
                        info["validated_at"] = today
                        info["page1_listings"] = count
                        log.info("Slug '%s' OK: %d listings on page 1 (%.0f%% do próprio set).",
                                 name, count, share * 100)
                    elif count > 0:
                        info["validated"] = False
                        info.pop("validated_at", None)   # metadados do sucesso antigo saem
                        info.pop("page1_listings", None)
                        log.warning("Slug '%s' (%s): %d listagens mas só %.0f%% do próprio set — "
                                    "categoria-pai da COMC; slug NÃO validado.",
                                    name, era_path, count, share * 100)
                    else:
                        log.warning("Slug '%s' (%s): 0 listings — slug likely wrong.",
                                    name, era_path)
        except ComcAccessError as exc:
            log.error("COMC access blocked: %s", exc)
        path.write_text(json.dumps(slugs, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
        ok = sum(1 for name, c in results.items()
                 if c > 0 and slugs.get(name, {}).get("validated") is True)
        log.info("Slug validation done: %d/%d confirmed; catalog updated at %s.",
                 ok, len(pending), path)
        return results

    # --- filtros do funil --------------------------------------------------
    def _condition_ok(self, listing, era: str = "") -> bool:
        """Condição por igualdade: só "nm" (em todas as eras, política 2026-09-06 — EX-NM
        vai para a revisão sem preço presumido, mesmo que um .env antigo a liste).
        Vazia/desconhecida → fora (nunca comparar com o preço NM)."""
        cond = (listing.condition or "").strip().lower()
        allow = (self.settings.comc_condition_allow_vintage if era == "vintage"
                 else self.settings.comc_condition_allow)
        return cond == "nm" and cond in allow

    def _variant_ok(self, listing) -> bool:
        """Keep only explicitly selected languages; unmarked COMC listings are EN."""
        language = listing.language or detect_language(
            listing.set_hint or "", listing.raw_name or "", listing.description or "", listing.url or "")
        listing.language = language
        return language in self.settings.languages

    def _price_ok(self, listing) -> bool:
        floor = self.settings.min_comc_price
        return floor <= 0 or listing.price >= floor

    def _price_ceiling_ok(self, listing) -> bool:
        """Teto de orçamento por carta (`--max-price`); 0 desliga. Corta ANTES da
        consulta ao PriceCharting (1 request/carta)."""
        cap = self.settings.max_comc_price
        return cap <= 0 or listing.price <= cap

    def _chase_ok(self, product) -> bool:
        if not self.settings.chase_only:
            return True
        rarity = (product.rarity or "").strip().lower()
        return bool(rarity) and rarity not in self.settings.chase_exclude_rarities

    def _grade_ok(self, listing) -> bool:
        return bool(listing.grade) and listing.grade in self.settings.graded_allow

    PC_MAX_CONSECUTIVE_ERRORS = 5
    PC_LINK_MAX_ERRORS = 3  # breaker PRÓPRIO do link (nunca derruba slabs/LP)

    @staticmethod
    def _listing_variants(listing) -> frozenset[str]:
        """Tokens de variante da listagem COMC (reverse, 1st, shadowless, promo…). A venda
        comparável precisa ter EXATAMENTE o mesmo conjunto — nunca associação aproximada
        silenciosa entre variantes."""
        blob = " ".join(p for p in (listing.raw_name, listing.description,
                                    listing.grade_label, listing.set_hint) if p)
        return variant_tokens(blob)

    def _pc_source(self, deal: Deal) -> dict:
        """De onde vêm as páginas do PriceCharting: do site ou da pasta de páginas salvas."""
        source = {"cache_dir": self.settings.pc_cache_dir, "variants": self._listing_variants(deal.listing)}
        if plain_card(deal.finishes):
            source["plain"] = True
        if self.saved_pages is not None:
            source["pages"] = self.saved_pages
        return source

    def _want_page(self, deal: Deal, missing: PcPageNotSaved, check_only: bool = False) -> None:
        """Anota a página que falta salvar. ``check_only``: a carta solta já tem preço (TCGplayer)
        e a página só serviria para conferir. A ordem da lista usa o desconto sobre a carta SOLTA
        do TCGplayer: não é referência de slab, só um palpite de qual página abrir primeiro."""
        listing = deal.listing
        words = sorted(_VERSION_LABEL[v] for v in page_words(self._listing_variants(listing)))
        want = self._wanted_pages.setdefault(missing.key, {
            "key": missing.key, "url": missing.url, "why": missing.why,
            "version": "versão " + " + ".join(words) if words else "versão comum (sem colchetes no nome)",
            "name": f"{deal.product.name} #{deal.product.number}", "set": deal.product.set_name,
            "offers": {}, "gap": float("-inf"), "check_only": True})
        want["offers"][listing.offer_id] = listing.grade_label or listing.grade or \
            f"solta {(listing.condition or '').upper()}".strip()
        want["gap"] = max(want["gap"], gross_margin(deal.tcg_reference, listing.price))
        want["check_only"] = want["check_only"] and check_only

    def pages_to_save(self, limit: int = TODO_LIMIT) -> tuple[list[tuple[str, str, str]], int, list[str]]:
        """(itens para abrir.html, total que falta, identidades pedidas). Alterna carta sem preço
        nenhum (slab, LP, grading) com carta solta já aprovada que só espera conferência. A que já
        foi pedida em 2 buscas e não apareceu vai para o fim: talvez não exista no site."""
        asked = self.saved_pages.asked if self.saved_pages is not None else {}
        ordered = sorted(self._wanted_pages.values(), key=lambda w: (-w["gap"], w["name"], w["url"]))
        queues = [[w for w in ordered if w["check_only"] is flag] for flag in (False, True)]
        mixed = [w for pair in zip_longest(*queues) for w in pair if w]
        mixed.sort(key=lambda w: asked.get(w["key"], 0) >= 2)
        items = []
        for w in mixed[:limit]:
            kinds = ", ".join(sorted(set(w["offers"].values())))
            why = "" if w["why"] == "ainda não foi salva" else f" · {w['why']}"
            if asked.get(w["key"], 0) >= 2:
                why += f" · já pedida em {asked[w['key']]} buscas: se não existe no site, ignore"
            items.append((w["url"], w["name"],
                          f"{w['set']} · {w['version']} · {len(w['offers'])} oferta(s): {kinds}{why}"))
        return items, len(mixed), [w["key"] for w in mixed[:limit]]

    def _pc_guarded(self, fn, *args, **kwargs):
        """Chama a fonte PriceCharting sob o circuit breaker.

        Retorna ("ok", ref) | ("no_reference", None) (a carta não tem vendas comparáveis
        suficientes — decisão da fonte, não erro) | ("pc_error", None) (a FONTE falhou:
        rede/bloqueio/layout — contado à parte, nunca confundido com "sem venda") |
        ("not_saved", erro) (modo páginas salvas: falta a página; não suspende as outras)."""
        if self._pc_down:
            return "pc_error", None
        try:
            ref = fn(*args, **kwargs)
        except PcPageNotSaved as exc:
            return "not_saved", exc
        except PcError as exc:
            self._pc_errors += 1
            log.warning("PriceCharting falhou (%d seguidas): %s", self._pc_errors, exc)
            if self._pc_errors >= self.PC_MAX_CONSECUTIVE_ERRORS:
                self._pc_down = True
                log.error("PriceCharting: %d falhas seguidas — referências de vendas suspensas "
                          "neste run (slabs e raw LP NÃO são avaliados a partir daqui).",
                          self._pc_errors)
            return "pc_error", None
        self._pc_errors = 0
        return ("ok", ref) if ref is not None else ("no_reference", None)

    @staticmethod
    def _apply_sales_ref(deal: Deal, ref, source: str) -> None:
        """Troca a referência do deal pela mediana de vendas (slab ou LP). Só aqui um
        deal muda de referência; a comparação final usa exclusivamente esta mediana."""
        deal.tcg_reference = ref.price
        deal.price_field_used = ref.label
        deal.ref_source = source
        deal.ref_url = ref.url
        deal.ref_sales_median = ref.price
        deal.ref_n_sales = ref.n_sales
        deal.ref_liquidity = ref.liquidity
        deal.ref_window_days = ref.window_days
        deal.ref_column_price = ref.column_price
        deal.margin = gross_margin(ref.price, deal.listing.price)
        Scanner._check_sales_page(deal)

    @staticmethod
    def _check_sales_page(deal: Deal) -> None:
        """Preço de vendas: a página que o deu (``ref_url``) tem de ser a da impressão ofertada."""
        issue = sales_page_issue(deal.listing, deal.product, deal.ref_url)
        deal.card_variation = ", ".join(filter(None, [deal.card_variation, issue]))
        deal.version_doubts = tuple(dict.fromkeys((*deal.version_doubts, *sales_finish_doubt(deal.listing, deal.finishes))))

    def _slab_reference(self, deal: Deal) -> str:
        """Referência do slab = mediana de vendas concluídas da MESMA carta, variante,
        certificadora, nota e subcategoria (PriceCharting agrega; coluna exata e bucket
        genérico NUNCA são referência). Retorna "ok" | "no_reference" | "pc_error" |
        "not_saved" | "malformed"; só "ok" muta o deal. Um slab nunca é comparado com preço raw."""
        grade = _grade_from_key(deal.listing.grade)
        if grade is None:
            log.error("Slab com nota ilegível: %r (%s)", deal.listing.grade, deal.listing.url)
            return "malformed"
        outcome, ref = self._pc_guarded(
            graded_reference, deal.product.name, deal.product.number, deal.product.set_name,
            grade, **self._pc_source(deal))
        if outcome == "not_saved":
            self._want_page(deal, ref)
        if outcome == "ok":
            self._apply_sales_ref(deal, ref, "pricecharting-sales")
        return outcome

    def _lp_reference(self, deal: Deal) -> str:
        """Referência de carta solta LP = mediana de ≥3 vendas explicitamente LP/Lightly
        Played da mesma carta e variante (nunca o preço NM). "ok" | "no_reference" |
        "pc_error" | "not_saved"."""
        outcome, ref = self._pc_guarded(
            raw_condition_reference, deal.product.name, deal.product.number,
            deal.product.set_name, "LP", **self._pc_source(deal))
        if outcome == "not_saved":
            self._want_page(deal, ref)
        if outcome == "ok":
            self._apply_sales_ref(deal, ref, "pricecharting-sales-lp")
        return outcome

    def _raw_plausibility(self, deal: Deal, st: FunnelStats) -> None:
        """Teste de plausibilidade da referência raw NM (operador, 2026-09-06): mediana
        de ≥3 vendas de carta SOLTA da mesma carta/variante no PriceCharting, guardada
        SÓ como sinal (`raw_sales_*`); `classify_row` manda para MATCH_REVIEW quando o
        TCGplayer market diverge >40% dela. O preço NUNCA é trocado. Só roda quando a
        página da carta já foi resolvida para o link (mesma busca; +1 request cacheado).
        Falha da fonte é contada e ignorada — nunca derruba slabs/LP nem o run."""
        try:
            ref = raw_plausibility(deal.product.name, deal.product.number, deal.product.set_name,
                                   **self._pc_source(deal))
        except PcPageNotSaved as exc:
            st.bump("raw_page_not_saved")
            deal.raw_check = "error"
            self._want_page(deal, exc, check_only=True)
            return
        except PcError as exc:
            st.bump("raw_plausibility_error")
            deal.raw_check = "error"
            log.warning("PriceCharting (plausibilidade raw) falhou: %s", exc)
            return
        if ref is None:
            st.bump("raw_plausibility_missing")
            deal.raw_check = "missing"
            return
        deal.raw_sales_median, deal.raw_sales_n, deal.raw_sales_label = ref.price, ref.n_sales, ref.label
        st.bump("raw_plausibility_ok")
        deal.raw_check = "ok"

    def _process_grading(self, deal: Deal, st: FunnelStats) -> Deal | None:
        """Modo grading (operador, 2026-11-16): a listagem solta NM já identificada vira
        uma CONTA de graduação em vez de passar pelo crivo de desconto.

        Uma consulta ao PriceCharting por carta (página da variante EXATA da listagem):
        referência da nota máxima e da 2ª nota (mediana de vendas da mesma
        certificadora+nota+variante), censo de população e volume. Saídas contadas no
        funil: fonte falhou (`grading_pc_error`), sem página da variante
        (`grading_no_page`), nota máxima sem venda comparável
        (`grading_no_top_reference`) e nota máxima que não paga o custo total
        (`grading_top_below_cost`). As três primeiras vão para "conferir", sem preço, e o
        padrão especial também, antes de consultar a fonte. O que sobra entra na tabela com status OK ou
        ABAIXO_DA_REGUA, ou vai a conferir (MATCH_REVIEW) — nada é aprovado para compra; a decisão é do operador."""
        s = self.settings
        if has_pattern(deal.product.name):
            st.bump("grading_no_page")
            self.reporter.add_unpriced(deal.listing, "versão com padrão especial, sem página de vendas "
                                                     "própria: conferir")
            return None
        plan = plan_for(s.grading_grader)
        outcome, snap = self._pc_guarded(
            grading_snapshot, deal.product.name, deal.product.number, deal.product.set_name,
            (plan.top, plan.second), **self._pc_source(deal))
        if outcome == "not_saved":
            st.bump("grading_page_not_saved")
            self.reporter.add_unpriced(deal.listing, "graduação: not_saved")
            self._want_page(deal, snap)
            return None
        if outcome == "pc_error":
            st.bump("grading_pc_error")
            self.reporter.add_unpriced(deal.listing, "graduação: pc_error")
            return None
        if outcome != "ok":
            st.bump("grading_no_page")
            self.reporter.add_unpriced(deal.listing, "graduação: no_reference")
            return None
        case = build_case(plan, snap, comc_price=deal.listing.price,
                          raw_value=deal.tcg_reference,
                          grading_cost=effective_cost(plan, s.grading_cost_usd),
                          pokemon_rank=deal.pokemon_rank, copies=deal.listing.quantity)
        if case is None:
            st.bump("grading_no_top_reference")
            self.reporter.add_unpriced(deal.listing, "graduação: no_reference")
            return None
        deal.grading = case
        if case.spread_top <= 0:
            st.bump("grading_top_below_cost")
            deal.ref_url = snap.url
            self._check_sales_page(deal)
            return self._only_if_doubt(deal)
        deal.ref_url = snap.url
        self._check_sales_page(deal)
        status, reasons = classify_row(deal.as_row(), trust=s.trust_confidence)
        return self._settle(deal, status, reasons, st)

    def _only_if_doubt(self, deal: Deal) -> Deal | None:
        """Leitura que não passou no corte de preço. Limpa, morre aqui. Em dúvida, segue marcada (``below_cut``): se a mesma
        oferta também saiu limpa em outra leitura, a dúvida tem de vencer (``BestDeals.add``)."""
        status, reasons = classify_row(deal.as_row(), trust=self.settings.trust_confidence,
                                       extreme_pct=self.settings.extreme_discount_percent)
        if status != STATUS_REVIEW:
            return None
        deal.status, deal.review_reasons, deal.below_cut = status, tuple(reasons), True
        return deal

    def _settle(self, deal: Deal, status: str, reasons: list[str], st: FunnelStats) -> Deal:
        """Grava o status da linha: é ele que as saídas leem para deixá-la dentro ou fora do cálculo."""
        low = deal.match_confidence < self.settings.min_match_confidence
        if low and status != STATUS_REVIEW:
            status, reasons = STATUS_REVIEW, [f"confiança<{self.settings.min_match_confidence:.2f}", *reasons]
        deal.status, deal.review_reasons = status, tuple(reasons)
        st.bump("low_confidence" if low else {STATUS_OK: "ok", STATUS_BELOW_RULE: "below_rule"}.get(status, "review"))
        return deal

    def _is_lp(self, listing) -> bool:
        return self.settings.lp_with_reference and \
            (listing.condition or "").strip().lower() == "lp"

    def process_listing(self, listing, index: TcgIndex, ctx: str | None, kind: str,
                        stats: FunnelStats | None = None, era: str = "",
                        other_set: bool = False) -> Deal | None:
        """Funil completo de UMA listagem (spec §2-§7). Retorna o Deal aprovado
        (OK, ABAIXO_DA_REGUA ou MATCH_REVIEW), a leitura em dúvida abaixo do corte (``below_cut``) ou None; cada saída é contada em `stats`.
        ``other_set``: a carta é de um set sem preço carregado neste run → conferir."""
        s = self.settings
        st = stats if stats is not None else self.stats
        st.bump("seen")
        lp_candidate = False
        raw_condition = (listing.condition or "").strip().lower()
        condition_review = kind == KIND_RAW and not listing.graded and raw_condition == "ex-nm"
        if kind == KIND_RAW:
            if listing.graded:
                st.bump("skip_graded_in_raw")
                return None
            if raw_condition not in s.raw_conditions:
                st.bump("skip_condition")
                return None
            if not self._condition_ok(listing, era):
                # LP só segue no funil para buscar a SUA referência (vendas LP); nunca
                # é comparada com o preço NM.
                if condition_review:
                    pass  # sem preço NM/LP: vai para revisão após os filtros básicos
                elif self._is_lp(listing):
                    lp_candidate = True
                else:
                    st.bump("skip_condition")
                    return None
        else:
            if not listing.graded:
                st.bump("skip_raw_in_slab")
                return None
            if not listing.grade:
                st.bump("skip_grade_unparsed")
                return None
            if not self._grade_ok(listing):
                st.bump("skip_grade_out_of_scope")
                return None
        if not self._variant_ok(listing):
            st.bump("skip_language")
            return None
        if not self._price_ok(listing):
            st.bump("skip_price_floor")
            return None
        if not self._price_ceiling_ok(listing):
            st.bump("skip_price_ceiling")
            return None
        hit = match_iconic(listing.raw_name)
        if s.iconic_only and hit is None:
            st.bump("skip_not_iconic")
            return None
        if condition_review:
            st.bump("condition_review")
            self.reporter.add_unpriced(listing, "EX-NM: condição exige revisão; sem referência equivalente")
            return None
        if listing.language != "en":
            # TCGCSV/TCGplayer in this repository is an English reference. Returning a
            # margin here would silently compare different language markets. Preserve
            # the selected listing in discovery output until a same-language sold-comps
            # adapter is available.
            st.bump("foreign_discovery")
            self.reporter.add_unpriced(
                listing,
                f"{language_label(listing.language)}: descoberta sem referência do mesmo idioma",
            )
            return None
        if other_set:
            if listing.offer_id not in self._own_set_urls:
                if listing.offer_id not in self._other_set_urls:
                    st.bump("skip_other_set")
                self._other_set_urls.add(listing.offer_id)
                self.reporter.add_unpriced(listing, "carta de outro set, sem preço carregado neste run: conferir")
            return None
        # `--group all`: a vitrine de outro grupo pode ter listado (ou ainda vai listar) esta mesma oferta.
        self._own_set_urls.add(listing.offer_id)
        if listing.offer_id in self._other_set_urls:
            self._other_set_urls.remove(listing.offer_id)
            self.reporter.unpriced.pop(listing.offer_id, None)
            st["skip_other_set"] -= 1
        deal = match(listing, index, s, context_set_key=ctx)
        if deal is None:
            st.bump("match_failed")
            self.reporter.add_unpriced(listing, "carta/variante sem identificação segura no catálogo")
            return None
        pattern = pattern_issue(listing, deal.product.name)
        if pattern:  # antes de raridade, margem e página: o produto casado não é o da oferta
            st.bump("pattern_mismatch")
            self.reporter.add_unpriced(listing, f"versão diferente da referência ({pattern}): conferir")
            return None
        deal.era = era  # `classify_row` lê a era: o menor anúncio em set antigo é só nota
        if not self._chase_ok(deal.product):
            st.bump("skip_rarity")
            return None
        hit = hit or match_iconic(deal.product.name)
        if s.iconic_only and hit is None:
            st.bump("skip_not_iconic")
            return None
        if hit is not None:
            deal.pokemon, deal.pokemon_rank = hit.name, hit.rank
        if s.grading_mode:
            return self._process_grading(deal, st)
        if kind == KIND_SLAB:
            outcome = self._slab_reference(deal)
            if outcome != "ok":
                self.reporter.add_unpriced(listing, "slab: " + outcome)
                st.bump({"no_reference": "slab_no_reference", "pc_error": "slab_pc_error",
                         "not_saved": "slab_page_not_saved",
                         "malformed": "slab_grade_malformed"}[outcome])
                return None
        elif lp_candidate:
            # Pré-filtro SEGURO (operador): a referência NM do TCGplayer é só um TETO —
            # LP vale menos que NM, então `preço > NM × (1 − desconto mín.)` já elimina
            # sem consultar a fonte. A comparação final usa SÓ a referência LP.
            cap = deal.tcg_reference * (1.0 - s.min_gross_margin)
            if deal.tcg_reference <= 0 or deal.listing.price > cap:
                st.bump("lp_prefilter")
                weak = self._only_if_doubt(deal)
                if weak:
                    weak.review_reasons += ("preço de referência é da NM",)
                return weak
            outcome = self._lp_reference(deal)
            if outcome != "ok":
                self.reporter.add_unpriced(listing, "LP: " + outcome)
                st.bump({"no_reference": "lp_no_reference", "pc_error": "lp_pc_error",
                         "not_saved": "lp_page_not_saved"}[outcome])
                return None
        if deal.margin < s.min_gross_margin:
            st.bump("below_discount")
            return self._only_if_doubt(deal)
        if deal.ref_source == "tcgplayer":
            # Link [referência] da carta solta = página do PriceCharting (mais informativa:
            # vendas eBay, gráfico, PSA 10/9) — só para deals aprovados (1-2 requests cada).
            # O PREÇO continua o TCGplayer market; sem página/erro → link do TCGplayer.
            # Breaker PRÓPRIO: falha do link (cosmético) nunca suspende slabs/LP.
            url, link_failed = None, False
            if self._pc_link_down:
                link_failed = True
                st.bump("pc_link_error")
            else:
                try:
                    url = product_page_url(deal.product.name, deal.product.number,
                                           deal.product.set_name, **self._pc_source(deal))
                except PcPageNotSaved as exc:
                    link_failed = True
                    st.bump("raw_page_not_saved" if s.raw_plausibility else "pc_link_missing")
                    if s.raw_plausibility:
                        self._want_page(deal, exc, check_only=True)
                except PcError as exc:
                    link_failed = True
                    self._pc_link_errors += 1
                    st.bump("pc_link_error")
                    log.warning("PriceCharting (link) falhou (%d seguidas): %s", self._pc_link_errors, exc)
                    if self._pc_link_errors >= self.PC_LINK_MAX_ERRORS:
                        self._pc_link_down = True
                        log.error("PriceCharting (link): %d falhas seguidas — links [referência] "
                                  "das cartas soltas caem no TCGplayer daqui em diante.",
                                  self._pc_link_errors)
                else:
                    self._pc_link_errors = 0
                    if url:
                        deal.ref_url = url
                    else:
                        st.bump("pc_link_missing")
            if s.raw_plausibility:
                if url:
                    self._raw_plausibility(deal, st)
                else:
                    deal.raw_check = "error" if link_failed else "missing"
            else:
                deal.raw_check = "off"
        status, reasons = classify_row(deal.as_row(), trust=s.trust_confidence,
                                       extreme_pct=s.extreme_discount_percent)
        return self._settle(deal, status, reasons, st)

    # --- scan ----------------------------------------------------------------
    @staticmethod
    def misdirected_slugs(slugs: dict) -> dict[str, str]:
        """{set do catálogo: set para onde o caminho dele REALMENTE aponta}. Caso real:
        "Platinum" com o caminho de Arceus — varrer isso compararia as cartas de um set
        com os preços do outro, e o Platinum de verdade nunca seria lido."""
        names = [n for n, i in slugs.items()
                 if is_scannable(i)]
        idx = Scanner._index_of_names(names)
        out = {}
        for name in names:
            real = idx.resolve_set(_deslug(slugs[name]["slug"]))
            if real and real != normalize_set(name):
                out[name] = real
        return out

    def _targets(self, era: str) -> list[tuple[TcgSet, str, str]]:
        slugs = self._load_slug_catalog()
        if not slugs:
            log.error("No COMC slug catalog (comc_scanner/comc_set_slugs.json).")
            return []
        groups = self.client.groups(force=self.settings.tcgcsv_force_refresh)
        all_sets = select_sets(groups, self.settings, era)
        by_norm = {normalize_set(ts.name): ts for ts in all_sets}
        amap = self._alias_map(all_sets)
        targets = []
        misdirected = self.misdirected_slugs(slugs)
        for tcg_name, info in slugs.items():
            if not is_scannable(info):
                continue
            # EXACT name/alias match only (a containment fallback once paired WotC
            # "Base Set" with "SV01: Scarlet & Violet Base Set" — cross-era FP).
            ts = by_norm.get(normalize_set(tcg_name)) or amap.get(normalize_set(tcg_name))
            if ts is None:
                continue
            if tcg_name in misdirected:
                log.error("Set '%s' NÃO varrido: o caminho do catálogo aponta para '%s'. Corrija o "
                          "slug em comc_set_slugs.json e rode validate-slugs.",
                          tcg_name, misdirected[tcg_name])
                self.stats.bump("sets_wrong_path")
                continue
            # O 151 japonês/coreano mora em outro endereço da COMC (`asian_slug`): só entra
            # quando um desses idiomas é pedido; o caminho normal é o da edição inglesa.
            asian = info.get("asian_slug")
            if not asian or self.settings.languages - {"ja", "ko"}:
                targets.append((ts, str(info.get("year", "")), info["slug"]))
                self._paths[(ts.group_id, info["slug"])] = [info["slug"], *info.get("alt_slugs", [])]
            if asian and self.settings.languages & {"ja", "ko"}:
                targets.append((ts, "", asian))
        selected = {t[0].group_id for t in targets}
        missing = [ts.name for ts in all_sets if ts.group_id not in selected]
        # Nome pedido que a fonte de preços não conhece (typo/renomeado): não some calado.
        known = {a for ts in to_sets(groups, self.settings)
                 for a in set_aliases(ts.name) | {normalize_set(ts.abbreviation)}}
        missing += [n for n in self.settings.set_allowlist if normalize_set(n) not in known]
        cov = self.reporter.coverage.setdefault(era, {"selected_sets": [], "without_validated_path": []})
        # Acumula: em `--group all` vários grupos dividem a mesma era.
        for key, names in (("selected_sets", [t[0].name for t in targets]),
                           ("without_validated_path", missing)):
            cov[key].extend(n for n in names if n not in cov[key])
        if missing:
            log.warning("Cobertura parcial do catálogo: %d sets sem caminho COMC validado.", len(missing))
        return targets

    def run_scan(self, era: str, label: str, best: BestDeals | None = None) -> BestDeals:
        """Scan de todos os sets validados da era (respeitando `set_allowlist`), duas
        passadas por set (raw + slabs conforme `scan_raw`/`scan_slabs`). Sem cursor:
        cada run começa do zero e só usa dados do dia."""
        s = self.settings
        best = best or BestDeals(s.top_n)
        index = TcgIndex()
        try:
            targets = self._targets(era)
            self._ensure_index([t[0] for t in targets], index)
        except Exception:
            # Sem fonte de preço não há scan — mas o `_latest` de um run ANTERIOR não pode
            # ficar no lugar e ser entregue como resultado de hoje.
            self.stats.bump("reference_errors")
            self.reporter.flush(best.qualifying(), label, best.low_conf(), stats=self.stats)
            raise
        if not targets:
            log.error("Nenhum set validado intersecta a era '%s' / allowlist.", era)
            self.reporter.flush(best.qualifying(), label, best.low_conf(), stats=self.stats)
            return best
        gate, thr = s.min_match_confidence, s.min_gross_margin
        if s.grading_mode:
            thr = float("-inf")  # sem crivo de desconto: quem decide é a conta da graduação
        deadline = (time.monotonic() + s.max_run_seconds) if s.max_run_seconds else None
        next_flush = time.time() + s.scan_interval_s
        passes = ([(KIND_RAW, False)] if s.scan_raw else []) + \
                 ([(KIND_SLAB, True)] if s.scan_slabs else [])
        log.info("Scan '%s': %d sets (era %s), passadas: %s, idiomas: %s, "
                 "desconto mín. %d%%, Pokémon icônicos: %s.", label, len(targets), era,
                 "+".join(k for k, _ in passes), ",".join(sorted(s.languages)),
                 s.min_discount_percent,
                 "só lista" if s.iconic_only else "todos")
        consecutive_blocked = 0
        try:
            with ComcScraper(s) as scraper:
                for ts, year, slug in targets:
                    ctx = normalize_set(ts.name)
                    set_yielded, set_selected = False, 0
                    failures = self.stats["comc_errors"] + self.stats["sets_wrong_path"]
                    for kind, graded in passes:
                        english_seen = 0  # nome legado: listagens nos idiomas selecionados
                        try:
                            for _page, listings in self._own_pages(scraper, ts, year, slug, graded):
                                set_yielded = True
                                for L in listings:
                                    # Carta de um set que não está carregado neste run ("Base Set
                                    # 2" sem o Base Set 2): nunca herda o preço deste set nem o de
                                    # um irmão carregado. Vai para a lista de conferir.
                                    owner = index.resolve_set(L.set_hint, ctx)
                                    other_set = not self._belongs(
                                        ts.name if owner in (None, ctx) else owner, L.set_hint)
                                    if not other_set and self._variant_ok(L):
                                        english_seen += 1
                                        set_selected += 1
                                    try:
                                        deal = self.process_listing(L, index, ctx, kind, era=ts.era,
                                                                    other_set=other_set)
                                    except Exception:  # noqa: BLE001 — 1 listagem não derruba o run
                                        self.stats.bump("listing_errors")
                                        log.exception("Listagem falhou e foi pulada: %s", L.url)
                                        continue
                                    if deal:
                                        deal.era = ts.era
                                        if not best.add(deal, gate, thr) and not deal.below_cut:
                                            self.stats.bump("dedup_dropped")
                                if time.time() >= next_flush:
                                    self.reporter.flush(best.qualifying(), label,
                                                        best.low_conf(), stats=self.stats)
                                    next_flush += s.scan_interval_s
                                # `--max-selected` (alias legado `--max-english`) conta
                                # apenas listagens nos idiomas escolhidos.
                                if s.max_english_per_set and english_seen >= s.max_english_per_set:
                                    self.stats.bump("sets_capped_max_english")
                                    log.info("Set '%s' (%s): %d listagens nos idiomas selecionados — teto "
                                             "--max-selected atingido.", ts.name, kind, english_seen)
                                    break
                                if self._stop or (deadline and time.monotonic() >= deadline):
                                    log.info("Budget/stop hit at set '%s' (%s).", ts.name, kind)
                                    self.stats.bump("run_stopped_early")
                                    return best
                            if getattr(scraper, "incomplete", None):
                                self.stats.bump("comc_partial_sets" if set_yielded else "comc_errors")
                                log.warning("Set '%s' (%s) INCOMPLETO: %s", ts.name, kind,
                                            scraper.incomplete)
                        except ComcBlockedError:
                            if set_yielded:
                                consecutive_blocked = 0
                                self.stats.bump("comc_partial_sets")
                                log.warning("COMC set '%s' (%s) blocked mid-pagination; "
                                            "kept partial.", ts.name, kind)
                            else:
                                consecutive_blocked += 1
                                self.stats.bump("comc_errors")
                                log.warning("COMC set '%s' blocked (%d in a row).",
                                            ts.name, consecutive_blocked)
                                if consecutive_blocked >= 3:
                                    log.error("Cloudflare blocked %d sets in a row; aborting.",
                                              consecutive_blocked)
                                    self.stats.bump("comc_aborted")
                                    self.aborted = True  # exit ≠ 0: sets restantes não varridos
                                    return best
                    if set_yielded:
                        consecutive_blocked = 0
                        if not set_selected:
                            # Vitrine cheia, nenhuma carta no idioma pedido: quase sempre é o
                            # caminho da edição de OUTRO idioma (caso real: 151 = sv2a japonês).
                            self.stats.bump("sets_other_language_only")
                            log.warning("Set '%s': só cartas em idioma não selecionado — conferir o "
                                        "caminho '%s'.", ts.name, slug)
                    elif failures == self.stats["comc_errors"] + self.stats["sets_wrong_path"]:
                        self.stats.bump("sets_empty")
                        log.warning("Set '%s': nenhuma carta na vitrine — conferir o caminho '%s'.",
                                    ts.name, slug)
                    log.info("Scanned set '%s' via slug '%s'.", ts.name, slug)
                    if self._stop:
                        self.stats.bump("run_stopped_early")
                        break
        except ComcAccessError as exc:
            # Browser fechado / COMC inacessível: o run ABORTA (sets restantes não foram
            # varridos) — contador próprio, distinto do bloqueio Cloudflare por set.
            log.error("Scan '%s' ABORTADO — COMC inacessível: %s", label, exc)
            self.stats.bump("comc_aborted")
            self.aborted = True
        finally:
            # SEMPRE grava o que foi encontrado (inclusive em erro inesperado): o JSON
            # `_latest` nunca fica desatualizado em silêncio.
            self.reporter.flush(best.qualifying(), label, best.low_conf(), stats=self.stats)
            log.info("Scan '%s': %d deals (%d OK, %d a conferir, %d low-confidence, "
                     "%d erros de listagem, %d erros PriceCharting).",
                     label, len(best.qualifying()), self.stats["ok"], self.stats["review"],
                     self.stats["low_confidence"], self.stats["listing_errors"],
                     self.stats["slab_pc_error"])
        return best
