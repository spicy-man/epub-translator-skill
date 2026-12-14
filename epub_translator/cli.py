"""CLI entry point for epub_translator."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .epub_io import inspect_epub, locate_opf, plan_batches
from .linter import lint_epub
from .naming import build_work_dir, normalize_language, resolve_input_path
from .review import review_translations
from .transforms import package_epub, update_opf_metadata
from .types import EpubError, OutputMode


def _cmd_inspect(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    source_path = resolve_input_path(args.source, repo_root)
    work_dir = Path(args.work_dir).resolve() if args.work_dir else build_work_dir(source_path, repo_root)
    inspection = inspect_epub(source_path, work_dir, force_unpack=args.force_unpack)
    print(json.dumps(inspection.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    source_path = resolve_input_path(args.source, repo_root)
    work_dir = Path(args.work_dir).resolve() if args.work_dir else build_work_dir(source_path, repo_root)
    inspection = inspect_epub(source_path, work_dir, force_unpack=args.force_unpack)
    plan = plan_batches(
        inspection,
        max_workers=args.max_workers,
        max_files_per_worker=args.max_files,
        max_bytes_per_worker=args.max_bytes,
    )
    print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_update_opf(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir).resolve()
    opf_rel, _ = locate_opf(work_dir)
    opf_src = work_dir / opf_rel
    opf_dst = work_dir / "_translated" / opf_rel
    out = update_opf_metadata(
        opf_src=opf_src,
        opf_dst=opf_dst,
        target_lang=args.lang,
        mode=OutputMode(args.mode),
        translated_title=args.title,
        translated_subtitle=args.subtitle,
        translated_description=args.description,
    )
    print(json.dumps({"updated_opf": str(out), "language": normalize_language(args.lang).bcp47}, ensure_ascii=False))
    return 0


def _cmd_package(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    source_path = resolve_input_path(args.source, repo_root)
    work_dir = Path(args.work_dir).resolve() if args.work_dir else build_work_dir(source_path, repo_root)
    output_dir = Path(args.output_dir).resolve() if args.output_dir else (repo_root / "output").resolve()

    if args.mode == "both":
        if args.output:
            raise EpubError("--output cannot be used with --mode both; use --output-dir instead.")
        results = []
        all_ok = True
        for mode_enum, derive in ((OutputMode.BILINGUAL, False), (OutputMode.PURE, True)):
            out_path = package_epub(
                work_dir=work_dir,
                source_path=source_path,
                target_lang=args.lang,
                mode=mode_enum,
                output_dir=output_dir,
                explicit_output=None,
                optimize_layout=args.optimize_layout,
                overwrite=True,
                cjk_typography=not args.no_cjk_typography,
                derive_from_bilingual=derive,
            )
            report = lint_epub(source_path, out_path, args.lang, mode_enum)
            all_ok = all_ok and report.ok
            results.append(
                {
                    "mode": mode_enum.value,
                    "output_path": str(out_path),
                    "size_bytes": out_path.stat().st_size,
                    "lint": report.to_dict(),
                }
            )
        print(json.dumps({"ok": all_ok, "outputs": results}, ensure_ascii=False, indent=2))
        return 0 if all_ok else 2

    mode_enum = OutputMode(args.mode)
    out_path = package_epub(
        work_dir=work_dir,
        source_path=source_path,
        target_lang=args.lang,
        mode=mode_enum,
        output_dir=output_dir,
        explicit_output=args.output,
        optimize_layout=args.optimize_layout,
        overwrite=True,
        cjk_typography=not args.no_cjk_typography,
        derive_from_bilingual=args.from_bilingual,
    )
    report = lint_epub(source_path, out_path, args.lang, mode_enum)
    payload = {
        "output_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "lint": report.to_dict(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if report.ok else 2


def _cmd_lint(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    source_path = resolve_input_path(args.source, repo_root)
    output_path = Path(args.output).resolve()
    report = lint_epub(source_path, output_path, args.lang, OutputMode(args.mode))
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ok else 2


def _cmd_review(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    source_path = resolve_input_path(args.source, repo_root)
    work_dir = Path(args.work_dir).resolve() if args.work_dir else build_work_dir(source_path, repo_root)
    report = review_translations(
        work_dir,
        files=args.files,
        target_lang=args.lang,
        mode=OutputMode(args.mode) if args.mode else None,
    )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    has_errors = any(issue.severity == "error" for issue in report.issues)
    return 2 if has_errors else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="epub_translator",
        description="Typed ePub translation toolkit & linter. Write translated chapters/TOC under <work_dir>/_translated/<relative_path>.",
    )
    parser.add_argument("--repo-root", default=".", help="Workspace root directory (default: .)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Unpack and inspect an ePub (manifest, spine, DRM, layout issues).")
    p_ins.add_argument("source", help="Path or filename in input/")
    p_ins.add_argument("--work-dir", help="Optional custom work directory")
    p_ins.add_argument("--force-unpack", action="store_true", help="Re-extract source ePub even if work_dir is up to date")
    p_ins.set_defaults(func=_cmd_inspect)

    p_plan = sub.add_parser("plan", help="Compute phased (body -> backmatter -> toc) parallel batch assignments for untranslated chapters.")
    p_plan.add_argument("source", help="Path or filename in input/")
    p_plan.add_argument("--work-dir", help="Optional custom work directory")
    p_plan.add_argument("--force-unpack", action="store_true", help="Re-extract source ePub even if work_dir is up to date")
    p_plan.add_argument("--max-workers", type=int, default=3)
    p_plan.add_argument("--max-files", type=int, default=3)
    p_plan.add_argument("--max-bytes", type=int, default=200_000)
    p_plan.set_defaults(func=_cmd_plan)

    p_opf = sub.add_parser("update-opf", help="Deterministically update content.opf metadata into _translated/.")
    p_opf.add_argument("--work-dir", required=True)
    p_opf.add_argument("--lang", required=True)
    p_opf.add_argument("--mode", choices=["pure", "bilingual"], default="pure")
    p_opf.add_argument("--title", required=True, help="Translated main book title (without edition suffix)")
    p_opf.add_argument("--subtitle", help="Translated subtitle if OPF has a secondary dc:title")
    p_opf.add_argument("--description", help="Translated description (original will be appended automatically)")
    p_opf.set_defaults(func=_cmd_update_opf)

    p_pkg = sub.add_parser("package", help="Stage, inject CSS/layout fixes, package ePub, and run linter.")
    p_pkg.add_argument("source", help="Path or filename in input/")
    p_pkg.add_argument("--work-dir", help="Optional custom work directory")
    p_pkg.add_argument("--lang", required=True)
    p_pkg.add_argument("--mode", choices=["both", "pure", "bilingual"], default="both")
    p_pkg.add_argument(
        "--from-bilingual",
        action="store_true",
        help="Derive pure output by stripping original blocks from bilingual _translated/ files",
    )
    p_pkg.add_argument("--output-dir", help="Output directory (default: <repo-root>/output)")
    p_pkg.add_argument("--output", help="Explicit output .epub file path")
    p_pkg.add_argument("--optimize-layout", action="store_true", help="Normalize div paragraphs & CSS margin/font-size")
    p_pkg.add_argument(
        "--no-cjk-typography",
        action="store_true",
        help="Disable automatic CJK typography CSS normalization for pure-Chinese output",
    )
    p_pkg.set_defaults(func=_cmd_package)

    p_lint = sub.add_parser("lint", help="Validate a packaged translated ePub against its source ePub.")
    p_lint.add_argument("source", help="Source ePub path or filename in input/")
    p_lint.add_argument("output", help="Translated ePub path to validate")
    p_lint.add_argument("--lang", required=True)
    p_lint.add_argument("--mode", choices=["pure", "bilingual"], default="pure")
    p_lint.set_defaults(func=_cmd_lint)

    p_rev = sub.add_parser("review", help="Extract headings with context, italic refs, per-file lints, and cross-file consistency issues.")
    p_rev.add_argument("source", help="Source ePub path or filename in input/")
    p_rev.add_argument("--work-dir", help="Optional custom work directory")
    p_rev.add_argument("--files", nargs="+", help="Optional filter of relative paths or basenames to review")
    p_rev.add_argument("--lang", help="Optional target language for per-file language/completeness checks")
    p_rev.add_argument("--mode", choices=["pure", "bilingual"], default=None, help="Optional output mode for per-file checks")
    p_rev.set_defaults(func=_cmd_review)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except EpubError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
