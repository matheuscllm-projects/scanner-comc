"""PriceCharting — vendas concluídas (eBay) como referência de preço.

Usado para SLABS (cartas gradadas: o TCGplayer/tcgcsv só precifica carta solta) e para
carta solta em condição LP (que NUNCA pode ser comparada com o market NM do TCGplayer).

A página pública de cada carta traz (a) a tabela "Full Price Guide" com colunas por
nota (``PSA 10``, ``BGS 10``, ``BGS 10 Black``, ``CGC 10 Pristine``, ``Grade 9``…) e
(b) várias tabelas ``completed-auctions-*`` com as vendas concluídas: data, título do
anúncio e preço. Política do operador (2026-09-02):

- Referência = **mediana de vendas concluídas** da MESMA carta, variante, idioma
  (inglês), certificadora, nota e subcategoria (``comparable_sales``) — ou, para carta
  solta LP, de vendas cujo título diga explicitamente LP (``lp_sales``). O título tem
  que citar UMA só nota e o MESMO conjunto de tokens de variante que a listagem
  (``variant_tokens``: reverse, 1st, shadowless, staff, prerelease, cosmos, error,
  signed, promo, padrão de bola). Nota vizinha ou variante diferente NUNCA é proxy.
- Janelas (``sales_reference``): ≥3 vendas em 180 dias → ``liquidity="ok"``; ≥3 só em
  365 dias → ``"low"`` (referência válida, marcada baixa-liquidez); 1–2 vendas em 365
  dias → ``"thin"`` (só com ``allow_thin``: slabs, que viram MATCH_REVIEW; LP exige ≥3);
  0 → None. A mediana usa as ``SALES_WINDOW`` vendas mais recentes da janela.
- As colunas do PriceCharting (mesmo "PSA 10" exata) e os buckets genéricos ("Grade 9")
  NUNCA geram referência. A coluna exata da nota, quando existe, viaja em
  ``SalesRef.column_price`` só como informação (sanidade coluna÷vendas na entrega).

Scrape leve com urllib (padrão validado no eBay scanner 2026-06-09 e no CardTrader
``pricecharting_ref.py`` 2026-08-28; HTTP 200 sem bloqueio, verificado de novo em
2026-09-02). Cache em disco **do dia** (``.cache/pc/<AAAA-MM-DD>``): o operador exige
dados só de hoje — o cache existe para não repetir a mesma carta dentro de um run,
nunca para reaproveitar ontem.

Invariantes: NUNCA inventa preço (busca que não casa nome+número+set → None; 0 vendas
comparáveis → None mesmo que a coluna exista); rede, bloqueio ou página sem tabela
nenhuma → ``PcError`` (o pipeline conta como ERRO da fonte, distinto de "sem venda");
guarda de set bidirecional (o console do PC tem que ser exatamente o set — nada de
tiragem japonesa/coreana).
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import gzip
import html as html_mod
import json
import logging
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .grading import pc_price_key
from .normalize import NON_HOLO_RE
from .pokemon_names import POKEMON_NAMES, TRAINER_NAMES
from .saved_pages import PageNotSaved, SavedPages

BASE_URL = "https://www.pricecharting.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip",
}
REQUEST_GAP_SECONDS = 2.0  # educação com o site

# Tabela "Full Price Guide" (#full-prices): rótulo → chave normalizada.
FULL_TABLE_GRADE_BY_LABEL = {
    "Ungraded": "RAW",
    "Grade 7": "GRADE 7",
    "Grade 8": "GRADE 8",
    "Grade 9": "GRADE 9",      # bucket genérico (todas as certificadoras) — nunca referência
    "Grade 9.5": "GRADE 9.5",  # idem
    "PSA 10": "PSA 10",
    "BGS 10": "BGS 10",
    "CGC 10": "CGC 10",
    "SGC 10": "SGC 10",
    "TAG 10": "TAG 10",
    "ACE 10": "ACE 10",
    "BGS 10 Black": "BGS 10 BLACK",
    "CGC 10 Pristine": "CGC 10 PRISTINE",
}
# Tabela principal (#price_data) usa ids herdados de videogame:
MAIN_TABLE_GRADE_BY_ID = {
    "used_price": "RAW",
    "complete_price": "GRADE 7",
    "new_price": "GRADE 8",
    "graded_price": "GRADE 9",
    "box_only_price": "GRADE 9.5",
    "manual_only_price": "PSA 10",
}

MIN_COMPARABLE_SALES = 3               # referência válida só com ≥3 vendas comparáveis
SALES_WINDOW = 10                      # mediana das 10 mais recentes (anti-outlier)
SALES_MAX_AGE_DAYS = 180               # janela "ok"
SALES_LOW_LIQUIDITY_MAX_AGE_DAYS = 365  # janela "low" (≥3) / "thin" (1–2)
MIN_PAGE_BYTES = 2000      # corpo menor = página de bloqueio/erro, não cachear
_BLOCK_TITLE_RE = re.compile(
    r"<title>[^<]*(Just a moment|Attention Required|Access denied|Rate limit)", re.I)

log = logging.getLogger("comc_scanner.pricecharting")


class PcError(RuntimeError):
    """Fonte PriceCharting FALHOU (rede, bloqueio, layout) — distinto de 'sem venda'."""


class PcPageNotSaved(PcError):
    """Modo ``--paginas-salvas``: falta a página desta carta na pasta (ou o arquivo não serve).
    Não é bloqueio do site nem "carta sem venda", e nunca suspende as outras cartas."""

    def __init__(self, url: str, why: str, key: str = ""):
        super().__init__(f"página do PriceCharting {why}: {url}")
        self.url, self.why = url, why   # endereço para a PESSOA abrir (busca ou página da carta)
        self.key = key or url           # identidade da página pedida (carta + versão)


_last_request_at = [0.0]
_CODE_PREFIX = re.compile(r"^[A-Za-z0-9]{2,6}:\s*")
# Palavras de variante toleradas no SLUG da busca (não confundir com ``variant_tokens``).
_VARIANT_TOKENS = {"holo", "reverse", "1st", "edition", "shadowless", "unlimited", "promo"}


@dataclass(frozen=True, slots=True)
class SalesRef:
    """Referência = mediana de vendas concluídas comparáveis (slab por nota exata, ou LP)."""
    price: float          # mediana (US$) das SALES_WINDOW vendas mais recentes da janela
    n_sales: int          # vendas comparáveis dentro da janela usada (não só as da mediana)
    window_days: int      # 180 | 365
    liquidity: str        # "ok" (≥3 em 180 d) | "low" (≥3 só em 365 d) | "thin" (1–2 em 365 d)
    url: str              # página da carta no PriceCharting (link de referência)
    label: str            # "vendas PSA 9 (n=5, 2026-03..2026-08)" · "vendas LP (n=4, 2026-05..2026-08)"
    column_price: float | None = None  # coluna EXATA da nota — só informação (slabs)


GradedRef = SalesRef  # compatibilidade com o nome antigo


# --- rede + cache do dia ------------------------------------------------------

def today_stamp() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def today_cache_dir(base: Path | str) -> Path:
    return Path(base) / today_stamp()


def fetch_page(url: str, cache_dir: str | None = None) -> str:
    """Baixa uma página com cache em disco (só válido dentro do mesmo dia UTC)."""
    cdir = today_cache_dir(cache_dir or os.path.join(".cache", "pc"))
    cdir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", url.lower())[-120:]
    cache_path = cdir / f"{slug}.html"
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8")

    wait = REQUEST_GAP_SECONDS - (time.time() - _last_request_at[0])
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
    except (urllib.error.URLError, OSError, gzip.BadGzipFile) as exc:
        raise PcError(f"PriceCharting indisponível ({exc}) em {url}") from exc
    finally:
        _last_request_at[0] = time.time()  # também em falha: não martelar no retry
    body = data.decode("utf-8", errors="replace")
    # Nunca cachear página de bloqueio/erro/vazia: seria re-servida o dia inteiro.
    if len(body) < MIN_PAGE_BYTES or _BLOCK_TITLE_RE.search(body):
        raise PcError(f"PriceCharting devolveu página de bloqueio/vazia ({len(body)} B) em {url}")
    tmp = cache_path.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, cache_path)
    return body


# --- parsers puros -------------------------------------------------------------

def _money(text: str) -> float | None:
    text = text.replace(",", "").replace("$", "").strip()
    if not text or text.upper() == "N/A":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_grade_prices(body: str) -> dict[str, float]:
    """Preço por coluna da página de uma carta ({"PSA 10": 125.65, ...}) — só informação."""
    prices: dict[str, float] = {}
    m = re.search(r'id="full-prices">.*?<table>(.*?)</table>', body, re.S)
    if m:
        rows = re.findall(
            r"<tr>\s*<td>\s*([^<]+?)\s*</td>\s*<td[^>]*>\s*(?:<span[^>]*>)?\s*"
            r"\$?([\d,]+\.\d{2}|N/A)", m.group(1))
        for label, price_text in rows:
            grade = FULL_TABLE_GRADE_BY_LABEL.get(label.strip())
            price = _money(price_text)
            if grade and price is not None:
                prices[grade] = price
    m = re.search(r'<table[^>]*id="price_data".*?</table>', body, re.S)
    if m:
        table = m.group(0)
        for cell_id, grade in MAIN_TABLE_GRADE_BY_ID.items():
            cm = re.search(r'id="%s".{0,300}?\$([\d,]+\.\d{2})' % cell_id, table, re.S)
            if cm:
                price = _money(cm.group(1))
                if price is not None:
                    prices.setdefault(grade, price)
    return prices


# --- censo de população + volume de vendas (modo grading) -----------------------
# A página de produto embute o censo de população graduada como objeto JS, notas
# 1..10, PSA e CGC (formato provado no pokemon-longterm-outlook, sonda de 2026-09-21,
# e conferido de novo em 2026-11-16):
#   VGPC.pop_data = {"cgc":[0,0,0,2,8,15,61,614,513,70],"psa":[1,0,2,4,20,56,243,1257,2837,754]};
# O censo do PriceCharting é MENSAL e pode atrasar em set recente.
_POP_DATA_RE = re.compile(r"VGPC\.pop_data\s*=\s*(\{.*?\})\s*;", re.S)
_VOLUME_RE = re.compile(r"([\d,]+)\s+sales?\s+per\s+(day|week|month|year)")
# Ordem das colunas da tabela principal (#price_data): a célula de volume
# ("N sales per week") da PSA 10 é a 6ª (índice 5).
_MAIN_TABLE_ORDER = ("used_price", "complete_price", "new_price", "graded_price",
                     "box_only_price", "manual_only_price")
PSA10_VOLUME_INDEX = _MAIN_TABLE_ORDER.index("manual_only_price")


def parse_pop_report(body: str) -> dict[str, list[int]] | None:
    """{'psa': [n1..n10], 'cgc': [n1..n10]} do censo embutido, ou None.

    Listas SEMPRE com 10 posições (nota 1 → índice 0, nota 10 → índice 9). Página sem
    o objeto, ou com objeto malformado, devolve None — nunca zeros inventados."""
    m = _POP_DATA_RE.search(body or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    out: dict[str, list[int]] = {}
    for key in ("psa", "cgc"):
        v = data.get(key) if isinstance(data, dict) else None
        if (not isinstance(v, list) or len(v) != 10
                or not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in v)):
            return None
        out[key] = list(v)
    return out


def parse_psa10_sales_per_month(body: str) -> float | None:
    """Vendas/mês da PSA 10, normalizadas a partir de "N sales per day|week|month|year".

    O PriceCharting escreve o volume nas células da tabela principal na MESMA ordem das
    colunas de preço; a da PSA 10 é a de índice ``PSA10_VOLUME_INDEX``. Sem a tabela, ou
    com menos células de volume que isso, devolve None (nunca chuta liquidez)."""
    m = re.search(r'<table[^>]*id="price_data".*?</table>', body or "", re.S)
    if not m:
        return None
    volumes: list[float] = []
    for cell in re.findall(r"<td[^>]*>(.*?)</td>", m.group(0), re.S):
        text = " ".join(html_mod.unescape(re.sub(r"<[^>]+>", " ", cell)).split())
        vm = _VOLUME_RE.search(text)
        if vm:
            n = float(vm.group(1).replace(",", ""))
            volumes.append(round({"day": n * 30, "week": n * 4.33,
                                  "month": n, "year": n / 12}[vm.group(2)], 1))
    if len(volumes) <= PSA10_VOLUME_INDEX:
        return None
    return volumes[PSA10_VOLUME_INDEX]


_SALES_DIV_RE = re.compile(r'<div class="(completed-auctions-[^"]+)"')
_SALE_ROW_RE = re.compile(r'<tr id="([a-z]+)-(\d+)">(.*?)</tr>', re.S)
_SALE_DATE_RE = re.compile(r'<td class="date">(\d{4}-\d{2}-\d{2})</td>')
_SALE_PRICE_RE = re.compile(r'class="js-price"[^>]*>\s*\$([\d,]+\.\d{2})')
_SALE_TITLE_CELL_RE = re.compile(r'<td class="title">(.*?)</td>', re.S)
# Boilerplate do "Time Warp" (foto da venda, paga) que a célula de imagem injeta na
# linha, e o marcador da fonte ("[eBay]") que já vai em ``source``.
_TITLE_NOISE_RE = re.compile(
    r"Time Warp shows photos of completed sales\..*?to see photos\.\s*(?:OK\b)?"
    r"|\[(?:eBay|TCGPlayer)\]", re.I | re.S)


def _sale_title(row: str) -> str:
    """Título do anúncio: célula ``title`` (ou a linha inteira, em páginas sem ela), sem
    tags, sem o boilerplate "Time Warp … to see photos. OK" e sem o marcador [eBay]."""
    m = _SALE_TITLE_CELL_RE.search(row)
    text = html_mod.unescape(re.sub(r"<[^>]+>", " ", m.group(1) if m else row))
    text = _TITLE_NOISE_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_sales(body: str) -> list[dict]:
    """Vendas concluídas de TODAS as tabelas ``completed-auctions-*`` da página (used,
    cib, new, graded, box-only, manual-only, grade-*, e as combinadas), como
    ``{date, price, title, bucket, source, sale_id}``, deduplicadas por (source, sale_id):
    o ``<tr id="ebay-12345">`` traz o id e as tabelas combinadas repetem linhas. O título
    do anúncio é o que identifica condição/certificadora/nota ("LP", "PSA 9 MINT")."""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    starts = list(_SALES_DIV_RE.finditer(body))
    for i, div in enumerate(starts):
        # Janela = até o fim da PRÓPRIA tabela (ou o próximo bloco de vendas, o que vier
        # antes): linhas <tr id="ebay-N"> de outros widgets da página nunca entram.
        nxt = starts[i + 1].start() if i + 1 < len(starts) else len(body)
        close = body.find("</table>", div.end())
        end = min(nxt, close if close != -1 else nxt)
        for source, sale_id, row in _SALE_ROW_RE.findall(body, div.end(), end):
            key = (source, sale_id)
            if key in seen:
                continue
            d = _SALE_DATE_RE.search(row)
            p = _SALE_PRICE_RE.search(row)
            if not d or not p:
                continue
            price = _money(p.group(1))
            if price is None:
                continue
            seen.add(key)
            out.append({"date": d.group(1), "price": price, "title": _sale_title(row),
                        "bucket": div.group(1), "source": source, "sale_id": sale_id})
    return out


parse_graded_sales = parse_sales  # compatibilidade com o nome antigo


# --- filtros de comparabilidade ------------------------------------------------

# Padrão especial ("Eevee (Master Ball Pattern)", "(Energy Symbol Pattern)", COMC "Master Ball
# Mirror Foil"): outro produto, com outro preço. O nome da bola basta, com ou sem "pattern";
# "Master Ball"/"Nest Ball" também são cartas Trainer, então quem chama informa o nome da carta.
_BALL_NAMES = {f"{b} ball": b for b in (
    "master", "ultra", "great", "friend", "love", "quick", "dusk", "heavy", "level", "lure",
    "moon", "fast", "premier", "luxury", "timer", "repeat", "nest", "net", "dive", "heal", "beast",
    "safari", "dream", "sport", "park", "cherish", "dual", "gs")}
_BALL_NAMES.update({f"{t} ball": rf"(?:team\s+)?{t}" for t in ("aqua", "magma")})
_BALL_NAMES["poke ball"] = r"pok(?:e\u0301?|é)"
_PATTERN_NAMES: dict[str, re.Pattern[str]] = {
    **{token: re.compile(rf"\b{name}[\s-]*ball\b", re.I) for token, name in _BALL_NAMES.items()},
    "energy symbol": re.compile(r"\benergy[\s-]+symbols?\b", re.I),
    # "Team Rocket" sozinho é nome de set e de dono de carta: só vale com pattern/mirror.
    "team rocket": re.compile(r"\brocket(?:'?s)?[\s-]+(?:pattern|mirror)\b", re.I),
}


# Dono da bola no nome da Trainer: "Rocket's", "Team Rocket's", "Hisuian".
_BALL_OWNER = r"(?:(?:team\s+)?[\w.]+(?:\s+[\w.]+)?['’]s\s+|team\s+\w+\s+|hisuian\s+)?"
_PATTERN_TAIL = r"(?:[\s-]+(?:mirror|foil|holo|reverse|pattern)\b)*"
# Bola fora da lista. "Ball Guy" e "Maxie's Hidden Ball Trick" são Trainer e "Ball Lightning" não é bola.
_OTHER_BALL_RE = re.compile(rf"(?:([^\W\d_]+)[\s-]+)?\bball\b(?![\s-]+(?:guy|lightning|trick)\b){_PATTERN_TAIL}", re.I)
_NOT_A_BALL_NAME = frozenset(
    "a an the and with of japanese english korean chinese german french italian spanish portuguese holo holofoil foil "
    "reverse mirror pattern common uncommon rare secret promo card pokemon base stamp stamped edition".split())
# O que vem antes do nome num título de carta ou de venda sem ser o nome de outra carta.
_TITLE_WORDS = _NOT_A_BALL_NAME | frozenset(
    "special art illustration full alternate hyper ultra double shiny gold ace spec item trainer tcg psa bgs cgc sgc tag "
    "gem mint nm lp graded slab sv swsh sm xy bw scarlet violet sword shield sun moon black white".split())
# Bola fora da lista escrita numa palavra só ("Gigatonball").
_GLUED_BALL_RE = re.compile(rf"\b([^\W\d_]{{3,}})ball\b{_PATTERN_TAIL}", re.I)


# Título de venda: a bola de outro dono ("Rockets Master Ball") e o Pokémon de duas palavras também são outra carta.
_BALL_OWNERS = frozenset({"team", "rocket", "rockets", "hisuian"})
_OTHER_CARD_RE = re.compile(
    r"\b(?:ho[\s-]*oh|chi[\s-]*yu|wo[\s-]*chien|chien[\s-]*pao|ting[\s-]*lu|mr\.?\s*rime|tapu|type:?\s*null|great\s+tusk|scream\s+tail"
    r"|brute\s+bonnet|flutter\s+mane|slither\s+wing|sandy\s+shocks|roaring\s+moon|walking\s+wake|gouging\s+fire|raging\s+bolt"
    r"|iron\s+(?:treads|moth|hands|jugulis|thorns|bundle|valiant|leaves|boulder|crown))\b", re.I)


# Nomes de treinador que são palavra comum: só valem como dono quando abrem o título ("Red Master Ball PSA 10", "2024 Pokemon Red…").
_COMMON_OWNER_RE = re.compile(r"\W*(?:(?:(?:19|20)\d\d|pok[eé]mon|tcg|cards?)\W+)*(red|blue|green|n|may|will|rose|rosa|clay|opal|grant|hop|lance|mars|spark|mary)\b", re.I)


def _plain(text: str) -> str:
    """O texto sem acento: "Pokémon" = "Pokemon"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))


