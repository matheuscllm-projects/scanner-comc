"""Command-line entry point: python -m comc_scanner {scan|list-groups|validate-slugs|warm|capture}."""
from __future__ import annotations

import argparse
import logging
import sys

from .config import VALID_ERAS, load_settings
from .groups import SCAN_GROUPS, VALID_GROUP_NUMBERS, describe_groups, group_sets
from .logging_setup import setup_logging
from .languages import parse_languages
from .grading import parse_grade
from .grading_mode import VALID_GRADERS, effective_cost, plan_for
from .pipeline import Scanner
from .saved_pages import git_warning

log = logging.getLogger("comc_scanner.cli")


def _nonnegative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("use 0 para todos ou um limite positivo")
    return number


def _languages(value: str) -> frozenset[str]:
    try:
        return parse_languages(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _conditions(value: str) -> frozenset[str]:
    aliases = {"near mint": "nm", "lightly played": "lp", "ex nm": "ex-nm"}
    allowed = {"nm", "lp", "ex-nm"}
    out = frozenset(aliases.get(v.strip().lower().replace("_", " "),
                                v.strip().lower())
                    for v in value.split(",") if v.strip())
    if not out or not out <= allowed:
        raise argparse.ArgumentTypeError("condições válidas: NM, LP, EX-NM")
    return out


def _grades(value: str) -> frozenset[str]:
    out = frozenset(" ".join(v.upper().split()).replace("GEM MINT", "GEM")
                    .replace("BLACK LABEL", "BLACK")
                    for v in value.split(",") if v.strip())
    if not out:
        raise argparse.ArgumentTypeError("informe ao menos uma certificadora/nota")
    for key in out:
        parts = key.split(" ", 1)
        grade = parse_grade(*parts) if len(parts) == 2 else None
        if grade is None or not 1 <= grade.value <= 10 or grade.key != key:
            raise argparse.ArgumentTypeError(
                f"certificadora/nota inválida ou ambígua: {key!r}; "
                "use PSA 10, TAG 10, BGS 9.5, CGC 10 GEM ou CGC 10 PRISTINE")
    return out


def _grader(value: str) -> str:
    key = (value or "").strip().upper()
    if key not in VALID_GRADERS:
        raise argparse.ArgumentTypeError(
            f"rota de grading inválida: {value!r} (use {', '.join(VALID_GRADERS)})")
    return key


def _positive_float(value: str) -> float:
    try:
        out = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"esperava um número, recebi {value!r}") from exc
    if out <= 0:
        raise argparse.ArgumentTypeError("o custo de graduar precisa ser maior que zero")
    return out


# Modo grading (operador, 2026-11-16): teto de US$100 por carta, sem piso de preço.
GRADING_DEFAULT_MAX_PRICE = 100.0


