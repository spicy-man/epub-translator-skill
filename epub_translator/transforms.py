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

from .epub_io import (
    DC_NS,
    OPF_NS,
    join_epub_path,
    locate_opf,
    parse_xml_file,
    read_xml_text,
    rewrite_scoped_layout_css,
)
from .naming import build_output_path, normalize_language
from .types import EpubError, LanguageSpec, OutputMode
from .typography import apply_cjk_typography_css, build_cjk_typography_css, is_chinese_lang

BILINGUAL_CSS_RULE = (
    "\n/* Bilingual translation styles */\n"
    ".translated { color: #555555; font-size: 0.95em; margin-top: 0.2em; }\n"
)

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
_DOCTYPE_RE = re.compile(r"<!DOCTYPE\b[^>]*>", re.IGNORECASE)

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
    xml_text = read_xml_text(opf_src)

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
        r'<div(\b[^>]*class=["\'][^"\']*\b(?:item|calibre\d*|para|paragraph)\b[^"\']*["\'][^>]*)>((?:(?!</?(?:div|p|h[1-6]|ul|ol|li|blockquote|pre|table|section|article|figure|hr)\b).)*?)</div>',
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
            text = read_xml_text(path)
            updated = div_open_re.sub(r"<p\1>\2</p>", text)
            if updated != text:
                path.write_text(updated, encoding="utf-8")
                modified.append(rel)
        elif media_type == "text/css":
            css = path.read_text(encoding="utf-8", errors="replace")
            updated = rewrite_scoped_layout_css(css)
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
        if local == "meta" and elem.attrib.get("property") == "rendition:layout":
            if (elem.text or "").strip().lower() == "pre-paginated":
                return
        elif local == "manifest":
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
        text = read_xml_text(xhtml)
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
        if local == "meta" and elem.attrib.get("property") == "rendition:layout":
            if (elem.text or "").strip().lower() == "pre-paginated":
                return
        elif local == "manifest":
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
                target_css.write_bytes(updated.encode("utf-8"))
        return

    css_rel_from_opf = "Styles/cjk_typography.css"
    css_abs = (staging_dir / content_dir / css_rel_from_opf) if content_dir else (staging_dir / css_rel_from_opf)
    css_abs.parent.mkdir(parents=True, exist_ok=True)
    css_abs.write_bytes(build_cjk_typography_css("", lang_spec).lstrip().encode("utf-8"))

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
        text = read_xml_text(xhtml)
        if rel_href not in text and "</head>" in text:
            link_tag = f'  <link rel="stylesheet" type="text/css" href="{rel_href}"/>\n</head>'
            xhtml.write_text(text.replace("</head>", link_tag, 1), encoding="utf-8")


def _has_translated_class(elem: ET.Element) -> bool:
    return "translated" in elem.attrib.get("class", "").split()


def _strip_translated_class(elem: ET.Element) -> None:
    classes = [c for c in elem.attrib.get("class", "").split() if c != "translated"]
    if classes:
        elem.attrib["class"] = " ".join(classes)
    else:
        elem.attrib.pop("class", None)