def _own_balls(card_name) -> list[re.Pattern[str]]:
    """Bola que é o nome INTEIRO da carta Trainer ("Nest Ball", "Rocket's Master Ball"); em
    "Eevee Master Ball" ela é o padrão. Colada em pattern/mirror/foil também é o padrão."""
    name = re.sub(r"\s+", " ", re.sub(r"\[.*?\]", " ", clean_card_name(card_name))).strip()
    balls = [rx.pattern for tok, rx in _PATTERN_NAMES.items()
             if tok in _BALL_NAMES and re.fullmatch(_BALL_OWNER + rx.pattern, name, re.I)]
    if not balls and (other := re.fullmatch(_BALL_OWNER + r"((?:team\s+)?[^\W\d_]+)[\s-]+ball", name, re.I)):
        balls = [rf"\b{other[1]}[\s-]*ball\b"]                # "Light Ball", "Team Plasma Ball": carta fora da lista
    return [re.compile(rf"{rx}(?![\s-]+(?:pattern|mirror|foil)\b)", re.I) for rx in balls]


def other_card_ball(offer_name: str, card_name, set_name: str | None = None) -> bool:
    """O texto traz o nome de OUTRA carta junto da bola que dá nome à Trainer: "Eevee Master Ball", "Eevee - Master
    Ball" ou "Master Ball Eevee" × "Master Ball". Na oferta, qualquer palavra a mais conta. ``set_name`` = o texto é um
    título de venda desse set: o vendedor escreve de tudo ("GEM MT", "Low Pop"), então só conta nome de carta."""
    def words(text: str) -> set[str]:
        return set(re.findall(r"[^\W\d_]+", re.sub(r"['’]", "", _plain(text)).lower()))
    for rx in _own_balls(card_name):
        ball = rx.search(offer_name or "")
        if ball:
            rest = _split_patterns(offer_name[:ball.start()] + " | " + offer_name[ball.end():])[1]
            own = words(clean_card_name(card_name))
            if set_name is None:                                # qualificador entre parênteses é conferido à parte
                rest = strip_known_variants(RARITY_RE.sub(" ", re.sub(r"[(\[].*?[)\]]", " ", rest)))
                return bool(words(rest) - own - _TITLE_WORDS)
            extra = words(rest) - own                           # na venda, "Master Ball (Eevee)" é outra carta
            before = offer_name[:ball.start()]
            owner = re.search(r"\w+['’]s\s*$", before) or _COMMON_OWNER_RE.match(before)     # "Misty's", "Red Master Ball"
            return bool((extra - words(set_name)) & (POKEMON_NAMES | TRAINER_NAMES | _BALL_OWNERS)
                        or _OTHER_CARD_RE.search(rest) or (owner and words(owner[owner.lastindex or 0]) & extra))
    return False


