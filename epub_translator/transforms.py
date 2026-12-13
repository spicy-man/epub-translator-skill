"""Deterministic OPF metadata update, layout optimization, bilingual CSS, and EPUB packaging."""

from __future__ import annotations

import datetime
import posixpath
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import List, Optional

from .epub_io import DC_NS, OPF_NS, join_epub_path, locate_opf, rewrite_scoped_layout_css
from .naming import build_output_path, normalize_language
from .types import EpubError, LanguageSpec, OutputMode
from .typography import apply_cjk_typography_css, build_cjk_typography_css, is_chinese_lang

BILINGUAL_CSS_RULE = (
    "\n/* Bilingual translation styles */\n"
    ".translated { color: #555555; font-size: 0.95em; margin-top: 0.2em; }\n"
)

_FORBIDDEN_EXTENSIONS = {".py", ".txt", ".md", ".log"}
_FORBIDDEN_DIR_PREFIXES = ("_", ".")


def _register_opf_namespaces() -> None:
    """Register OPF/DC/DCTERMS prefixes without overwriting `opf:` attribute prefixes."""
    ET.register_namespace("opf", OPF_NS)
    ET.register_namespace("dc", DC_NS)
    ET.register_namespace("dcterms", "http://purl.org/dc/terms/")


def update_opf_metadata(
    opf_src: Path,
    opf_dst: Path,
    target_lang: str,
    mode: OutputMode,
    translated_title: str,
    translated_subtitle: Optional[str] = None,
    translated_description: Optional[str] = None,
) -> Path:
    """Update content.opf metadata strictly following workspace rules.

    - <dc:title>: main title becomes "<translated_title>（中译版/双语对照版）";
      optional secondary <dc:title> becomes translated_subtitle if provided.
    - <dc:description>: bilingual "<translated>\\n\\n<original>", XML-escaped automatically.
    - <dc:creator>: untouched (including all attributes).
    - <dc:language>: standard BCP-47 code.
    - <dc:identifier>: append -<short_code> or -<short_code>-bilingual without altering id attr.
    - <meta property="dcterms:modified">: updated to current UTC ISO-8601 Z timestamp if present.
    """
    lang_spec = normalize_language(target_lang)
    xml_text = opf_src.read_text(encoding="utf-8")

    # Preserve namespace prefixes cleanly on serialization.
    _register_opf_namespaces()

    root = ET.fromstring(xml_text)

    edition = (
        lang_spec.bilingual_edition_label
        if mode == OutputMode.BILINGUAL
        else lang_spec.pure_edition_label
    )
    formatted_main_title = f"{translated_title.strip()}（{edition}）"

    titles = [e for e in root.iter(f"{{{DC_NS}}}title")]
    if not titles:
        raise EpubError("OPF metadata missing <dc:title>")
    titles[0].text = formatted_main_title
    if len(titles) > 1 and translated_subtitle is not None:
        titles[1].text = translated_subtitle.strip()

    langs = [e for e in root.iter(f"{{{DC_NS}}}language")]
    if not langs:
        raise EpubError("OPF metadata missing <dc:language>")
    langs[0].text = lang_spec.bcp47

    if translated_description is not None:
        descs = [e for e in root.iter(f"{{{DC_NS}}}description")]
        if descs:
            original_desc = (descs[0].text or "").strip()
            new_desc = translated_description.strip()
            descs[0].text = f"{new_desc}\n\n{original_desc}" if original_desc else new_desc

    id_suffix = (
        f"-{lang_spec.short_code}-bilingual"
        if mode == OutputMode.BILINGUAL
        else f"-{lang_spec.short_code}"
    )
    for ident in root.iter(f"{{{DC_NS}}}identifier"):
        val = (ident.text or "").strip()
        if val and not val.endswith(id_suffix):
            ident.text = f"{val}{id_suffix}"

    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for meta in root.iter():
        if meta.tag.split("}", 1)[-1] == "meta" and meta.attrib.get("property") == "dcterms:modified":
            meta.text = now_utc

    opf_dst.parent.mkdir(parents=True, exist_ok=True)
    serialized = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    opf_dst.write_bytes(serialized)
    return opf_dst


