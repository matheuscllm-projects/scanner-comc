"""Modo ``--paginas-salvas``: o preço vem das páginas do PriceCharting que a pessoa salvou no
Chrome. O site nunca é acessado, e página que falta não vira "carta sem venda"."""
import datetime as dt
import os
import re
import time
from pathlib import Path

import pytest

import comc_summary
from comc_scanner import __main__ as cli
from comc_scanner import pipeline as pl
from comc_scanner import pricecharting_client as pc
from comc_scanner.config import load_settings
from comc_scanner.grading import parse_grade
from comc_scanner.models import ComcListing
from comc_scanner.saved_pages import SavedPages
from comc_scanner.tcg_index import TcgIndex

FIX = Path(__file__).parent / "fixtures"
BASE4 = "pc_product_charizard_base_4.html"
CHAR9 = "pc_product_charmander_evolutions_9.html"
CHAR9_REV = "pc_product_charmander_evolutions_reverse_9.html"
EVO = "XY - Evolutions"


@pytest.fixture(autouse=True)
def _no_site(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("acessou o PriceCharting no modo páginas salvas")
    monkeypatch.setattr(pc, "fetch_page", boom)
    # o conftest troca estas duas por versões vazias; aqui valem as reais
    monkeypatch.setattr(pl, "product_page_url", pc.product_page_url)
    monkeypatch.setattr(pl, "raw_plausibility", pc.raw_plausibility)
    monkeypatch.setattr(pc, "_today", lambda: dt.date(2026, 9, 2))


def _folder(tmp_path, *fixtures, edit=lambda body: body):
    folder = tmp_path / "pc"
    folder.mkdir(exist_ok=True)
    for i, name in enumerate(fixtures):
        body = (FIX / name).read_text(encoding="utf-8")
        (folder / f"Prices {i}.html").write_text(edit(body), encoding="utf-8")
    return folder


# --- cliente ---------------------------------------------------------------------

def test_slab_reference_is_the_same_as_reading_the_site(tmp_path, monkeypatch):
    grade = parse_grade("PSA", "9")
    pages = SavedPages(_folder(tmp_path, BASE4))
    saved = pc.graded_reference("Charizard", "004/102", "Base Set", grade, pages=pages)
    body = (FIX / BASE4).read_text(encoding="utf-8")
    search = '<a href="https://www.pricecharting.com/game/pokemon-base-set/charizard-4">x</a>'
    monkeypatch.setattr(pc, "fetch_page", lambda url, cache_dir=None: search if "search-products" in url else body)
    live = pc.graded_reference("Charizard", "004/102", "Base Set", grade)
    assert saved == live and saved.n_sales >= 3
    assert saved.url == "https://www.pricecharting.com/game/pokemon-base-set/charizard-4"


def test_missing_page_is_its_own_error_with_the_search_link(tmp_path):
    pages = SavedPages(_folder(tmp_path, BASE4))
    for name, number, set_name in (("Blastoise", "2", "Base Set"), ("Charizard", "4", "Base Set 2")):
        with pytest.raises(pc.PcPageNotSaved) as exc:
            pc.graded_reference(name, number, set_name, parse_grade("PSA", "9"), pages=pages)
        assert exc.value.url.startswith("https://www.pricecharting.com/search-products?q=pokemon%20")
        assert exc.value.why == "ainda não foi salva"


@pytest.mark.parametrize("saved,variants", [(CHAR9_REV, frozenset()), (CHAR9, frozenset({"reverse"}))])
def test_page_of_another_version_is_never_used(tmp_path, saved, variants):
    pages = SavedPages(_folder(tmp_path, saved))
    with pytest.raises(pc.PcPageNotSaved):
        pc.product_page_url("Charmander", "9", EVO, variants=variants, pages=pages)
    with pytest.raises(pc.PcPageNotSaved):
        pc.grading_snapshot("Charmander", "9", EVO, (), variants=variants, pages=pages)


def test_each_version_reads_its_own_page(tmp_path):
    pages = SavedPages(_folder(tmp_path, CHAR9, CHAR9_REV))
    urls = [pc.product_page_url("Charmander", "9", EVO, variants=v, pages=pages)
            for v in (frozenset(), frozenset({"reverse"}))]
    assert [u.rsplit("/", 1)[-1] for u in urls] == ["charmander-9", "charmander-reverse-holo-9"]
    assert pc.grading_snapshot("Charmander", "9", EVO, (), pages=pages).pop["psa"]


def test_version_without_own_page_is_not_requested_in_grading(tmp_path):
    pages = SavedPages(_folder(tmp_path))
    assert pc.grading_snapshot("Charmander", "9", EVO, (), variants=frozenset({"staff"}), pages=pages) is None


def test_refused_file_says_why_and_links_the_card(tmp_path):
    folder = _folder(tmp_path, BASE4)
    old = time.time() - 30 * 3600
    os.utime(folder / "Prices 0.html", (old, old))
    with pytest.raises(pc.PcPageNotSaved) as exc:
        pc.product_page_url("Charizard", "4", "Base Set", pages=SavedPages(folder))
    assert "24 horas" in exc.value.why and exc.value.url.endswith("/game/pokemon-base-set/charizard-4")


def test_unreadable_sales_are_not_a_card_without_sales(tmp_path):
    folder = _folder(tmp_path, BASE4, edit=lambda b: b.replace("completed-auctions-", "vendas-"))
    with pytest.raises(pc.PcPageNotSaved, match="não consegui ler as vendas"):
        pc.graded_reference("Charizard", "4", "Base Set", parse_grade("PSA", "9"), pages=SavedPages(folder))


def test_todo_accepts_search_link_and_nothing_else(tmp_path):
    pages = SavedPages(tmp_path / "nova")
    good = pc.search_url("Farfetch'd & <b>", "4", "Base Set")
    text = pages.write_todo([(good, "A <i>", "d"), ("https://evil.example/search-products?q=x", "B", "d"),
                             ("javascript:alert(1)", "C", "d")]).read_text(encoding="utf-8")
    assert "search-products?q=pokemon%20Base%20Set%20Farfetch%27d" in text and "A &lt;i&gt;" in text
    assert "evil" not in text and "javascript" not in text and "<b>&" not in text


def test_card_with_few_or_no_ebay_sales_is_a_valid_answer(tmp_path):
    """Página real cujas vendas são quase todas de outra loja: é "sem venda", não arquivo ruim."""
    def only_other_shops(body):
        return re.sub(r'<tr[^>]*id="ebay-.*?</tr>', "", body, flags=re.S)
    pages = SavedPages(_folder(tmp_path, "pc_product_charizard_ex_151.html", edit=only_other_shops))
    args = ("Charizard ex", "006/165", "SV: Scarlet & Violet 151")
    assert pc.graded_reference(*args, parse_grade("PSA", "9"), pages=pages) is None
    assert pc.raw_plausibility(*args, pages=pages) is None


def test_first_edition_shadowless_uses_the_first_edition_page():
    assert pc.page_words(frozenset({"1st", "shadowless", "promo"})) == {"1st"}
    assert pc.page_words(frozenset({"shadowless"})) == {"shadowless"}


def test_owner_name_missing_in_the_site_still_matches(tmp_path):
    folder = _folder(tmp_path, BASE4, edit=lambda b: b.replace(
        "/game/pokemon-base-set/charizard-4", "/game/pokemon-team-magma-&amp;-team-aqua/kyogre-3"))
    url = pc.product_page_url("Team Aqua's Kyogre", "3", "EX Team Magma vs Team Aqua", pages=SavedPages(folder))
    assert url.endswith("/kyogre-3")


@pytest.mark.parametrize("edit,why", [
    (lambda b: b.replace("USD", "BRL"), "moeda"),
    (lambda b: b.replace("<html", '<html class="translated-ltr"', 1), "traduzida"),
    (lambda b: re.sub(r"<title>[^<]*", "<title>Just a moment...", b, count=1), "bloqueio"),
    (lambda b: b[:len(b) // 2], "cortado"),
    (lambda b: b.replace("https://www.pricecharting.com/game", "https://www.outro.com/game"), "não é a página")])
def test_bad_files_are_refused_with_the_reason(tmp_path, edit, why):
    pages = SavedPages(_folder(tmp_path, BASE4, edit=edit))
    assert len(pages) == 0 and why in pages.rejected["Prices 0.html"]


def test_single_file_format_is_refused_and_newest_copy_wins(tmp_path):
    folder = _folder(tmp_path, BASE4, BASE4)
    (folder / "x.mhtml").write_text("x")
    new = folder / "Prices 0.html"
    new.write_text(new.read_text(encoding="utf-8") + "<!-- nova -->", encoding="utf-8")
    os.utime(folder / "Prices 1.html", (time.time() - 3600,) * 2)
    pages = SavedPages(folder)
    assert "x.mhtml" in pages.rejected
    assert "nova" in pages.read("https://www.pricecharting.com/game/pokemon-base-set/charizard-4")


# --- pipeline ----------------------------------------------------------------------

def _scanner(tmp_path, folder):
    s = load_settings(env_file=Path("/nonexistent.env"))
    s.results_dir, s.saved_pages_dir = tmp_path / "out", str(folder)
    return pl.Scanner(s)


def _index():
    idx = TcgIndex()
    cards = [(1, "Charizard", "004/102"), (2, "Blastoise", "002/102"), (3, "Venusaur", "015/102")]
    idx.add_group(1, "Base Set", "BS",
                  [{"productId": i, "name": n, "url": f"https://www.tcgplayer.com/product/{i}",
                    "extendedData": [{"name": "Number", "value": num}, {"name": "Rarity", "value": "Holo Rare"}]}
                   for i, n, num in cards],
                  [{"productId": i, "subTypeName": "Holofoil", "marketPrice": 300.0, "midPrice": 310.0,
                    "lowPrice": 200.0} for i, *_ in cards])
    return idx


def _listing(name, number, price, grade=None, item="1", condition="NM"):
    listing = ComcListing(raw_name=name, price=price, url=f"https://www.comc.com/{item}",
                          set_hint="1999 Pokemon Base Set - Base", number_hint=number, condition=condition,
                          item_id=item)
    if grade:
        listing.graded, listing.grade, listing.grade_label = True, grade, grade
    return listing


def test_slab_is_evaluated_from_the_saved_page(tmp_path):
    sc = _scanner(tmp_path, _folder(tmp_path, BASE4))
    deal = sc.process_listing(_listing("Charizard", "4", 500.0, "PSA 9"), _index(), "base set", "slab", era="vintage")
    assert deal is not None and deal.ref_source == "pricecharting-sales" and deal.ref_n_sales >= 3
    assert sc.pages_to_save() == ([], 0, [])


def test_missing_pages_never_suspend_the_other_cards(tmp_path):
    sc, idx = _scanner(tmp_path, _folder(tmp_path, BASE4)), _index()
    for i in range(8):
        assert sc.process_listing(_listing("Blastoise", "2", 100.0 + i, "PSA 9", item=str(i)), idx, "base set",
                                  "slab") is None
    assert sc.stats["slab_page_not_saved"] == 8 and sc.stats["slab_pc_error"] == 0 and not sc._pc_down
    assert sc.process_listing(_listing("Charizard", "4", 500.0, "PSA 9", item="z"), idx, "base set", "slab")


def test_todo_groups_offers_and_alternates_with_loose_cards(tmp_path):
    sc, idx = _scanner(tmp_path, _folder(tmp_path)), _index()
    for item, price, grade in (("a", 400.0, "PSA 9"), ("b", 900.0, "PSA 10")):
        sc.process_listing(_listing("Blastoise", "2", price, grade, item=item), idx, "base set", "slab")
    sc.process_listing(_listing("Venusaur", "15", 200.0, "PSA 8", item="c"), idx, "base set", "slab")
    raw = sc.process_listing(_listing("Charizard", "4", 210.0, item="d"), idx, "base set", "raw", era="vintage")
    items, total, _ = sc.pages_to_save()
    assert raw.raw_check == "error" and sc.stats["raw_page_not_saved"] == 1
    assert [name for _, name, _ in items] == ["Venusaur #015/102", "Charizard #004/102", "Blastoise #002/102"]
    assert total == 3 and "versão comum (sem colchetes no nome) · 2 oferta(s): PSA 10, PSA 9" in items[2][2]
    assert len(sc.pages_to_save(limit=1)[0]) == 1


def test_loose_card_is_checked_against_the_saved_sales(tmp_path):
    sc = _scanner(tmp_path, _folder(tmp_path, BASE4))
    deal = sc.process_listing(_listing("Charizard", "4", 200.0), _index(), "base set", "raw", era="vintage")
    assert deal.raw_check == "ok" and deal.raw_sales_n >= 3 and deal.ref_url.endswith("/charizard-4")


def test_lp_and_grading_ask_for_the_page_and_use_it(tmp_path):
    sc, idx = _scanner(tmp_path, _folder(tmp_path, BASE4)), _index()
    sc.settings.raw_conditions = frozenset({"nm", "lp"})
    sc.process_listing(_listing("Blastoise", "2", 50.0, condition="LP"), idx, "base set", "raw", era="vintage")
    assert sc.stats["lp_page_not_saved"] == 1 and sc.pages_to_save()[1] == 1
    lp = sc.process_listing(_listing("Charizard", "4", 50.0, condition="LP"), idx, "base set", "raw", era="vintage")
    assert lp.ref_source == "pricecharting-sales-lp"
    sc.settings.grading_mode = True
    sc.process_listing(_listing("Venusaur", "15", 50.0), idx, "base set", "raw", era="vintage")
    assert sc.stats["grading_page_not_saved"] == 1 and sc.pages_to_save()[1] == 2
    assert "falta salvar" in str(sc.reporter.unpriced)


def test_loose_card_is_not_requested_when_the_check_is_off(tmp_path):
    sc = _scanner(tmp_path, _folder(tmp_path))
    sc.settings.raw_plausibility = False
    assert sc.process_listing(_listing("Charizard", "4", 200.0), _index(), "base set", "raw", era="vintage")
    assert sc.pages_to_save()[1] == 0 and sc.stats["raw_page_not_saved"] == 0


def test_card_that_never_shows_up_gives_way_to_the_others(tmp_path):
    folder = _folder(tmp_path)
    for run in range(3):
        sc, idx = _scanner(tmp_path, folder), _index()
        sc.process_listing(_listing("Blastoise", "2", 100.0, "PSA 9", item="a"), idx, "base set", "slab")
        items, total, keys = sc.pages_to_save(limit=1)
        assert items[0][1].startswith("Blastoise")
        if run < 2:
            sc.saved_pages.mark_asked(keys)
    sc.process_listing(_listing("Charizard", "4", 900.0, "PSA 9", item="b"), idx, "base set", "slab")
    items, total, _ = sc.pages_to_save()
    assert total == 2 and [i[1].split()[0] for i in items] == ["Charizard", "Blastoise"]
    assert "já pedida em 2 buscas" in items[1][2] and "já pedida" not in items[0][2]


def test_asked_count_is_forgotten_once_the_page_exists(tmp_path):
    pages = SavedPages(_folder(tmp_path, BASE4))
    pages.asked[pc.search_url("Charizard", "4", "Base Set")] = 5
    pc.product_page_url("Charizard", "4", "Base Set", pages=pages)
    pages.mark_asked([])
    assert SavedPages(pages.folder).asked == {}
    (pages.folder / "pedidas.json").write_text("[quebrado")
    assert SavedPages(pages.folder).asked == {}


# --- linha de comando e entrega -------------------------------------------------------

def _run(monkeypatch, tmp_path, folder, scan):
    monkeypatch.setattr(cli, "load_settings", lambda: load_settings(env_file=Path("/nonexistent.env")))
    monkeypatch.setattr("comc_scanner.config.RESULTS_DIR", tmp_path / "out")
    monkeypatch.setattr(pl.Scanner, "run_scan", scan)
    return cli.main(["scan", "--sets", "Base Set", "--paginas-salvas", str(folder)])


def test_cli_writes_the_list_even_when_the_run_breaks(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "pc"

    def scan(self, era, label, best=None):
        self.process_listing(_listing("Blastoise", "2", 100.0, "PSA 9"), _index(), "base set", "slab")
        raise RuntimeError("caiu no meio")

    with pytest.raises(RuntimeError):
        _run(monkeypatch, tmp_path, folder, scan)
    assert "FALTA SALVAR 1 página(s)" in capsys.readouterr().out
    assert "Blastoise #002/102" in (folder / "abrir.html").read_text(encoding="utf-8")


def test_cli_keeps_the_previous_list_when_nothing_was_read(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "pc"
    folder.mkdir()
    (folder / "abrir.html").write_text("lista boa")
    for i in range(7):
        (folder / f"velho ★ {i}.html").write_text("x")
    _run(monkeypatch, tmp_path, folder, lambda self, era, label, best=None: None)
    out = capsys.readouterr().out
    assert (folder / "abrir.html").read_text() == "lista boa" and "anterior foi mantida" in out
    assert out.count("arquivo ignorado") == 5 and "mais 2 arquivo(s)" in out


def test_cli_refuses_something_that_is_not_a_folder(monkeypatch, tmp_path):
    (tmp_path / "arquivo").write_text("x")
    with pytest.raises(SystemExit):
        _run(monkeypatch, tmp_path, tmp_path / "arquivo", None)
    with pytest.raises(SystemExit):
        _run(monkeypatch, tmp_path, " ", None)


def test_without_the_flag_nothing_changes(tmp_path):
    s = load_settings(env_file=Path("/nonexistent.env"))
    s.results_dir = tmp_path
    sc = pl.Scanner(s)
    assert sc.saved_pages is None and "pages" not in sc._pc_source(pl.SimpleNamespace(listing=_listing("Mew", "1", 1.0), finishes=()))


def test_delivery_says_prices_were_missing():
    text = comc_summary.build_markdown({"deals": [], "funnel": {"seen": 9, "slab_page_not_saved": 4,
                                                               "lp_page_not_saved": 1}})
    assert "FALTARAM PREÇOS: 5 oferta(s)" in text and "não é ausência de oferta" in text
    assert "FALTARAM PREÇOS: 2" in comc_summary.build_grading_markdown(
        {"deals": [], "grading_mode": True, "funnel": {"seen": 9, "grading_page_not_saved": 2}})
    assert "FALTARAM" not in comc_summary.build_markdown({"deals": [], "funnel": {"seen": 9}})


def test_warns_when_the_saved_pages_folder_could_go_into_git(monkeypatch, tmp_path, capsys):
    """A página salva pode mostrar o nome da conta logada; no repositório, só data/ fica fora do git."""
    from comc_scanner import saved_pages
    monkeypatch.setattr(saved_pages, "REPO_ROOT", tmp_path)
    for folder, warns in ((tmp_path / "paginas", True), (tmp_path, True), (tmp_path / "data" / "pc", False),
                          (tmp_path.parent, False)):
        assert bool(saved_pages.git_warning(folder)) is warns, folder
    _run(monkeypatch, tmp_path, tmp_path / "paginas", lambda self, era, label, best=None: None)
    assert "fora do git" in capsys.readouterr().out