def _split_patterns(text: str, card_name="") -> tuple[frozenset[str], str]:
    """(padrões citados, texto sem eles). Ver ``pattern_tokens``."""
    text = text or ""
    for rx in _own_balls(card_name):
        text = rx.sub(" ", text, count=1)
    found = set()
    for tok, rx in _PATTERN_NAMES.items():
        text, n = re.subn(rx.pattern + _PATTERN_TAIL, " | ", text, flags=re.I)
        if n:
            found.add(tok)
    unnamed = _NOT_A_BALL_NAME | set(re.findall(r"[^\W\d_]+", clean_card_name(card_name).lower()))

    def other(m: re.Match[str]) -> str:
        word = (m.group(1) or "").lower()
        if word and word not in unnamed:
            found.add(f"{word} ball")
            return " | "
        found.add("pattern")
        return f" {m.group(1) or ''} | "

    text = _GLUED_BALL_RE.sub(other, _OTHER_BALL_RE.sub(other, text))
    text, n = re.subn(r"\bpattern\b", " ", text, flags=re.I)
    if n:
        found.add("pattern")
    return frozenset(found), text


def pattern_tokens(text: str, card_name="") -> frozenset[str]:
    """Padrões especiais citados no texto ("master ball", "energy symbol"…), sem contar UMA vez a
    bola que é o próprio nome da carta: em "Nest Ball 123/131 Poke Ball" só a Poke Ball é padrão.
    Bola fora da lista vira "<palavra> ball". O token "pattern" quer dizer padrão que não dá para
    identificar: não pode ser tratado como igual a nenhum outro, nem a outro "pattern"."""
    return _split_patterns(text, card_name)[0]


def strip_known_variants(text: str) -> str:
    """O texto sem os padrões especiais e sem as variantes de ``variant_tokens``."""
    text = _split_patterns(text)[1]
    for _, rx in _VARIANT_PATTERNS:
        text = rx.sub(" ", text)
    return text.replace("|", " ")


_VARIANT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("reverse", re.compile(r"\breverse\b", re.I)),
    ("1st", re.compile(r"\b1st\b|\bfirst[\s-]+ed(?:ition)?\b", re.I)),
    ("shadowless", re.compile(r"(?<!non-)(?<!non )\bshadowless\b", re.I)),
    ("staff", re.compile(r"\bstaff\b", re.I)),
    ("prerelease", re.compile(r"\bpre[\s-]?release\b", re.I)),
    ("cosmos", re.compile(r"\bcosmos\b", re.I)),
    ("error", re.compile(r"\b(?:error|err|misprint(?:ed)?)\b", re.I)),
    ("signed", re.compile(r"\b(?:signed|autograph(?:ed|s)?)\b", re.I)),
    ("promo", re.compile(r"\bpromos?\b", re.I)),  # "Black Star Promos" (set) = "Promo" (título)
    # Produtos NÃO comparáveis com a carta normal (ruído real: "2021 Celebrations Metal
    # UPC PSA 8" na página do Charizard 4/102): reimpressão Classic Collection/Celebrations,
    # cartas de metal, jumbo/oversized e custom/replica/proxy/reprint/fake.
    ("metal", re.compile(r"\bmetal\b", re.I)),
    ("classic", re.compile(r"\b(?:classic\s+collection|celebrations|classic)\b", re.I)),
    ("jumbo", re.compile(r"\b(?:jumbo|oversized?)\b", re.I)),
    ("custom", re.compile(r"\b(?:custom|replica|proxy|reprints?|fake)\b", re.I)),
)


# Raridade e arte por extenso dizem QUAL é a carta, não outra impressão; o carimbo ao lado continua contando.
RARITY_RE = re.compile(
    r"\b(?:(?:special|illustration|ultra|super|hyper|mega|attack|double|secret|shiny|radiant|ace spec|holo|art|amazing|rainbow|gold)\s+)*rare\b"
    r"|\b(?:full|special|alternate|alt)\s+art\b|\btrainer gallery\b|\b(?:un)?common\b", re.I)