def _add_scan_args(p: argparse.ArgumentParser) -> None:
    sel = p.add_mutually_exclusive_group()
    sel.add_argument("--group", help="grupo canônico 1-12 (ver `list-groups`) ou `all` "
                                     "(todos em sequência); define os sets E a era")
    sel.add_argument("--sets", help="allowlist de sets separada por vírgula (nomes/abrevs)")
    p.add_argument("--era", choices=VALID_ERAS, help="era dos sets (default: do env)")
    p.add_argument("--languages", type=_languages,
                   help="idiomas: en,ja,ko,zh,de,es,fr,it,pt,th,id,nl,ru,pl (CSV; default en)")
    p.add_argument("--conditions", type=_conditions,
                   help="condições raw desejadas: NM,LP,EX-NM (CSV)")
    p.add_argument("--grades", type=_grades,
                   help='slabs exatos desejados, ex.: "PSA 10,TAG 10,BGS 9.5"')
    p.add_argument("--min-discount", type=int,
                   help="desconto mínimo em %% INTEIRO sobre a referência (default 20)")
    p.add_argument("--min-price", type=float,
                   help="piso do preço COMC em US$ (default 10 = regra R$50; 0 desliga)")
    p.add_argument("--max-price", type=float,
                   help="teto de orçamento por carta em US$ (corta antes do PriceCharting); 0=sem teto")
    p.add_argument("--max-selected", "--max-english", dest="max_english", type=_nonnegative,
                   help="encerra cada set/passada após N listagens dos idiomas selecionados "
                        "(0=todas; --max-english é alias legado)")
    p.add_argument("--top-n", type=_nonnegative, help="máximo de deals gravados/reportados; 0 = todos (default)")
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--raw-only", action="store_true", help="só cartas soltas NM")
    scope.add_argument("--slabs-only", action="store_true", help="só cartas gradadas")
    pokemon = p.add_mutually_exclusive_group()
    pokemon.add_argument("--iconic-only", action="store_true", help="restringe à lista icônica (opcional)")
    pokemon.add_argument("--all-pokemon", action="store_true",
                   help="desliga o filtro de Pokémon icônicos (analisa todas as cartas)")
    p.add_argument("--chase-only", action="store_true",
                   help="só raridades de perseguição (dropa Common/Uncommon/Rare)")
    p.add_argument("--grading", action="store_true",
                   help="modo grading: carta solta NM como candidata a graduar (sem piso de "
                        "preço, teto US$100 por padrão; troca o crivo de desconto pela conta "
                        "custo × nota máxima × taxa do censo)")
    p.add_argument("--grader", type=_grader,
                   help="rota do modo grading: PSA (10/9, padrão) ou CGC (10 Gem/9.5)")
    p.add_argument("--grading-cost", type=_positive_float,
                   help="custo de graduar por carta em US$ (padrão da rota: PSA 59, CGC 10)")
    p.add_argument("--min-confidence", type=float, help="confiança mínima de match p/ a lista")
    p.add_argument("--max-pages", type=int, help="máx. de páginas COMC por set/passada (0=todas)")
    p.add_argument("--max-run-seconds", type=int, help="orçamento de tempo (0=ilimitado)")
    p.add_argument("--interval", type=int, help="segundos entre flushes parciais")
    p.add_argument("--paginas-salvas", metavar="PASTA",
                   help="lê os preços do PriceCharting das páginas que VOCÊ abriu e salvou no Chrome "
                        "nesta pasta (ex.: data/pricecharting), sem acessar o site; o que falta sai "
                        "em PASTA/abrir.html")
    # Compatibilidade com a skill/comandos antigos: o scan é SEMPRE headful e SEMPRE
    # começa do zero (sem cursor) — as flags são aceitas e não fazem nada.
    p.add_argument("--headful", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--restart", action="store_true", help=argparse.SUPPRESS)


def _group_range() -> str:
    return f"{min(VALID_GROUP_NUMBERS)}-{max(VALID_GROUP_NUMBERS)}"


def _write_pages_todo(scanner) -> None:
    """Modo páginas salvas: avisa os arquivos recusados e grava a lista do que falta abrir."""
    pages = scanner.saved_pages
    refused = list(pages.rejected.items())
    for name, why in refused[:5]:
        print(f"AVISO: arquivo ignorado, {name}: {why}")
    if len(refused) > 5:
        print(f"AVISO: mais {len(refused) - 5} arquivo(s) ignorado(s) na pasta.")
    if not scanner.stats["seen"]:
        print("A busca não chegou a avaliar cartas; a lista abrir.html anterior foi mantida.")
        return
    items, total, keys = scanner.pages_to_save()
    try:
        target = pages.write_todo(items)  # regrava: lista velha pediria página já salva
        pages.mark_asked(keys)
    except OSError as exc:
        print(f"AVISO: não consegui gravar a lista abrir.html ({type(exc).__name__}). "
              "Feche o arquivo e rode de novo.")
        return
    if not items:
        print("Páginas do PriceCharting: nada a salvar.")
        return
    extra = f" (as {len(items)} primeiras; há {total} ao todo)" if total > len(items) else ""
    print(f"FALTA SALVAR {len(items)} página(s) do PriceCharting{extra}. Abra no Chrome: {target.resolve()}")


def _parse_group(value: str | None) -> list[int] | None:
    if value is None:
        return None
    if str(value).lower() == "all":
        return sorted(VALID_GROUP_NUMBERS)
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--group deve ser {_group_range()} ou 'all' (recebi {value!r})")
    if n not in VALID_GROUP_NUMBERS:
        raise argparse.ArgumentTypeError(
            f"--group deve ser {_group_range()} ou 'all' (recebi {value!r})")
    return [n]


def _apply_overrides(settings, args) -> None:
    if getattr(args, "languages", None) is not None:
        settings.languages = args.languages
    if getattr(args, "conditions", None) is not None:
        settings.raw_conditions = args.conditions
    if getattr(args, "grades", None) is not None:
        settings.graded_allow = args.grades
    if getattr(args, "top_n", None) is not None:
        settings.top_n = args.top_n
    if getattr(args, "interval", None) is not None:
        settings.scan_interval_s = args.interval
    if getattr(args, "min_discount", None) is not None:
        settings.min_discount_percent = args.min_discount
    if getattr(args, "min_price", None) is not None:
        settings.min_comc_price = args.min_price
    if getattr(args, "max_price", None) is not None:
        settings.max_comc_price = args.max_price
    if getattr(args, "max_english", None) is not None:
        settings.max_english_per_set = args.max_english
    if getattr(args, "chase_only", False):
        settings.chase_only = True
    if getattr(args, "min_confidence", None) is not None:
        settings.min_match_confidence = args.min_confidence
    if getattr(args, "sets", None):
        settings.set_allowlist = tuple(s.strip() for s in args.sets.split(",") if s.strip())
    if getattr(args, "max_pages", None) is not None:
        settings.max_pages_per_set = args.max_pages
    if getattr(args, "max_run_seconds", None) is not None:
        settings.max_run_seconds = args.max_run_seconds
    if getattr(args, "raw_only", False):
        settings.scan_slabs = False
    if getattr(args, "slabs_only", False):
        settings.scan_raw = False
    if getattr(args, "all_pokemon", False):
        settings.iconic_only = False
    if getattr(args, "iconic_only", False):
        settings.iconic_only = True
    if getattr(args, "grader", None):
        settings.grading_grader = args.grader
    if getattr(args, "grading_cost", None) is not None:
        settings.grading_cost_usd = args.grading_cost
    if getattr(args, "grading", False):
        _apply_grading_mode(settings, args)
    if getattr(args, "paginas_salvas", None) is not None:
        if not args.paginas_salvas.strip():
            raise ValueError("--paginas-salvas precisa do nome da pasta")
        settings.saved_pages_dir = args.paginas_salvas.strip()
    settings.comc_headless = False  # Cloudflare da COMC só limpa em navegador com janela


def _apply_grading_mode(settings, args) -> None:
    """Liga o modo grading: só carta solta NM (slabs e LP/EX-NM ficam fora), sem piso
    de preço e com teto de US$100 — salvo `--min-price`/`--max-price`/`MAX_COMC_PRICE`
    explícitos. Rota inválida no `.env` é erro explícito, nunca cai num padrão calado."""
    plan = plan_for(settings.grading_grader)  # ValueError → parser.error no main
    settings.grading_mode = True
    settings.grading_grader = plan.grader
    settings.grading_cost_usd = effective_cost(plan, settings.grading_cost_usd)
    settings.scan_raw, settings.scan_slabs = True, False
    settings.raw_conditions = frozenset({"nm"})
    if getattr(args, "min_price", None) is None:
        settings.min_comc_price = 0.0
    if getattr(args, "max_price", None) is None and settings.max_comc_price <= 0:
        settings.max_comc_price = GRADING_DEFAULT_MAX_PRICE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="comc_scanner", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="scanner único: cartas soltas NM + slabs, por grupo/sets")
    _add_scan_args(p_scan)

    sub.add_parser("list-groups", help="lista os grupos canônicos (sets + era); sem rede")

    p_val = sub.add_parser("validate-slugs", help="valida ao vivo slugs pendentes do catálogo")
    p_val.add_argument("--revalidate", action="store_true", help="re-testa também os validados")

    p_warm = sub.add_parser("warm", help="abre o navegador p/ limpar o Cloudflare (perfil persiste)")
    p_warm.add_argument("--wait", type=int, default=30, help="segundos com a janela aberta")
    p_warm.add_argument("--url", help="URL da COMC para aquecer (default: vitrine Pokémon)")

    p_cap = sub.add_parser("capture", help="salva uma página COMC renderizada (fixtures)")
    p_cap.add_argument("--url", help="URL da COMC (default: vitrine Pokémon)")
    p_cap.add_argument("--out", default="tests/fixtures/comc_sample.html", help="arquivo de saída")
    return parser


