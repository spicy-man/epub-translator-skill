"""Export a clean, uploadable web Skill folder and zip archive."""

from __future__ import annotations

import argparse
import shutil
import zipfile
from pathlib import Path

SKILL_NAME = "epub-translator"
ALLOWED_SUFFIXES = {".md", ".py"}


def export_web_skill(repo_root: Path, out_dir: Path) -> tuple[Path, Path]:
    repo_root = repo_root.resolve()
    out_dir = out_dir.resolve()
    skill_md_src = repo_root / "web" / "SKILL.md"
    pkg_src = repo_root / "epub_translator"

    if not skill_md_src.is_file():
        raise FileNotFoundError(f"Missing skill definition: {skill_md_src}")
    if not pkg_src.is_dir():
        raise FileNotFoundError(f"Missing package directory: {pkg_src}")

    skill_dir = out_dir / SKILL_NAME
    if skill_dir.exists():
        shutil.rmtree(skill_dir)
    pkg_dst = skill_dir / "epub_translator"
    pkg_dst.mkdir(parents=True, exist_ok=True)

    shutil.copy2(skill_md_src, skill_dir / "SKILL.md")

    py_files = sorted(p for p in pkg_src.rglob("*.py") if "__pycache__" not in p.parts)
    if not py_files:
        raise RuntimeError(f"No .py files found in {pkg_src}")

    for src in py_files:
        rel = src.relative_to(pkg_src)
        dst = pkg_dst / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    zip_path = out_dir / f"{SKILL_NAME}.zip"
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(p for p in skill_dir.rglob("*") if p.is_file()):
            if file_path.suffix.lower() not in ALLOWED_SUFFIXES:
                raise RuntimeError(f"Unexpected file in exported skill: {file_path}")
            arcname = (Path(SKILL_NAME) / file_path.relative_to(skill_dir)).as_posix()
            zf.write(file_path, arcname=arcname)

    return skill_dir, zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export epub-translator web Skill folder and zip.")
    parser.add_argument(
        "--out-dir",
        default="dist",
        help="Output directory for the exported folder and zip (default: dist).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = repo_root / out_dir

    skill_dir, zip_path = export_web_skill(repo_root, out_dir)
    print(f"Exported folder: {skill_dir}")
    print(f"Exported zip:    {zip_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
