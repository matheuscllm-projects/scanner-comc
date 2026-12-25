"""Páginas do PriceCharting que a PRÓPRIA pessoa abriu e salvou no navegador dela.

O PriceCharting recusa acesso automático (checagem contra robôs, HTTP 403). Este módulo não
contorna isso: não abre navegador, não acessa a internet e não insiste. Ele só lê arquivos
.html de uma pasta, reconhece de qual carta é cada um pelo endereço oficial (canonical) gravado
na página e escreve ``abrir.html`` com os links do que falta.

Copiado do ebay-arbitrage-scanner (``src/saved_pages.py``, PR #6): mesmo formato de pasta e de
arquivo, então uma página salva serve aos dois. As diferenças: lá a página de cada carta já
é conhecida; aqui não, então ``abrir.html`` também aceita o link da BUSCA do site,
``paths``/``refused_paths`` deixam o chamador achar a carta entre as páginas salvas e ``asked``
(``pedidas.json``) conta quantas buscas já pediram cada uma: a que não existe no site não pode
ocupar o topo da lista para sempre.

Uso (só biblioteca padrão; pode ser copiado para outro scanner):

    pages = SavedPages("data/pricecharting")
    body = pages.read(url)          # HTML, ou PageNotSaved com o motivo
    pages.write_todo([(url, "Charizard #4", "3 anúncios")])
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

TODO_NAME = "abrir.html"
ASKED_NAME = "pedidas.json"
MAX_AGE_HOURS = 24       # preço de referência é sempre coleta do dia
MIN_PAGE_BYTES = 2000
_CANONICAL_RE = re.compile(r'<link\b(?=[^>]*\brel="?canonical"?)[^>]*\bhref="([^"]+)"', re.I)
_BLOCK_RE = re.compile(r"<title>[^<]*(?:Just a moment|Attention Required|Access denied|Rate limit)", re.I)
_CURRENCY_RE = re.compile(r'id="?dropdown_selected_currency"?[^>]*>\s*([A-Z]{3})\b')
_TRANSLATED_RE = re.compile(r'<html\b[^>]*\btranslated-(?:ltr|rtl)\b', re.I)


REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_OF_GIT = ("data",)      # pastas do .gitignore


def git_warning(folder) -> str:
    """Aviso se a pasta pode ir num commit: a página salva pode mostrar o nome da conta logada no site."""
    path = Path(folder).resolve()
    if not path.is_relative_to(REPO_ROOT) or path.relative_to(REPO_ROOT).parts[:1] in [(p,) for p in OUT_OF_GIT]:
        return ""
    return (f"AVISO: a pasta {path} não está fora do git, e a página salva pode mostrar o nome da sua conta. "
            "Use data/pricecharting.")


class PageNotSaved(RuntimeError):
    """A página desta carta não está na pasta, ou o arquivo não serve (a mensagem diz por quê)."""


def page_key(url: object) -> str | None:
    """'/game/<set>/<carta>' comparável; None se não for a página (em inglês) de uma carta."""
    try:
        parts = urlsplit(html.unescape(str(url or "")).strip())
    except ValueError:
        return None
    path = unquote(parts.path).rstrip("/").lower()
    if parts.scheme != "https" or parts.netloc.lower() not in ("www.pricecharting.com", "pricecharting.com"):
        return None
    return path if re.fullmatch(r"/game/[^/]+/[^/]+", path) else None


def _search_query(url: str) -> str | None:
    """Texto buscado, se o endereço for o da busca do próprio site."""
    parts = urlsplit(str(url or ""))
    if (parts.scheme, parts.netloc, parts.path) != ("https", "www.pricecharting.com", "/search-products"):
        return None
    return (parse_qs(parts.query).get("q") or [None])[0]


def _href(url: str) -> str:
    """Link remontado a partir do endereço conferido: o texto original nunca vai para a página."""
    key = page_key(url)
    tail = quote(key, safe="/&()+,.!~*") if key else \
        f"/search-products?q={quote(_search_query(url), safe='')}&type=prices"
    return html.escape("https://www.pricecharting.com" + tail, quote=True)


def problem(body: str) -> str | None:
    """Motivo para NÃO usar o arquivo como fonte de preço, ou None."""
    if _BLOCK_RE.search(body):
        return "é a tela de bloqueio do site, não a página da carta"
    if len(body) < MIN_PAGE_BYTES:
        return "arquivo vazio ou cortado"
    if "</html>" not in body[-5000:].lower():
        return "arquivo cortado (salvo antes de a página terminar de carregar)"
    if _TRANSLATED_RE.search(body):
        return "página traduzida pelo navegador; salve sem traduzir"
    currency = _CURRENCY_RE.search(body)
    if currency is None or currency.group(1) != "USD":
        shown = currency.group(1) if currency else "não identificada"
        return f"moeda da página: {shown}; escolha USD no rodapé do site e salve de novo"
    return None


class SavedPages:
    """Índice da pasta. Arquivo repetido da mesma carta: vale o mais novo que serve."""

    def __init__(self, folder, max_age_hours: float = MAX_AGE_HOURS, now=time.time):
        self.folder = Path(folder)
        self.rejected: dict[str, str] = {}      # nome do arquivo -> motivo
        self.missing: dict[str, str] = {}       # url pedida -> motivo
        self._files: dict[str, tuple[float, Path]] = {}
        self._why: dict[str, str] = {}
        if self.folder.exists() and not self.folder.is_dir():
            raise ValueError(f"{self.folder} não é uma pasta")
        self.asked: dict[str, int] = self._read_asked()
        limit = now() - max_age_hours * 3600
        by_key: dict[str, str] = {}
        files = sorted(self.folder.iterdir()) if self.folder.is_dir() else []
        for path in files:
            suffix = path.suffix.lower()
            if path.name.lower() == TODO_NAME or not path.is_file():
                continue
            if suffix in (".mhtml", ".mht"):
                self.rejected[path.name] = 'formato "arquivo único"; escolha "Página da web, somente HTML"'
                continue
            if suffix not in (".html", ".htm"):
                continue
            try:
                modified, body = path.stat().st_mtime, path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                self.rejected[path.name] = f"não consegui ler ({type(exc).__name__})"
                continue
            found = _CANONICAL_RE.search(body)
            key = page_key(found.group(1)) if found else None
            why = problem(body)
            if key is None:
                why = why or "não é a página em inglês de uma carta do PriceCharting; abra pelo link da lista"
            elif why is None and modified < limit:
                why = f"salva há mais de {max_age_hours:g} horas; salve de novo"
            if why:
                self.rejected[path.name] = why
                if key:
                    self._why[key] = why
                    by_key[path.name] = key
            elif key not in self._files or modified > self._files[key][0]:
                self._files[key] = (modified, path)

        # Cópia ruim de uma carta que tem cópia boa não é problema: não avisa.
        self.rejected = {n: w for n, w in self.rejected.items() if by_key.get(n) not in self._files}

    def _read_asked(self) -> dict[str, int]:
        try:
            data = json.loads((self.folder / ASKED_NAME).read_text(encoding="utf-8"))
            return {str(key): int(times) for key, times in data.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def mark_asked(self, keys) -> None:
        for key in keys:
            self.asked[key] = self.asked.get(key, 0) + 1
        self._replace(ASKED_NAME, json.dumps(self.asked, ensure_ascii=False, indent=0))

    def _replace(self, name: str, text: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self.folder / name
        temp = target.with_suffix(".tmp")
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, target)
        return target

    def __len__(self) -> int:
        return len(self._files)

    def paths(self) -> list[str]:
        """'/game/<set>/<carta>' de cada página que serve."""
        return list(self._files)

    def refused_paths(self) -> dict[str, str]:
        """{'/game/<set>/<carta>': motivo} das cartas que só têm arquivo recusado."""
        return {key: why for key, why in self._why.items() if key not in self._files}

    def read(self, url: str) -> str:
        key = page_key(url)
        if key in self._files:
            return self._files[key][1].read_text(encoding="utf-8", errors="replace")
        why = self._why.get(key, "ainda não foi salva")
        raise self.refuse(url, why)

    def refuse(self, url: str, why: str) -> PageNotSaved:
        """Marca a página como faltando (também quando o arquivo existe mas não deu para ler)."""
        self.missing[url] = why
        return PageNotSaved(f"página do PriceCharting {why}: {url}")

    def write_todo(self, items) -> Path:
        """Grava ``abrir.html`` com os links ``(url, nome, detalhe)`` que faltam, na ordem dada."""
        rows = "\n".join(
            f'<li><a href="{_href(url)}" target="_blank" rel="noopener">{html.escape(name)}</a>'
            f' <small>{html.escape(detail)}</small></li>'
            for url, name, detail in items if page_key(url) or _search_query(url)) or "<li>Nada a salvar agora.</li>"
        text = f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>Páginas para salvar</title>
<style>body{{font:16px/1.5 system-ui;max-width:44rem;margin:2rem auto;padding:0 1rem}}li{{margin:.4rem 0}}</style></head>
<body><h1>Páginas do PriceCharting para salvar</h1>
<ol><li>Clique em um link abaixo. Se abrir uma lista de resultados, clique na carta com o mesmo nome,
número, coleção e versão. Espere a página da carta carregar. Se ela não existir no site, pule.</li>
<li>Confira no rodapé se a moeda é USD.</li>
<li>Aperte Ctrl+S, escolha o tipo <b>Página da web, somente HTML</b> e salve nesta pasta:<br>
<code>{html.escape(str(self.folder.resolve()))}</code></li>
<li>Rode a mesma busca de novo. Os arquivos valem por {MAX_AGE_HOURS} horas.</li></ol>
<h2>O que falta</h2><ol>
{rows}
</ol></body></html>
"""
        return self._replace(TODO_NAME, text)