# Impressão que muda o preço e não tem token em ``variant_tokens``.
_PRINT_RE = {tok: re.compile(rf"\b(?<!no )(?<!non )(?<!non-){rx}\b", re.I) for tok, rx in (
    ("stamped", r"stamp(?:ed)?"), ("Pokemon League", r"(?:pokemon )?league"), ("championship", "championships?"), ("winner", "winner"),
    ("Pokemon Center", "pokemon center"), ("Prize Pack", r"prize\W*pack"), ("snowflake", r"snow\W*flake"), ("cracked ice", r"crack(?:ed)?\W*ice"),
    ("red cheeks", "red cheeks"), ("Toys R Us", r"toys?\W*r\W*us"),
    ("4th print", r"(?:4th|fourth)\W+(?:4th\W+)?print(?:ing)?"), ("sketch", "sketch(?:ed)?"),
    ("printing error", r"mis\W?cuts?|mis\W?prints?|crimp(?:ed)?|ink\W+(?:error|smear)|double\W+print(?:ed)?|holo\W+bleed"),
    ("confetti", "confetti"), ("galaxy holo", r"galaxy\W+(?:holo(?:foil)?|foil)"), ("gold border", r"gold\W*border(?:ed)?"),
    ("altered", "altered"), ("off center", r"off\W*cent(?:er|re)(?:ed)?"), ("Build A Bear", r"build\W*a\W*bear"),
    ("McDonald's", r"mc\W?donald\W?s?"), ("GameStop", r"game\W?stop"),
    ("textured", "textured?"), ("glossy", "gloss(?:y)?"), ("sparkle", "sparkles?"), ("black dot", r"black\W+dot"),
    ("Deck Exclusive", r"(?:theme\W+)?deck\W+exclusive"), ("EB Games", r"eb\W?games?"), ("E3", r"(?<![\w/#-])e3(?![\w/-])"))}
# Só na leitura das VENDAS: na oferta, "Mirror" e "Non-Holo" têm motivo próprio (``matcher._version_doubts``).
_SALE_ONLY_RE = {"mirror": re.compile(r"\bmirror\b", re.I), "non-holo": NON_HOLO_RE}


def print_tokens(text: str) -> set[str]:
    """Carimbo, liga, campeonato… citados. "Staff Stamp" = "(Staff)": o token de staff/prerelease já o confere."""
    found = {t for t, rx in _PRINT_RE.items() if rx.search(_plain(text))}
    return found - {"stamped"} if variant_tokens(text) & {"staff", "prerelease"} else found


def beyond_name(text: str, card_name) -> str:
    """O texto sem acento e sem o nome da carta: em "Unfair Stamp" e "Pokemon League Headquarters", "Stamp" e "League" são o nome."""
    text, words = _plain(text), re.findall(r"\w+", _plain(clean_card_name(card_name)))
    return re.sub(r"\b" + r"\W+".join(words) + r"\b", " | ", text, flags=re.I) if words else text


def extra_prints(text: str, card_name, set_name="") -> set[str]:
    """O leitor de impressões de qualquer texto (oferta ou venda): as que ele cita e o produto não tem."""
    product = f"{beyond_name(str(card_name), card_name)} {set_name}"
    extra = print_tokens(beyond_name(text, card_name)) - print_tokens(product)
    return extra - {"stamped"} if variant_tokens(product) & {"staff", "prerelease"} else extra


def _other_finish(title: str, card_name, plain: bool = False) -> bool:
    text, product = beyond_name(title, card_name), beyond_name(str(card_name), card_name)
    return any(rx.search(text) and not rx.search(product) for t, rx in _SALE_ONLY_RE.items() if not (plain and t == "non-holo"))


def spelled_out(text: str) -> str:
    """O texto com cada padrão especial numa grafia só: "Masterball" vira "master ball"."""
    found, rest = _split_patterns(text)
    return " ".join([rest, *sorted(found)])


def variant_tokens(text: str) -> frozenset[str]:
    """Tokens de variante presentes no texto (palavras inteiras, sem diferenciar
    maiúsculas): "reverse" (reverse holo/foil), "1st" (1st/first edition), "shadowless"
    ("non-shadowless" = unlimited, não conta), "staff", "prerelease" (pre-release),
    "cosmos", "error" (error/err/misprint), "signed" (signed/autograph), "promo",
    e os NÃO comparáveis "metal", "classic" (Classic Collection/Celebrations), "jumbo",
    "custom" (custom/replica/proxy/reprint/fake). O padrão especial (bola, Energy
    Symbol) fica em ``pattern_tokens``, que precisa do nome da carta.
    Uma venda só é comparável quando o conjunto do seu título é IGUAL ao da listagem:
    venda sem token só casa listagem sem token, e vice-versa."""
    text = text or ""
    return frozenset(tok for tok, rx in _VARIANT_PATTERNS if rx.search(text))


_LANG_NOISE = re.compile(
    r"\b(japanese|japan|jpn?|jap|korean|korea|kor|kr|chinese|china|chn|cn|german|french|italian"
    r"|spanish|portuguese|thai|indonesian|dutch|russian|polish)\b",
    re.I,
)
# Venda que NÃO é uma carta única (lote, bundle, playset, booster/pack, selado,
# coleção, "escolha", "set of", x10) nunca é comparável — casos reais: "Expansion
# Pack #103 Charizard BGS 9.5" e o trio "Charizard Venusaur Blastoise LP" entravam
# nas medianas e as derrubavam. "pack fresh" é CONDIÇÃO, não produto.
# Adaptação COMC: "Collection" é NOME DE SET em 4 sets do catálogo (Legendary
# Collection; Generations / Legendary Treasures: Radiant Collection; Celebrations:
# Classic Collection). Com "collection" cru, TODA venda desses sets era descartada e
# eles ficavam sem referência nenhuma — daí os lookbehinds.
_NOISE_SALE_RE = re.compile(
    r"\b(lots?|bundle|playset|booster|sealed|choose|pick|set\s+of"
    r"|x\s*\d{2,}|\d{2,}\s*x)\b"
    r"|(?<!legendary )(?<!radiant )(?<!classic )\bcollections?\b"
    r"|\bpacks?\b(?![\s-]*fresh)", re.I)
# Qualquer menção "<certificadora> <nota>" no título — usada para exigir que o
# anúncio cite UMA só nota (título "PSA 9 … comps PSA 10" não entra em nenhuma cesta).
# GMA/HGA/AGS/KSA/RCG/CSG entraram no backport do eBay (2026-09-03): sem elas um
# slab dessas certificadoras passava por carta solta em `lp_sales`, e um título que
# cita duas notas ("PSA 10 vs GMA 10") parecia citar só uma.
_ANY_GRADE_RE = re.compile(
    r"\b(PSA|BGS|BECKETT|CGC|SGC|TAG|ACE|MNT|GMA|HGA|AGS|KSA|RCG|CSG)"
    r"\s*-?\s*(10|[1-9](?:\.5)?)(?![\d.])", re.I)
_GRADER_CANON = {"BECKETT": "BGS"}
_CGC_PRISTINE_RE = re.compile(r"\bCGC\s*-?\s*10\s*Pristine\b|\bPristine\s+CGC\s*-?\s*10\b", re.I)
# "CGC 10 PT" (visto na página real do Charizard ex 151): Pristine ou Portuguese? Não dá
# para dizer, então não entra na cesta Pristine nem na Gem Mint.
_CGC_10_PT_RE = re.compile(r"\bCGC\s*-?\s*10\s*PT\b", re.I)


# Etiqueta preta da BGS num TÍTULO de venda: só "Black Label" ou "black" colado em
# "BGS 10" (antes ou depois). "Black Kyurem BGS 10" tem "black" no NOME da carta —
# não é Black Label (achado do review da PR A).
# "BGS 10 Black" só conta quando "black" ENCERRA a menção (fim do título ou
# pontuação): "BGS 10 Black Kyurem EX" (nota antes do nome) não é Black Label
# (review PR A do scanner eBay, 2026-09-03 — a regex original só protegia a ordem
# inversa, "Black Kyurem EX BGS 10").
_BLACK_LABEL_SALE_RE = re.compile(
    r"\bblack[\s-]*label\b"
    r"|\bBGS\s*-?\s*10\s+black\b(?!\s+[A-Za-z0-9])"
    r"|\bblack\s+BGS\s*-?\s*10\b", re.I)


