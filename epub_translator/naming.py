"""Filename sanitization, path resolution, and BCP-47 language normalization."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict

from .types import EpubError, LanguageSpec, OutputMode

_LANGUAGE_TABLE: Dict[str, LanguageSpec] = {
    "zh": LanguageSpec("zh-CN", "zh", "中文", "中译版"),
    "zh-cn": LanguageSpec("zh-CN", "zh", "中文", "中译版"),
    "zh-hans": LanguageSpec("zh-CN", "zh", "中文", "中译版"),
    "chinese": LanguageSpec("zh-CN", "zh", "中文", "中译版"),
    "中文": LanguageSpec("zh-CN", "zh", "中文", "中译版"),
    "简体中文": LanguageSpec("zh-CN", "zh", "中文", "中译版"),
    "zh-tw": LanguageSpec("zh-TW", "zh-TW", "繁体中文", "繁中译版"),
    "zh-hant": LanguageSpec("zh-TW", "zh-TW", "繁体中文", "繁中译版"),
    "繁体中文": LanguageSpec("zh-TW", "zh-TW", "繁体中文", "繁中译版"),
    "ja": LanguageSpec("ja", "ja", "日文", "日译版"),
    "japanese": LanguageSpec("ja", "ja", "日文", "日译版"),
    "日文": LanguageSpec("ja", "ja", "日文", "日译版"),
    "日语": LanguageSpec("ja", "ja", "日文", "日译版"),
    "en": LanguageSpec("en", "en", "英文", "英译版"),
    "en-us": LanguageSpec("en", "en", "英文", "英译版"),
    "english": LanguageSpec("en", "en", "英文", "英译版"),
    "英文": LanguageSpec("en", "en", "英文", "英译版"),
    "英语": LanguageSpec("en", "en", "英文", "英译版"),
    "ko": LanguageSpec("ko", "ko", "韩文", "韩译版"),
    "korean": LanguageSpec("ko", "ko", "韩文", "韩译版"),
    "fr": LanguageSpec("fr", "fr", "法文", "法译版"),
    "french": LanguageSpec("fr", "fr", "法文", "法译版"),
    "de": LanguageSpec("de", "de", "德文", "德译版"),
    "german": LanguageSpec("de", "de", "德文", "德译版"),
    "es": LanguageSpec("es", "es", "西班牙文", "西译版"),
    "spanish": LanguageSpec("es", "es", "西班牙文", "西译版"),
}

_BCP47_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")

# Matches common download-site parenthetical suffixes such as
# "(z-library.sk, 1lib.sk, z-lib.sk)", "(Z-Library)", "(z-lib.org)", "(annas-archive.org)"
# plus an optional duplicate download counter like "(1)" right after.
_SITE_TAG_RE = re.compile(
    r"\s*\([^)]*(?:z-?lib|1lib|z-?library|annas-archive|libgen|oceanofpdf)[^)]*\)"
    r"(?:\s*\(\d+\))?",
    re.IGNORECASE,
)


def normalize_language(lang: str) -> LanguageSpec:
    key = lang.strip().lower()
    if key in _LANGUAGE_TABLE:
        return _LANGUAGE_TABLE[key]
    if _BCP47_RE.match(lang.strip()):
        code = lang.strip()
        short = code.split("-")[0].lower()
        return LanguageSpec(code, short, code, f"{code}译版")
    raise EpubError(f"Unsupported or invalid target language: {lang!r}")


def is_valid_bcp47(lang: str) -> bool:
    return bool(_BCP47_RE.match(lang.strip()))


def sanitize_stem(filename: str) -> str:
    stem = filename[:-5] if filename.lower().endswith(".epub") else filename
    cleaned = _SITE_TAG_RE.sub("", stem)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if not cleaned:
        raise EpubError(f"Filename sanitized to empty string: {filename!r}")
    return cleaned


def resolve_input_path(source: str, repo_root: Path) -> Path:
    candidate = Path(source)
    if candidate.is_file():
        resolved = candidate.resolve()
    else:
        in_dir = repo_root / "input"
        tries = [in_dir / source]
        if not source.lower().endswith(".epub"):
            tries.append(in_dir / f"{source}.epub")
        resolved = None
        for path in tries:
            if path.is_file():
                resolved = path.resolve()
                break
        if resolved is None:
            raise EpubError(f"File not found: {source}")
    if resolved.suffix.lower() != ".epub":
        raise EpubError(f"Not an ePub file: {resolved}")
    return resolved


def build_work_dir(source_path: Path, repo_root: Path) -> Path:
    return (repo_root / "_work" / f"{source_path.stem}_translation_work").resolve()


def build_output_path(
    source_path: Path,
    lang: LanguageSpec,
    mode: OutputMode,
    output_dir: Path,
    explicit_output: str | None = None,
) -> Path:
    if explicit_output:
        return Path(explicit_output).expanduser().resolve()
    clean = sanitize_stem(source_path.name)
    suffix = f"{lang.zh_name}双语" if mode == OutputMode.BILINGUAL else lang.zh_name
    return (output_dir / f"{clean}_{suffix}.epub").resolve()