def optimize_reader_layout(staging_dir: Path, lang_spec: LanguageSpec) -> List[str]:
    """Normalize <div> body paragraphs to <p> and fix hardcoded margin:0 / 0.8rem CSS."""
    modified: List[str] = []
    opf_rel, content_dir = locate_opf(staging_dir)
    tree = ET.parse(staging_dir / opf_rel)
    root = tree.getroot()

    div_open_re = re.compile(
        r'<div(\b[^>]*class=["\'][^"\']*\b(?:item|calibre\d*|para|paragraph)\b[^"\']*["\'][^>]*)>((?:(?!</?div\b).)*?)</div>',
        re.IGNORECASE | re.DOTALL,
    )

    for elem in root.iter():
        if elem.tag.split("}", 1)[-1] != "item":
            continue
        href = elem.attrib.get("href", "")
        media_type = elem.attrib.get("media-type", "")
        rel = join_epub_path(content_dir, href)
        path = staging_dir / rel
        if not path.is_file():
            continue

        if media_type == "application/xhtml+xml":
            text = path.read_text(encoding="utf-8")
            updated = div_open_re.sub(r"<p\1>\2</p>", text)
            if updated != text:
                path.write_text(updated, encoding="utf-8")
                modified.append(rel)
        elif media_type == "text/css":
            css = path.read_text(encoding="utf-8")
            updated = rewrite_scoped_layout_css(css)
            if lang_spec.short_code == "zh" and "text-indent" not in updated:
                updated += "\np { text-indent: 2em; }\n"
            if updated != css:
                path.write_text(updated, encoding="utf-8")
                modified.append(rel)

    return modified


def _inject_bilingual_css(staging_dir: Path, opf_rel: str, content_dir: str) -> None:
    opf_path = staging_dir / opf_rel
    _register_opf_namespaces()
    tree = ET.parse(opf_path)
    root = tree.getroot()

    css_items: List[Path] = []
    xhtml_items: List[Path] = []
    manifest_elem = None

    for elem in root.iter():
        local = elem.tag.split("}", 1)[-1]
        if local == "manifest":
            manifest_elem = elem
        elif local == "item":
            href = elem.attrib.get("href", "")
            mt = elem.attrib.get("media-type", "")
            rel = join_epub_path(content_dir, href)
            if mt == "text/css":
                css_items.append(staging_dir / rel)
            elif mt == "application/xhtml+xml" and "nav" not in elem.attrib.get("properties", "").split():
                xhtml_items.append(staging_dir / rel)

    if css_items:
        for target_css in css_items:
            if not target_css.is_file():
                continue
            existing = target_css.read_text(encoding="utf-8", errors="replace")
            if ".translated" not in existing:
                target_css.write_text(existing + BILINGUAL_CSS_RULE, encoding="utf-8")
        return

    # No CSS existed: create Styles/bilingual.css, register in manifest, and link in XHTML heads.
    css_rel_from_opf = "Styles/bilingual.css"
    css_abs = (staging_dir / content_dir / css_rel_from_opf) if content_dir else (staging_dir / css_rel_from_opf)
    css_abs.parent.mkdir(parents=True, exist_ok=True)
    css_abs.write_text(BILINGUAL_CSS_RULE.lstrip(), encoding="utf-8")

    if manifest_elem is not None:
        ET.SubElement(
            manifest_elem,
            f"{{{OPF_NS}}}item",
            {
                "id": "bilingual-css",
                "href": css_rel_from_opf,
                "media-type": "text/css",
            },
        )
        opf_path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))

    for xhtml in xhtml_items:
        if not xhtml.is_file():
            continue
        rel_href = posixpath.relpath(
            css_abs.relative_to(staging_dir).as_posix(),
            xhtml.parent.relative_to(staging_dir).as_posix(),
        )
        text = xhtml.read_text(encoding="utf-8")
        if rel_href not in text and "</head>" in text:
            link_tag = f'  <link rel="stylesheet" type="text/css" href="{rel_href}"/>\n</head>'
            xhtml.write_text(text.replace("</head>", link_tag, 1), encoding="utf-8")