# "BGS 10 Black <mais texto>" é AMBÍGUO: o texto seguinte tanto pode ser o NOME da
# carta ("BGS 10 Black Kyurem EX") quanto o resto do título de uma Black Label de
# verdade escrita sem a palavra "Label" ("BGS 10 Black Base Set 4/102"). Aqui não
# existe o nome da carta para desempatar, e o erro tem direção perigosa: deixar passar
# joga preço de etiqueta preta (5-10x) na cesta do BGS 10 comum e INFLA a referência.
# Ambíguo não entra em cesta NENHUMA — mesma política do título que cita duas notas
# (achado do code review 2026-09-04; ainda não portado de volta para o eBay).
_AMBIGUOUS_BLACK_SALE_RE = re.compile(r"\bBGS\s*-?\s*10\s+black\s+[A-Za-z0-9]", re.I)


def _is_black_label_sale(title: str) -> bool:
    return _BLACK_LABEL_SALE_RE.search(title or "") is not None


def _is_ambiguous_black_sale(title: str) -> bool:
    """True quando não dá para dizer se "black" é etiqueta preta ou nome da carta."""
    t = title or ""
    return (_AMBIGUOUS_BLACK_SALE_RE.search(t) is not None
            and _BLACK_LABEL_SALE_RE.search(t) is None)


def _grade_mentions(title: str) -> set[tuple[str, float]]:
    return {(_GRADER_CANON.get(g.upper(), g.upper()), float(v))
            for g, v in _ANY_GRADE_RE.findall(title)}


def comparable_sales(sales: list[dict], grader: str, value: float, qualifier: str = "",
                     variants: frozenset[str] = frozenset()) -> list[dict]:
    """Só vendas cujo título nomeia a MESMA certificadora e nota — e SÓ ela —, em inglês,
    com preço > 0, na MESMA subcategoria e com o MESMO conjunto de tokens de variante.
    'PSA 9' não casa 'PSA 9.5' nem 'BGS 9'; CGC 10 exige 'Pristine' logo após a nota
    quando qualifier=PRISTINE (e a ausência dele para GEM); BGS 10 exige "black" no
    título quando qualifier=BLACK (e a ausência dele para o BGS 10 comum/dourado);
    "1st Edition" no título não casa listagem sem token, e vice-versa."""
    grader = grader.upper()
    wanted = {(grader, float(value))}
    variants = frozenset(variants)
    out = []
    for s in sales:
        t = s["title"]
        if s.get("price", 0) <= 0 or _LANG_NOISE.search(t) or _NOISE_SALE_RE.search(t):
            continue
        if _grade_mentions(t) != wanted:
            continue  # nenhuma menção, outra nota, ou mais de uma nota citada
        if grader == "CGC" and value == 10.0:
            pristine = _CGC_PRISTINE_RE.search(t) is not None
            if qualifier == "PRISTINE" and not pristine:
                continue
            if _CGC_10_PT_RE.search(t):
                continue
            if qualifier == "GEM" and pristine:
                continue
        if grader == "BGS" and value == 10.0:
            if _is_ambiguous_black_sale(t):
                continue  # não dá para dizer se é etiqueta preta: não serve a cesta nenhuma
            if (qualifier == "BLACK") != _is_black_label_sale(t):
                continue
        if variant_tokens(t) != variants:
            continue
        out.append(s)
    return out


_LP_RE = re.compile(r"\bLP\b|\blightly[\s-]+played\b", re.I)
_LIGHTLY_PLAYED_RE = re.compile(r"\blightly[\s-]+played\b", re.I)
_OTHER_CONDITION_RE = re.compile(
    r"\bnear[\s-]*mint\b|\bNM\b|\bmoderately\b|\bMP\b|\bheavily\b|\bHP\b"
    r"|\bdamaged\b|\bDMG\b|\bplayed\b", re.I)
_BARE_GRADER_RE = re.compile(r"\b(?:PSA|BGS|Beckett|CGC|SGC|TAG|ACE|MNT)\b", re.I)


def lp_sales(sales: list[dict], variants: frozenset[str] = frozenset()) -> list[dict]:
    """Vendas de carta SOLTA em LP: o título diz ``LP`` (palavra inteira) ou "Lightly
    Played" e NÃO cita nota nem certificadora, nem outra condição (NM, Near Mint, MP,
    Moderately, HP, Heavily, Damaged, DMG, "Played" fora de "Lightly Played"), nem idioma
    estrangeiro; preço > 0; mesmo conjunto de tokens de variante da listagem. Venda sem
    condição explícita não serve — nunca se compara LP com NM."""
    variants = frozenset(variants)
    out = []
    for s in sales:
        t = s["title"]
        if s.get("price", 0) <= 0 or _LANG_NOISE.search(t) or _NOISE_SALE_RE.search(t) \
                or not _LP_RE.search(t):
            continue
        if _ANY_GRADE_RE.search(t) or _BARE_GRADER_RE.search(t):
            continue
        if _OTHER_CONDITION_RE.search(_LIGHTLY_PLAYED_RE.sub(" ", t)):
            continue
        if variant_tokens(t) != variants:
            continue
        out.append(s)
    return out


def ungraded_sales(sales: list[dict], variants: frozenset[str] = frozenset()) -> list[dict]:
    """Vendas de carta SOLTA (qualquer condição): título SEM nota/certificadora, sem
    idioma estrangeiro, preço > 0, mesmo conjunto de tokens de variante. NÃO é
    referência de preço — mistura NM/LP/MP sem confirmação de condição. Serve só ao
    TESTE DE PLAUSIBILIDADE da referência raw NM (``raw_plausibility``)."""
    variants = frozenset(variants)
    out = []
    for s in sales:
        t = s["title"]
        if s.get("price", 0) <= 0 or _LANG_NOISE.search(t) or _NOISE_SALE_RE.search(t):
            continue  # lote/selado inflava ou derrubava a mediana de plausibilidade
        if _ANY_GRADE_RE.search(t) or _BARE_GRADER_RE.search(t):
            continue
        if variant_tokens(t) != variants:
            continue
        out.append(s)
    return out


# --- janelas de recência e mediana --------------------------------------------

def _today() -> _dt.date:
    return _dt.datetime.now(_dt.timezone.utc).date()


def recent_only(sales: list[dict], max_age_days: int = SALES_MAX_AGE_DAYS) -> list[dict]:
    """Descarta vendas mais velhas que `max_age_days` (data 'AAAA-MM-DD')."""
    cutoff = _today() - _dt.timedelta(days=max_age_days)
    out = []
    for s in sales:
        try:
            d = _dt.date.fromisoformat(str(s["date"])[:10])
        except ValueError:
            continue
        if d >= cutoff:
            out.append(s)
    return out


def median_recent(sales: list[dict], n_min: int = MIN_COMPARABLE_SALES,
                  window: int = SALES_WINDOW) -> tuple[float | None, int]:
    """Mediana das `window` vendas mais recentes; menos de `n_min` → (None, n)."""
    if len(sales) < n_min:
        return None, len(sales)
    recent = sorted(sales, key=lambda s: s["date"], reverse=True)[:window]
    prices = sorted(s["price"] for s in recent)
    mid = len(prices) // 2
    med = prices[mid] if len(prices) % 2 else (prices[mid - 1] + prices[mid]) / 2.0
    return round(med, 2), len(prices)


def _date_span(sales: list[dict]) -> str:
    """'2026-03..2026-08' (mês da venda mais antiga..mês da mais recente)."""
    months = sorted(str(s["date"])[:7] for s in sales)
    return f"{months[0]}..{months[-1]}" if months else ""


def _build_ref(sales: list[dict], window_days: int, liquidity: str, url: str, what: str) -> SalesRef:
    median, _ = median_recent(sales, n_min=1)
    return SalesRef(price=median, n_sales=len(sales), window_days=window_days, liquidity=liquidity,
                    url=url, label=f"vendas {what} (n={len(sales)}, {_date_span(sales)})")


def sales_reference(comps: list[dict], url: str, what: str, allow_thin: bool = True) -> SalesRef | None:
    """Janelas do operador → SalesRef ou None (função pura, sem rede).

    Vendas comparáveis de até 180 dias: ≥3 → mediana (das 10 mais recentes),
    ``liquidity="ok"``. Senão, de até 365 dias: ≥3 → ``"low"`` (referência válida,
    marcada baixa-liquidez); 1–2 e ``allow_thin`` → mediana dessas, ``"thin"`` (slab →
    MATCH_REVIEW; LP passa ``allow_thin=False`` porque exige ≥3); senão None.
    ``what`` é o texto da label ("PSA 9", "CGC 10 Pristine", "LP")."""
    for window, liquidity in ((SALES_MAX_AGE_DAYS, "ok"), (SALES_LOW_LIQUIDITY_MAX_AGE_DAYS, "low")):
        inside = recent_only(comps, window)
        if len(inside) >= MIN_COMPARABLE_SALES:
            return _build_ref(inside, window, liquidity, url, what)
    inside = recent_only(comps, SALES_LOW_LIQUIDITY_MAX_AGE_DAYS)
    if inside and allow_thin:
        return _build_ref(inside, SALES_LOW_LIQUIDITY_MAX_AGE_DAYS, "thin", url, what)
    return None