def _derive_pure_children(parent: ET.Element) -> bool:
    changed = False
    children = list(parent)
    i = 0
    while i < len(children):
        child = children[i]
        if (
            i + 1 < len(children)
            and _has_translated_class(children[i + 1])
            and not _has_translated_class(child)
        ):
            orig = child
            trans = children[i + 1]

            if "id" in orig.attrib and "id" not in trans.attrib:
                trans.attrib["id"] = orig.attrib["id"]

            epub_type_key = f"{{{EPUB_NS}}}type"
            if epub_type_key in orig.attrib and epub_type_key not in trans.attrib:
                trans.attrib[epub_type_key] = orig.attrib[epub_type_key]

            orig_classes = [c for c in orig.attrib.get("class", "").split() if c != "translated"]
            trans_classes = [c for c in trans.attrib.get("class", "").split() if c != "translated"]
            if orig_classes and not trans_classes:
                trans.attrib["class"] = " ".join(orig_classes)
            elif trans_classes:
                trans.attrib["class"] = " ".join(trans_classes)
            else:
                trans.attrib.pop("class", None)

            trans_ids = {e.attrib["id"] for e in trans.iter() if e.attrib.get("id")}
            missing_desc_ids: List[str] = []
            for desc in orig.iter():
                if desc is orig:
                    continue
                did = desc.attrib.get("id")
                if did and did not in trans_ids and did not in missing_desc_ids:
                    missing_desc_ids.append(did)
            if missing_desc_ids:
                a_tag = f"{{{XHTML_NS}}}a" if trans.tag.startswith(f"{{{XHTML_NS}}}") else "a"
                leading_text = trans.text
                trans.text = None
                for idx, did in enumerate(missing_desc_ids):
                    anchor = ET.Element(a_tag, {"id": did})
                    if idx == len(missing_desc_ids) - 1:
                        anchor.tail = leading_text
                    trans.insert(idx, anchor)

            _derive_pure_children(trans)
            parent.remove(orig)
            changed = True
            i += 2
            continue

        if _has_translated_class(child):
            _strip_translated_class(child)
            changed = True
        if _derive_pure_children(child):
            changed = True
        i += 1
    return changed


def derive_pure_xhtml_from_bilingual(xhtml_path: Path) -> bool:
    """Strip original-language blocks paired with .translated siblings, preserving ids and classes."""
    raw_text = read_xml_text(xhtml_path)
    root = parse_xml_file(xhtml_path)
    if not _derive_pure_children(root):
        return False

    if root.tag.startswith(f"{{{XHTML_NS}}}"):
        ET.register_namespace("", XHTML_NS)
    ET.register_namespace("epub", EPUB_NS)
    serialized = ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")

    doctype_match = _DOCTYPE_RE.search(raw_text[:512])
    if doctype_match and "<!DOCTYPE" not in serialized[:512]:
        decl_end = serialized.find("?>")
        if decl_end != -1:
            serialized = (
                serialized[: decl_end + 2]
                + "\n"
                + doctype_match.group(0)
                + "\n"
                + serialized[decl_end + 2 :].lstrip("\r\n")
            )

    xhtml_path.write_bytes(serialized.encode("utf-8"))
    return True


def _derive_pure_staging_from_bilingual(
    staging_dir: Path,
    opf_rel: str,
    content_dir: str,
    lang_spec: LanguageSpec,
) -> None:
    opf_path = staging_dir / opf_rel
    _register_opf_namespaces()
    tree = ET.parse(opf_path)
    root = tree.getroot()

    bilingual_suffix = f"（{lang_spec.bilingual_edition_label}）"
    pure_suffix = f"（{lang_spec.pure_edition_label}）"
    opf_changed = False

    titles = [e for e in root.iter(f"{{{DC_NS}}}title")]
    if titles and titles[0].text and titles[0].text.endswith(bilingual_suffix):
        titles[0].text = titles[0].text[: -len(bilingual_suffix)] + pure_suffix
        opf_changed = True

    bilingual_id_suffix = f"-{lang_spec.short_code}-bilingual"
    pure_id_suffix = f"-{lang_spec.short_code}"
    for ident in root.iter(f"{{{DC_NS}}}identifier"):
        val = (ident.text or "").strip()
        if val.endswith(bilingual_id_suffix):
            ident.text = val[: -len(bilingual_id_suffix)] + pure_id_suffix
            opf_changed = True

    if opf_changed:
        opf_path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))

    for elem in root.iter():
        if elem.tag.split("}", 1)[-1] != "item":
            continue
        if elem.attrib.get("media-type", "") != "application/xhtml+xml":
            continue
        if "nav" in elem.attrib.get("properties", "").split():
            continue
        rel = join_epub_path(content_dir, elem.attrib.get("href", ""))
        xhtml_path = staging_dir / rel
        if xhtml_path.is_file():
            derive_pure_xhtml_from_bilingual(xhtml_path)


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
    derive_from_bilingual: bool = False,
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

    if mode == OutputMode.PURE and derive_from_bilingual:
        _derive_pure_staging_from_bilingual(staging_dir, opf_rel, content_dir, lang_spec)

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