def _inject_cjk_typography_css(
    staging_dir: Path,
    opf_rel: str,
    content_dir: str,
    lang_spec: LanguageSpec,
) -> None:
    opf_path = staging_dir / opf_rel
    _register_opf_namespaces()
    tree = ET.parse(opf_path)
    root = tree.getroot()

    css_items: List[Path] = []
    xhtml_items: List[Path] = []
    manifest_elem = None
    existing_ids = set()

    for elem in root.iter():
        local = elem.tag.split("}", 1)[-1]
        if local == "manifest":
            manifest_elem = elem
        elif local == "item":
            item_id = elem.attrib.get("id", "")
            if item_id:
                existing_ids.add(item_id)
            href = elem.attrib.get("href", "")
            mt = elem.attrib.get("media-type", "")
            rel = join_epub_path(content_dir, href)
            if mt == "text/css":
                css_items.append(staging_dir / rel)
            elif mt == "application/xhtml+xml" and "nav" not in elem.attrib.get("properties", "").split():
                xhtml_items.append(staging_dir / rel)

    if css_items:
        for target_css in css_items:
            if not target_css.is_file():
                continue
            existing = target_css.read_text(encoding="utf-8", errors="replace")
            updated = apply_cjk_typography_css(existing, lang_spec)
            if updated != existing:
                target_css.write_text(updated, encoding="utf-8")
        return

    css_rel_from_opf = "Styles/cjk_typography.css"
    css_abs = (staging_dir / content_dir / css_rel_from_opf) if content_dir else (staging_dir / css_rel_from_opf)
    css_abs.parent.mkdir(parents=True, exist_ok=True)
    css_abs.write_text(build_cjk_typography_css("", lang_spec).lstrip(), encoding="utf-8")

    if manifest_elem is not None and "cjk-typography-css" not in existing_ids:
        ET.SubElement(
            manifest_elem,
            f"{{{OPF_NS}}}item",
            {
                "id": "cjk-typography-css",
                "href": css_rel_from_opf,
                "media-type": "text/css",
            },
        )
        opf_path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))

    for xhtml in xhtml_items:
        if not xhtml.is_file():
            continue
        rel_href = posixpath.relpath(
            css_abs.relative_to(staging_dir).as_posix(),
            xhtml.parent.relative_to(staging_dir).as_posix(),
        )
        text = xhtml.read_text(encoding="utf-8")
        if rel_href not in text and "</head>" in text:
            link_tag = f'  <link rel="stylesheet" type="text/css" href="{rel_href}"/>\n</head>'
            xhtml.write_text(text.replace("</head>", link_tag, 1), encoding="utf-8")


def package_epub(
    work_dir: Path,
    source_path: Path,
    target_lang: str,
    mode: OutputMode,
    output_dir: Path,
    explicit_output: Optional[str] = None,
    optimize_layout: bool = False,
    overwrite: bool = True,
    cjk_typography: bool = True,
) -> Path:
    """Build clean _staging/, overlay _translated/, inject CSS/layout fixes, and ZIP as valid ePub."""
    work_root = work_dir.resolve()
    lang_spec = normalize_language(target_lang)
    output_path = build_output_path(source_path, lang_spec, mode, output_dir, explicit_output)

    if output_path.exists():
        if not overwrite:
            raise EpubError(f"Output file already exists: {output_path}")
        output_path.unlink()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    staging_dir = work_root / "_staging"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    opf_rel, content_dir = locate_opf(work_root)

    # Copy only ePub content entries from work_root (never _translated, _staging, .py/.md/.log/.txt).
    top_entries = ["mimetype", "META-INF"]
    for child in work_root.iterdir():
        if child.name.startswith(_FORBIDDEN_DIR_PREFIXES):
            continue
        if child.is_file() and child.suffix.lower() in _FORBIDDEN_EXTENSIONS:
            continue
        if child.name not in top_entries:
            top_entries.append(child.name)

    for entry in top_entries:
        src = work_root / entry
        dst = staging_dir / entry
        if not src.exists():
            continue
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)

    # Overlay _translated/ excluding style_profile.md and forbidden artifacts.
    translated_dir = work_root / "_translated"
    if translated_dir.is_dir():
        for src in translated_dir.rglob("*"):
            if src.is_dir():
                continue
            rel = src.relative_to(translated_dir)
            if rel.name == "style_profile.md" or src.suffix.lower() in _FORBIDDEN_EXTENSIONS:
                continue
            if any(part.startswith(_FORBIDDEN_DIR_PREFIXES) for part in rel.parts):
                continue
            dst = staging_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    if mode == OutputMode.BILINGUAL:
        _inject_bilingual_css(staging_dir, opf_rel, content_dir)

    if optimize_layout:
        optimize_reader_layout(staging_dir, lang_spec)

    if mode == OutputMode.PURE and cjk_typography and is_chinese_lang(lang_spec):
        _inject_cjk_typography_css(staging_dir, opf_rel, content_dir, lang_spec)

    # Strip any stray forbidden artifacts before zipping.
    for path in list(staging_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in _FORBIDDEN_EXTENSIONS:
            path.unlink()

    mimetype_file = staging_dir / "mimetype"
    if not mimetype_file.is_file():
        mimetype_file.write_text("application/epub+zip", encoding="ascii")

    # Package ZIP with mimetype first and uncompressed (ZIP_STORED).
    with zipfile.ZipFile(output_path, "w") as zf:
        zf.write(mimetype_file, "mimetype", compress_type=zipfile.ZIP_STORED)
        for path in sorted(staging_dir.rglob("*")):
            if path.is_dir():
                continue
            arcname = path.relative_to(staging_dir).as_posix()
            if arcname == "mimetype":
                continue
            zf.write(path, arcname, compress_type=zipfile.ZIP_DEFLATED)

    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise EpubError(f"Packaged ePub is missing or empty: {output_path}")

    return output_path