# --- busca e página da carta ----------------------------------------------------

def search_card_paths(body: str) -> list[str]:
    """Paths ``/game/...`` da página de busca (hrefs vêm ABSOLUTOS desde 2026-08).
    Percent-encoding do slug é desfeito (``team-rocket%27s-mewtwo-ex-231`` →
    ``team-rocket's-mewtwo-ex-231``): sem isso o apóstrofo do nome nunca casa
    (caso real 2026-09-03, Destined Rivals)."""
    paths = re.findall(
        r'href="(?:https?://www\.pricecharting\.com)?(/game/[^"#?]+)"', body)
    seen: set[str] = set()
    out: list[str] = []
    for p in paths:
        p = urllib.parse.unquote(html_mod.unescape(p))
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


# --- guardas de match (adaptadas do CardTrader pricecharting_ref.py) -----------

def norm_number(number) -> str:
    """'006/165' → '6'; '4/102' → '4'; '95b' → '95'; 'SV49' → 'sv49'; 'TG04/TG30' → 'tg4';
    'H09' → 'h9'. O prefixo de letras FAZ PARTE do número (no PriceCharting:
    charizard-gx-sv49, umbreon-h29, arceus-ar1 — sondagem 2026-09-03); zeros à
    esquerda caem. Sem dígito → ''."""
    if number is None:
        return ""
    head = re.sub(r"[^a-z0-9]", "", str(number).strip().split("/", 1)[0].lower())
    m = re.match(r"^([a-z]*)0*(\d+)", head)
    return (m.group(1) + m.group(2)) if m else ""


def _norm_token(t: str) -> str:
    t = t.lower().strip()
    if t.endswith("'s"):
        t = t[:-2]
    return t.replace("'", "").replace(".", "")


def clean_card_name(card_name) -> str:
    """Nome TCGCSV → nome comparável: tira ' - 006/165', parênteses e 'Lv.NN'."""
    # " - 006/165" e também "-160/091" colado (tcgcsv real: "Mimikyu -160/091").
    # O hífen do NOME ("Ho-Oh") não tem espaço antes, então sobrevive.
    s = re.split(r"\s+-\s*", str(card_name or ""), maxsplit=1)[0]
    s = re.sub(r"\(.*?\)", "", s)
    s = re.sub(r"\(.*$", "", s)  # parêntese sem fechar ("Primal Kyogre EX (Alpha")
    s = re.sub(r"(?i)\blv\.?\s*\d+\b", " ", s)
    return s.strip()


# Grafias do PriceCharting (sondagem real 2026-09-03): "rayquaza-gold-star-107" para
# "Rayquaza Star", "typhlosion-prime-110" para "Typhlosion", "infernape-lvx-108" para
# "Infernape E4 Lv.X" — tokens opcionais dos DOIS lados; "mega-blastoise-ex" ==
# "M Blastoise EX"; "lv-x" / "lvx" / "Lv.X" são o mesmo token.
_OPTIONAL_TOKENS = {"gold", "prime", "e4"}
_TOKEN_ALIASES = {"mega": "m"}


def _canon_tokens(tokens) -> list[str]:
    out: list[str] = []
    for t in tokens:
        t = _TOKEN_ALIASES.get(t, t)
        if t == "x" and out and out[-1] == "lv":
            out[-1] = "lvx"
            continue
        out.append(t)
    return [t for t in out if t and t not in _OPTIONAL_TOKENS]


def _name_tokens(card_name) -> list[str]:
    # "." vira SEPARADOR: "Gengar Lv.X" → [gengar, lv, x] → [gengar, lvx].
    name = clean_card_name(card_name).replace(".", " ")
    return _canon_tokens(t for t in (_norm_token(x) for x in re.findall(r"[a-z0-9']+", name.lower())) if t)


# Sets cujo nome do catálogo não bate com o console do PriceCharting nem por tokens:
# o "Base Set" de cada série é arquivado no PC com o nome DA SÉRIE.
PC_CONSOLE_ALIASES = {
    "SM Base Set": "Sun & Moon",
    "XY Base Set": "XY",
    "SWSH01: Sword & Shield Base Set": "Sword & Shield",
    "SV01: Scarlet & Violet Base Set": "Scarlet & Violet",
}
# Prefixo de série escrito com hífen ("SM - Unbroken Bonds", "XY - Evolutions") —
# sem ':', então o _CODE_PREFIX não pegava.
_SERIES_PREFIX = re.compile(r"^(?:SM|XY|SWSH|SV|BW|DP|HGSS)\s+-\s+", re.I)
# Subconjuntos que o PriceCharting arquiva no console do set-PAI (sondagem 2026-09-03):
# "Hidden Fates: Shiny Vault" → pokemon-hidden-fates, "… Trainer Gallery" →
# pokemon-brilliant-stars, "Celebrations: Classic Collection" → pokemon-celebrations,
# "Crown Zenith: Galarian Gallery" → pokemon-crown-zenith, "Radiant Collection" → o pai.
_SUBSET_SUFFIX = re.compile(
    r"(?::\s*(?:Shiny Vault|Galarian Gallery|Classic Collection|Radiant Collection)"
    r"|\s+Trainer Gallery)\s*$", re.I)


def pc_console_label(set_label) -> str:
    """Nome de set do catálogo → nome do CONSOLE do PriceCharting: aliases dos
    'Base Set' de série, prefixos/códigos fora, subconjunto → set-pai."""
    raw = str(set_label or "").strip()
    return _SUBSET_SUFFIX.sub("", clean_set_name(PC_CONSOLE_ALIASES.get(raw, raw))).strip()


def clean_set_name(set_label) -> str:
    """'SV: Scarlet & Violet 151' → 'Scarlet & Violet 151'; 'EX Emerald (em)' → 'EX Emerald';
    'SM - Unbroken Bonds' → 'Unbroken Bonds'."""
    s = _SERIES_PREFIX.sub("", _CODE_PREFIX.sub("", str(set_label or "").strip()))
    return s.rsplit(" (", 1)[0].strip() if " (" in s else s


def slug_matches(path: str, card_name, number) -> bool:
    """Slug termina no MESMO número; 1º token = 1º token do nome ('dark-charizard'
    não casa 'Charizard'); tokens do nome == tokens do slug (fora número e
    palavras de variante) — 'charizard-ex-6' não casa 'Charizard' nem vice-versa."""
    parts = path.strip("/").split("/")
    if len(parts) < 3:
        return False
    slug = parts[-1].lower()
    num = norm_number(number)
    raw_tokens = slug.split("-")
    # último token do slug é o número, comparado CANONIZADO (tg04 == TG4, sv49 != 49)
    if not num or len(raw_tokens) < 2 or norm_number(raw_tokens[-1]) != num:
        return False
    # o "&" do PC ("mewtwo-&-mew-gx-242") não é token de nome
    slug_tokens = _canon_tokens(t for t in (_norm_token(t) for t in raw_tokens[:-1])
                                if re.search(r"[a-z0-9]", t))
    tokens = _name_tokens(card_name)
    if not tokens or not slug_tokens:
        return False
    # 1º token igual ("shadowless-charizard" != "Charizard"), exceto Tag Team, em que
    # o PC inverte a ordem ("psyduck-&-slowpoke-gx-217" para "Slowpoke & Psyduck GX")
    if slug_tokens[0] != tokens[0] and "&" not in str(card_name):
        return False
    core = {t for t in slug_tokens if t and t not in _VARIANT_TOKENS}
    return core == set(tokens)


def console_matches(path: str, set_label) -> bool:
    """Console do path (/game/{console}/{carta}) == tokens do set (sem 'pokemon',
    sem 'ex'/'vs'/'and'/'the'); bidirecional — 'pokemon-japanese-base-set' NÃO casa
    'Base Set'."""
    parts = path.strip("/").split("/")
    if len(parts) < 3:
        return False
    noise = {"pokemon", "ex", "vs", "and", "the"}
    console_list = [t for t in (re.sub(r"[^a-z0-9]", "", x)
                                for x in parts[1].lower().split("-")) if t and t not in noise]
    # aliases dos "Base Set" de série (SM Base Set → Sun & Moon) resolvidos aqui
    set_list = [t for t in re.findall(r"[a-z0-9]+", pc_console_label(set_label).lower())
                if t not in noise]
    if not set_list:
        return False
    if set(console_list) == set(set_list):
        return True
    # Tolerância real (2026-09-03): o PC escreve "fire-red-&-leaf-green" e
    # "team-magma-&-team-aqua" para "EX FireRed & LeafGreen" / "EX Team Magma vs
    # Team Aqua" — comparar o texto COLADO (sem separadores) resolve os dois sem
    # afrouxar idioma/edição ("japanese-base-set" e "base-set-2" seguem fora).
    return "".join(console_list) == "".join(set_list)