def _resolve_era(args, settings, group: int | None = None) -> str:
    """Era efetiva: o grupo manda (SV=recent, WotC=vintage); `--era` conflitante só avisa."""
    era = getattr(args, "era", None) or settings.default_era
    if group:
        g_era = SCAN_GROUPS[group].era
        if getattr(args, "era", None) and args.era != g_era:
            log.warning("--era %s conflita com --group %d (era efetiva do grupo: %s); "
                        "o grupo manda.", args.era, group, g_era)
        era = g_era
    return era


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # nome de carta fora do cp1252 não derruba o aviso
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "list-groups":
        print(describe_groups())
        return 0
    setup_logging(logging.INFO)
    if getattr(args, "grading", False) and getattr(args, "slabs_only", False):
        parser.error("--grading analisa carta solta; não combina com --slabs-only")
    try:
        settings = load_settings()
        _apply_overrides(settings, args)
    except ValueError as exc:
        parser.error(str(exc))

    if args.command == "warm":
        ok = Scanner(settings).warm_profile(wait_s=args.wait, url=args.url)
        print("Warm-up:", "OK — perfil pronto." if ok
              else "não confirmou a página de resultados (resolva o desafio na janela e repita).")
        return 0 if ok else 1
    if args.command == "capture":
        from .comc_scraper import build_browse_url

        Scanner(settings).capture(args.url or build_browse_url(settings, page=1), args.out)
        return 0
    if args.command == "validate-slugs":
        results = Scanner(settings).validate_slugs(revalidate=args.revalidate)
        for name, count in sorted(results.items()):
            status = "OK" if count > 0 else ("CF-BLOCK" if count < 0 else "EMPTY")
            print(f"  {status:8s} {name}  (page-1 listings: {max(count, 0)})")
        return 0 if all(c > 0 for c in results.values()) else 1

    # scan
    try:
        groups = _parse_group(args.group)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    try:
        scanner = Scanner(settings)
    except (OSError, ValueError) as exc:  # --paginas-salvas aponta para algo que não é pasta
        parser.error(str(exc))
    if not settings.saved_pages_dir:
        return _scan(scanner, settings, args, groups)
    print(f"Páginas do PriceCharting lidas da pasta {scanner.saved_pages.folder.resolve()}: "
          f"{len(scanner.saved_pages)}")
    if warning := git_warning(settings.saved_pages_dir):
        print(warning)
    try:
        return _scan(scanner, settings, args, groups)
    finally:
        _write_pages_todo(scanner)


def _scan(scanner, settings, args, groups: list[int] | None) -> int:
    # Modo grading grava em arquivo próprio (`comc_deals_grading_<escopo>_latest.json`):
    # nunca sobrescreve o resultado do scan de arbitragem do mesmo escopo.
    prefix = "grading_" if settings.grading_mode else ""
    if groups is None:
        era = _resolve_era(args, settings)
        scanner.run_scan(era, label=prefix + era)
        return 2 if scanner.aborted else 0
    label = prefix + ("all" if len(groups) > 1 else f"grupo{groups[0]}")
    best = None
    failed = 0
    for n in groups:
        settings.set_allowlist = tuple(group_sets(n))
        try:
            best = scanner.run_scan(_resolve_era(args, settings, n), label=label, best=best)
        except Exception:  # noqa: BLE001 — um grupo quebrado não cancela os seguintes
            failed += 1
            log.exception("Grupo %d falhou; seguindo para o próximo (JSON parcial já gravado).", n)
        if scanner.aborted:
            failed += 1
            log.error("Grupo %d ABORTADO (browser fechado / COMC inacessível) — sets restantes "
                      "NÃO foram varridos; re-rode o grupo.", n)
            scanner.aborted = False
        if scanner._stop:
            break
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