def choose_path(paths: list[str], card_name, number, set_label) -> str | None:
    matches = [p for p in paths if slug_matches(p, card_name, number)
               and console_matches(p, set_label)]
    matches = [p for p in matches if "reverse" not in p.rsplit("/", 1)[-1].lower()]
    if not matches:
        return None
    return min(matches, key=lambda p: len(p.rsplit("/", 1)[-1]))


# Prefixo de dono: "Team Aqua's", "Blaine's" e tambem os de DUAS palavras
# ("Lt. Surge's", "Professor Oak's" — Gym Heroes/Challenge estao no catalogo).
# So "'s": "Farfetch'd" nao e dono e nao e tocado.
_OWNER_PREFIX = re.compile(r"^(?:\w[\w.]*\s+)?[\w.]+'s\s+", re.I)


def _search_query(card_name, number, set_label) -> str:
    """Texto da busca: "pokemon <console do PC> <carta> <número>"."""
    head = str(number or "").strip().split("/", 1)[0].strip()
    # número com letras vai CRU na busca ("SV49", "TG04", "H29": 1 resultado exato);
    # só-dígito continua canonizado ("006/165" → "6", cache do dia intacto)
    qnum = head if re.match(r"^[A-Za-z]", head) else norm_number(number)
    return " ".join(p for p in ("pokemon", pc_console_label(set_label),
                                clean_card_name(card_name), qnum) if p)


def search_url(card_name, number, set_label) -> str:
    query = urllib.parse.quote(_search_query(card_name, number, set_label))
    return f"{BASE_URL}/search-products?q={query}&type=prices"


def page_words(variants: frozenset[str]) -> frozenset[str]:
    """Palavras de versão que a página da carta tem que ter. "1st Edition Shadowless" mora na
    página da 1st Edition: não existe página com as duas."""
    words = frozenset(variants) & set(_PRINT_VARIANT_SLUG_WORD)
    return words - {"shadowless"} if "1st" in words else words


def _saved_path(card_name, number, set_label, variants: frozenset[str], pages: SavedPages) -> str:
    """Página da carta entre as que a pessoa salvou; sem ela → ``PcPageNotSaved``. As mesmas
    guardas de nome, número e set da busca, e a variante de impressão tem que ser EXATA: na
    pasta pode estar só a página da reverse, e ela não serve para a carta comum."""
    words = page_words(variants)
    search = search_url(card_name, number, set_label)
    key = " ".join((search, *sorted(words)))
    names = dict.fromkeys((card_name, _OWNER_PREFIX.sub("", clean_card_name(card_name))))

    def pick(paths) -> str | None:
        found = (choose_variant_path(list(paths), name, number, set_label, words) for name in names)
        return next((path for path in found if path), None)

    path = pick(pages.paths())
    if path:
        pages.asked.pop(key, None)  # existe no site: volta a valer como nunca pedida
        return path
    refused = pages.refused_paths()
    path = pick(refused)
    if path:
        raise PcPageNotSaved(BASE_URL + path, refused[path], key)
    raise PcPageNotSaved(search, "ainda não foi salva", key)


def _load_page(url: str, cache_dir: str | None, pages: SavedPages | None) -> str:
    """HTML da página da carta: da pasta de páginas salvas (sem acessar o site) ou da rede."""
    if pages is None:
        return fetch_page(url, cache_dir=cache_dir)
    try:
        body = pages.read(url)
    except (PageNotSaved, OSError) as exc:
        raise PcPageNotSaved(url, "não pôde ser lida; salve de novo") from exc
    # Arquivo com vendas do eBay que o leitor não enxerga, ou sem nenhuma tabela, pareceria "carta
    # sem vendas". As outras lojas ficam fora da conta (o leitor nunca as usa), e tabela vazia é
    # resposta válida: carta sem venda mesmo.
    rows = set(re.findall(r'<tr\b[^>]*\bid=["\']?ebay-(\d+)', body, re.I))
    if len(parse_sales(body)) * 2 < len(rows) or not re.search(r'completed-auctions-|id="?price_data\b', body):
        raise PcPageNotSaved(url, "salva, mas não consegui ler as vendas; salve de novo como somente HTML")
    return body


def has_pattern(card_name) -> bool:
    """Produto com padrão especial no nome ("Eevee (Master Ball Pattern)"): a página da carta
    comum não serve, e a grafia da página própria não foi verificada → sem referência aqui."""
    return bool(pattern_tokens(card_name, card_name))


def _card_sales(page: str, card_name, set_label="", plain: bool = False) -> list[dict]:
    """Vendas da página, sem as que citam um padrão ou carimbo que o produto não tem: "Eevee 074/131 Master Ball PSA 10"
    é o padrão, mesmo sem a palavra "pattern", também na página da Trainer "Master Ball"; "Eevee Stamped" é outra impressão.
    ``plain``: a carta comum não é holo, e a venda "Non Holo" é dela."""
    return [s for s in parse_sales(page) if not pattern_tokens(s["title"], card_name)
            and not other_card_ball(s["title"], card_name, str(set_label or ""))
            and not extra_prints(s["title"], card_name, set_label or "") and not _other_finish(s["title"], card_name, plain)]


def _product_path(card_name, number, set_label, cache_dir: str | None = None,
                  variants: frozenset[str] = frozenset(), pages: SavedPages | None = None) -> str | None:
    """Busca (nome+número+set) → ``choose_path`` (match exato) → path ``/game/...`` ou
    None. Rede/bloqueio → ``PcError``. Reverse/1st/shadowless têm página PRÓPRIA no
    PriceCharting (as vendas ficam lá, não na da carta comum): ela tem preferência."""
    if has_pattern(card_name):
        return None
    if pages is not None:
        return _saved_path(card_name, number, set_label, variants, pages)
    set_name = pc_console_label(set_label)
    base_name = clean_card_name(card_name)
    num = norm_number(number)
    body = fetch_page(search_url(card_name, number, set_label), cache_dir=cache_dir)
    paths = search_card_paths(body)
    path = None
    if frozenset(variants) & set(_PRINT_VARIANT_SLUG_WORD):
        path = choose_variant_path(paths, card_name, number, set_label, variants)
    path = path or choose_path(paths, card_name, number, set_label)
    if not path:
        # O PC omite o dono em sets só de cartas "de alguém" ("kyogre-3" para "Team
        # Aqua's Kyogre", EX Team Magma vs Team Aqua). Só como 2ª tentativa, e sempre
        # no MESMO console e MESMO número — nunca troca de carta.
        stripped = _OWNER_PREFIX.sub("", base_name)
        if stripped != base_name:
            path = choose_path(paths, stripped, number, set_label)
    if not path:
        log.info("PC: sem página que case '%s' #%s (%s).", base_name, num, set_name)
    return path


def _product_page(card_name, number, set_label, cache_dir: str | None = None,
                  variants: frozenset[str] = frozenset(),
                  pages: SavedPages | None = None) -> tuple[str, str] | None:
    """Busca (nome+número+set) → ``choose_path`` (match exato, como sempre) → (url, html
    da página da carta), ou None quando nenhum resultado casa. Rede/bloqueio, ou página
    que carregou sem NENHUMA tabela de preço/vendas (layout mudou, bloqueio disfarçado)
    → ``PcError``: é erro de fonte, não "carta sem vendas"."""
    # Uma resolução só (``_product_path``): antes esta função repetia a busca inteira,
    # e toda melhoria de match ficava valendo só para o link, nunca para slab/LP.
    path = _product_path(card_name, number, set_label, cache_dir=cache_dir, variants=variants,
                         pages=pages)
    if not path:
        return None
    url = BASE_URL + path
    page = _load_page(url, cache_dir, pages)
    if pages is None and not parse_grade_prices(page) and not parse_sales(page):
        raise PcError(f"PriceCharting sem tabelas de preço/vendas em {url} (layout mudou?)")
    return url, page


# --- página da VARIANTE exata (modo grading) -----------------------------------
# O PriceCharting tem página PRÓPRIA por variante de impressão ("charmander-9" e
# "charmander-reverse-holo-9"), cada uma com o seu censo e as suas vendas (conferido em
# 2026-11-16: Charmander #9 de Evolutions — comum 985 PSA 10 em 3.055; reverse 754 em
# 5.174). O censo só vale para a variante da página, então o modo grading escolhe a
# página pela variante da listagem — nunca usa o censo da carta comum numa reverse.
_PRINT_VARIANT_SLUG_WORD = {"reverse": "reverse", "1st": "1st", "shadowless": "shadowless"}
# Tokens de ``variant_tokens`` que NÃO mudam a página (o set de promos já é o console).
_PAGE_NEUTRAL_VARIANTS = frozenset({"promo"})


def choose_variant_path(paths: list[str], card_name, number, set_label,
                        variants: frozenset[str] = frozenset()) -> str | None:
    """Path da página da MESMA variante de impressão, ou None.

    ``variants`` = ``variant_tokens`` da listagem. Só três variantes têm página própria
    reconhecida (reverse, 1st edition, shadowless); "promo" é neutro. Qualquer outro
    token (staff, prerelease, cosmos, error, signed, metal, jumbo…) → None: sem página
    confiável, o chamador reporta "sem página da variante" em vez de usar a página
    errada. A página escolhida tem EXATAMENTE as palavras de variante pedidas no slug."""
    wanted = frozenset(variants) - _PAGE_NEUTRAL_VARIANTS
    if not wanted <= set(_PRINT_VARIANT_SLUG_WORD):
        return None
    need = {_PRINT_VARIANT_SLUG_WORD[v] for v in wanted}
    out = []
    for p in paths:
        if not (slug_matches(p, card_name, number) and console_matches(p, set_label)):
            continue
        slug_words = set(p.rsplit("/", 1)[-1].lower().split("-"))
        if slug_words & set(_PRINT_VARIANT_SLUG_WORD.values()) != need:
            continue
        out.append(p)
    if not out:
        return None
    return min(out, key=lambda p: len(p.rsplit("/", 1)[-1]))


@dataclass(frozen=True, slots=True)
class GradingSnapshot:
    """Tudo que o modo grading lê de UMA página de carta (da variante exata)."""
    url: str
    refs: dict[str, SalesRef | None]        # chave da nota ("PSA 10") → mediana de vendas
    pop: dict[str, list[int]] | None        # censo {"psa": [1..10], "cgc": [1..10]}
    psa10_sales_per_month: float | None     # célula de volume do PriceCharting (só PSA 10)
    comps_180d: dict[str, int]              # nº de vendas comparáveis em 180 d, por nota


def grading_snapshot(card_name, number, set_label, grades, cache_dir: str | None = None,
                     variants: frozenset[str] = frozenset(), pages: SavedPages | None = None, plain: bool = False) -> GradingSnapshot | None:
    """Nome+número+set+variante → página EXATA da variante → referências por nota
    (mesma regra dos slabs: mediana de vendas da MESMA certificadora+nota+variante),
    censo de população e volume. None = nenhuma página casa carta+variante (nunca usa
    a página de outra variante). Rede/bloqueio/página sem tabelas → ``PcError``."""
    set_name = clean_set_name(set_label)
    base_name = clean_card_name(card_name)
    num = norm_number(number)
    if has_pattern(card_name):
        path = None
    elif pages is None:
        body = fetch_page(search_url(card_name, number, set_label), cache_dir=cache_dir)
        path = choose_variant_path(search_card_paths(body), card_name, number, set_label, variants)
    elif frozenset(variants) - _PAGE_NEUTRAL_VARIANTS <= set(_PRINT_VARIANT_SLUG_WORD):
        path = _saved_path(card_name, number, set_label, variants, pages)
    else:
        path = None  # variante sem página própria: não adianta pedir para salvar
    if not path:
        log.info("PC: sem página da variante %s para '%s' #%s (%s).",
                 sorted(variants) or "comum", base_name, num, set_name)
        return None
    url = BASE_URL + path
    page = _load_page(url, cache_dir, pages)
    sales = parse_sales(page)
    if pages is None and not parse_grade_prices(page) and not sales:
        raise PcError(f"PriceCharting sem tabelas de preço/vendas em {url} (layout mudou?)")
    card_sales = _card_sales(page, card_name, set_name, plain)
    refs: dict[str, SalesRef | None] = {}
    comps_180d: dict[str, int] = {}
    for grade in grades:
        comps = comparable_sales(card_sales, grade.grader, grade.value, grade.qualifier, variants)
        refs[grade.key] = sales_reference(comps, url, grade.label, allow_thin=True)
        comps_180d[grade.key] = len(recent_only(comps, SALES_MAX_AGE_DAYS))
    return GradingSnapshot(url=url, refs=refs, pop=parse_pop_report(page),
                           psa10_sales_per_month=parse_psa10_sales_per_month(page),
                           comps_180d=comps_180d)


# --- API usada pelo pipeline ---------------------------------------------------

def product_page_url(card_name, number, set_label, cache_dir: str | None = None,
                     variants: frozenset[str] = frozenset(), pages: SavedPages | None = None, plain: bool = False) -> str | None:
    """URL da página EXATA da carta no PriceCharting (mesmo match nome+número+set dos
    slabs) — usada como link `[referência]` das cartas soltas (operador 2026-09-02: a
    página do PC é mais informativa: vendas eBay, gráfico, PSA 10/9). O PREÇO raw continua
    sendo o TCGplayer market. Sem match → None (o link cai no TCGplayer); PcError propaga."""
    # Só o path: uma página casada SEM tabelas (lançamento recente) ainda é link válido —
    # o check de tabelas de `_product_page` é para quem precisa de VENDAS (slab/LP).
    path = _product_path(card_name, number, set_label, cache_dir=cache_dir, variants=variants, pages=pages)
    return BASE_URL + path if path else None


def graded_reference(card_name, number, set_label, grade, cache_dir: str | None = None,
                     variants: frozenset[str] = frozenset(), pages: SavedPages | None = None, plain: bool = False) -> SalesRef | None:
    """Nome+número+set+nota → SalesRef (mediana de vendas da MESMA certificadora + nota +
    subcategoria + variante) ou None — nunca inventa. ``variants`` = ``variant_tokens``
    da listagem da COMC. A coluna EXATA da nota, quando a página tem, vai em
    ``column_price`` SÓ como informação: com 0 vendas comparáveis devolve None mesmo que
    a coluna exista (caso Luxray). 1–2 vendas → ``liquidity="thin"`` (MATCH_REVIEW)."""
    found = _product_page(card_name, number, set_label, cache_dir, variants, pages)
    if found is None:
        return None
    url, page = found
    comps = comparable_sales(_card_sales(page, card_name, set_label, plain), grade.grader, grade.value, grade.qualifier, variants)
    ref = sales_reference(comps, url, grade.label, allow_thin=True)
    if ref is None:
        log.info("PC: %s #%s sem vendas comparáveis de %s%s em %d dias (%d fora da janela).",
                 clean_card_name(card_name), norm_number(number), grade.label,
                 f" {sorted(variants)}" if variants else "", SALES_LOW_LIQUIDITY_MAX_AGE_DAYS, len(comps))
        return None
    key = pc_price_key(grade)
    column = parse_grade_prices(page).get(key) if key else None
    if column is not None and column > 0:
        ref = dataclasses.replace(ref, column_price=float(column))
    return ref


def raw_condition_reference(card_name, number, set_label, condition: str = "LP",
                            cache_dir: str | None = None,
                            variants: frozenset[str] = frozenset(),
                            pages: SavedPages | None = None, plain: bool = False) -> SalesRef | None:
    """Carta SOLTA em condição LP → SalesRef (mediana de ≥3 vendas cujo título diz LP /
    Lightly Played, sem nota nem outra condição, mesma variante) ou None. Só "LP" é
    suportado (ValueError para outra condição: NM/EX-NM vêm do TCGplayer). LP nunca
    aceita amostra "thin" (1–2 vendas): sem ≥3 vendas não há referência."""
    if condition != "LP":
        raise ValueError(f"raw_condition_reference: só 'LP' é suportado (recebido {condition!r})")
    found = _product_page(card_name, number, set_label, cache_dir, variants, pages)
    if found is None:
        return None
    url, page = found
    comps = lp_sales(_card_sales(page, card_name, set_label, plain), variants)
    ref = sales_reference(comps, url, "LP", allow_thin=False)
    if ref is None:
        log.info("PC: %s #%s sem ≥%d vendas LP comparáveis%s em %d dias (%d achadas).",
                 clean_card_name(card_name), norm_number(number), MIN_COMPARABLE_SALES,
                 f" {sorted(variants)}" if variants else "", SALES_LOW_LIQUIDITY_MAX_AGE_DAYS, len(comps))
    return ref


def raw_plausibility(card_name, number, set_label, cache_dir: str | None = None,
                     variants: frozenset[str] = frozenset(), pages: SavedPages | None = None, plain: bool = False) -> SalesRef | None:
    """TESTE DE PLAUSIBILIDADE da referência raw NM (operador, 2026-09-06): mediana
    de ≥3 vendas concluídas de carta SOLTA (qualquer condição, sem nota, mesma
    variante) em até 365 dias. NUNCA substitui o TCGplayer market — o pipeline só
    compara as duas e, se divergirem demais, manda a linha para MATCH_REVIEW
    (``reporter.RAW_SALES_DEVIATION_MAX``). Sem página/sem ≥3 vendas → None;
    rede/bloqueio → ``PcError``."""
    found = _product_page(card_name, number, set_label, cache_dir, variants, pages)
    if found is None:
        return None
    url, page = found
    comps = ungraded_sales(_card_sales(page, card_name, set_label, plain), variants)
    return sales_reference(comps, url, "raw", allow_thin=False)
