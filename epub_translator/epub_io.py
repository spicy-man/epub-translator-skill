"""Pure-Python ePub unpacking, OPF inspection, layout detection, and batch planning."""

from __future__ import annotations

import codecs
import html.entities
import json
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

from .types import (
    BatchAssignment,
    BatchPlan,
    EpubError,
    EpubInspection,
    EpubMetadata,
    LargeBookInfo,
    LayoutIssue,
    SpineItem,
    SpineRole,
)
from .typography import analyze_css

CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
ENC_NS = "http://www.w3.org/2001/04/xmlenc#"

_XML_DECL_ENCODING_RE = re.compile(
    rb'<\?xml[^>]+encoding=["\']([^"\']+)["\']', re.IGNORECASE
)
_META_CHARSET_RE = re.compile(
    rb'charset\s*=\s*["\']?([A-Za-z0-9._-]+)', re.IGNORECASE
)
_XML_BUILTIN_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}
_NAMED_ENTITY_RE = re.compile(r"&([A-Za-z][A-Za-z0-9]+);")
_FRONTMATTER_STEM_RE = re.compile(
    r"(?:^|[^a-z])(?:(?:back)?cover|title|halftitle|copyright|copy|dedication|ded|"
    r"epigraph|epi|toc|cont|contents|nav|about|praise|alsoby|acknowledg[a-z]*|"
    r"colophon|frontmatter|imprint|part|pt)(?:\d*$|[^a-z])",
    re.IGNORECASE,
)
_OPENING_SAMPLE_MAX_PARAS = 3
_OPENING_SAMPLE_MAX_CHARS = 1500


def _replace_html_named_entities(text: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in _XML_BUILTIN_ENTITIES:
            return match.group(0)
        resolved = html.entities.html5.get(f"{name};")
        if resolved is None:
            return match.group(0)
        return "".join(f"&#{ord(ch)};" for ch in resolved)

    return _NAMED_ENTITY_RE.sub(_sub, text)


def read_xml_text(path: Path) -> str:
    """Read an XML/XHTML file honoring BOM, XML encoding declaration, or meta charset."""
    raw = path.read_bytes()
    encoding = "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    else:
        match = _XML_DECL_ENCODING_RE.search(raw[:256]) or _META_CHARSET_RE.search(raw[:1024])
        if match:
            cand = match.group(1).decode("ascii", errors="ignore").strip()
            try:
                codecs.lookup(cand)
                encoding = cand
            except LookupError:
                encoding = "utf-8"
    return raw.decode(encoding, errors="replace")


def parse_xml_text(raw_text: str) -> ET.Element:
    """Parse XML/XHTML text, resolving EPUB 2 HTML5 named entities safely."""
    return ET.fromstring(_replace_html_named_entities(raw_text))


def parse_xml_file(path: Path) -> ET.Element:
    """Read and parse an XML/XHTML file with declared encoding and HTML5 entity support."""
    return parse_xml_text(read_xml_text(path))
_DIV_PARA_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\b(?:item|calibre\d*|para|paragraph)\b[^"\']*["\'][^>]*>',
    re.IGNORECASE,
)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_RULE_BLOCK_RE = re.compile(r"([^{}@]+?)\{([^{}]*)\}", re.DOTALL)
_CSS_PARA_SELECTOR_RE = re.compile(
    r"^(?:p|div\.(?:item|calibre\d*|para|paragraph))(?:\.(?:item|calibre\d*|para|paragraph))?$",
    re.IGNORECASE,
)
_CSS_BASE_FONT_SELECTOR_RE = re.compile(
    r"^(?:html|body|p|div\.(?:item|calibre\d*|para|paragraph))(?:\.(?:item|calibre\d*|para|paragraph))?$",
    re.IGNORECASE,
)
_CSS_MARGIN_ZERO_DECL_RE = re.compile(
    r"(margin\s*:\s*)0(?:px|em|rem|pt)?(\s*;|\s*$)",
    re.IGNORECASE,
)
_CSS_SMALL_FONT_DECL_RE = re.compile(
    r"(font-size\s*:\s*)0?\.[0-8]\d*\s*rem(\s*;|\s*$)",
    re.IGNORECASE,
)


def _selector_group_matches(raw_selector: str, pattern: re.Pattern[str]) -> bool:
    cleaned = _CSS_COMMENT_RE.sub("", raw_selector).strip()
    if not cleaned:
        return False
    parts = [part.strip() for part in cleaned.split(",") if part.strip()]
    return bool(parts) and all(pattern.match(part) for part in parts)


def has_css_margin_zero(css_text: str) -> bool:
    for match in _CSS_RULE_BLOCK_RE.finditer(css_text):
        if _selector_group_matches(match.group(1), _CSS_PARA_SELECTOR_RE) and _CSS_MARGIN_ZERO_DECL_RE.search(match.group(2)):
            return True
    return False


def has_css_small_font(css_text: str) -> bool:
    for match in _CSS_RULE_BLOCK_RE.finditer(css_text):
        if _selector_group_matches(match.group(1), _CSS_BASE_FONT_SELECTOR_RE) and _CSS_SMALL_FONT_DECL_RE.search(match.group(2)):
            return True
    return False


def rewrite_scoped_layout_css(css_text: str) -> str:
    def _replace_block(match: re.Match[str]) -> str:
        selector, body = match.group(1), match.group(2)
        updated_body = body
        if _selector_group_matches(selector, _CSS_PARA_SELECTOR_RE):
            updated_body = _CSS_MARGIN_ZERO_DECL_RE.sub(r"\g<1>6pt 0 0\2", updated_body)
        if _selector_group_matches(selector, _CSS_BASE_FONT_SELECTOR_RE):
            updated_body = _CSS_SMALL_FONT_DECL_RE.sub(r"\g<1>1em\2", updated_body)
        return f"{selector}{{{updated_body}}}"

    return _CSS_RULE_BLOCK_RE.sub(_replace_block, css_text)

_TOC_STEM_RE = re.compile(
    r"^(?:toc|cont|contents|table[-_]?of[-_]?contents|bundle[-_]?content|nav)\d*$",
    re.IGNORECASE,
)
_BACKMATTER_STEM_RE = re.compile(
    r"(?:^|[-_.])(?:notes?|endnotes?|footnotes?|sources?|biblio(?:graphy)?|references?|works[-_]?cited|further[-_]?reading)(?:[-_.]?\d*)$",
    re.IGNORECASE,
)
_INDEX_STEM_RE = re.compile(r"(?:^|[-_.])index[a-z0-9]*$", re.IGNORECASE)
LARGE_BOOK_SPINE_THRESHOLD = 30
LARGE_BOOK_BYTES_THRESHOLD = 1_500_000
OVERSIZED_CHAPTER_BYTES = 200_000
_BODY_EPUB_TYPES = {
    "bodymatter",
    "chapter",
    "part",
    "prologue",
    "epilogue",
}
_BACKMATTER_EPUB_TYPES = {
    "notes",
    "endnotes",
    "rearnotes",
    "footnotes",
    "bibliography",
    "index",
    "glossary",
}
_OPS_TYPE_ATTR = "{http://www.idpf.org/2007/ops}type"
_UNPACK_STAMP_NAME = ".unpack_stamp.json"


def parse_guide_roles(root: ET.Element, content_dir: str) -> Dict[str, str]:
    """Extract OPF <guide><reference type=... href=...> mapped to normalized rel_path."""
    roles: Dict[str, str] = {}
    for elem in root.iter():
        local = elem.tag.split("}", 1)[-1]
        if local == "reference":
            ref_type = (elem.attrib.get("type") or "").strip().lower()
            href = (elem.attrib.get("href") or "").strip()
            if ref_type and href:
                roles[join_epub_path(content_dir, href)] = ref_type
    return roles


def classify_spine_role(
    rel_path: str,
    abs_path: Path,
    spine_index: int,
    spine_total: int,
    toc_xhtml: Optional[str],
    guide_roles: Dict[str, str],
) -> SpineRole:
    """Classify a spine XHTML document as toc, backmatter, or body."""
    if toc_xhtml and rel_path == toc_xhtml:
        return SpineRole.TOC
    guide_type = guide_roles.get(rel_path, "")
    if guide_type == "toc":
        return SpineRole.TOC

    stem = posixpath.splitext(posixpath.basename(rel_path))[0]
    if _TOC_STEM_RE.match(stem):
        return SpineRole.TOC

    xhtml_root: Optional[ET.Element] = None
    if abs_path.is_file():
        try:
            xhtml_root = parse_xml_file(abs_path)
        except ET.ParseError:
            xhtml_root = None

    if xhtml_root is not None:
        for elem in xhtml_root.iter():
            local = elem.tag.split("}", 1)[-1].lower()
            ops_types = set(elem.attrib.get(_OPS_TYPE_ATTR, "").lower().split())
            if local in ("nav", "section") and "toc" in ops_types:
                return SpineRole.TOC

    if guide_type in {"notes", "bibliography", "index", "glossary", "endnotes"}:
        return SpineRole.BACKMATTER
    if _BACKMATTER_STEM_RE.search(stem):
        return SpineRole.BACKMATTER

    # Avoid matching Calibre's index_split_* body files.
    if not stem.lower().startswith("index_split") and _INDEX_STEM_RE.search(stem):
        if spine_index > 0 and spine_index >= spine_total // 2:
            return SpineRole.BACKMATTER
        if xhtml_root is not None:
            for elem in xhtml_root.iter():
                local = elem.tag.split("}", 1)[-1].lower()
                if local in ("h1", "h2", "h3", "title"):
                    heading_txt = "".join(elem.itertext()).strip().lower()
                    if heading_txt == "index":
                        return SpineRole.BACKMATTER
                    if local in ("h1", "h2", "h3") and heading_txt:
                        break

    if xhtml_root is not None:
        all_ops_types = set()
        for elem in xhtml_root.iter():
            all_ops_types.update(elem.attrib.get(_OPS_TYPE_ATTR, "").lower().split())
        if (all_ops_types & _BACKMATTER_EPUB_TYPES) and not (all_ops_types & _BODY_EPUB_TYPES):
            return SpineRole.BACKMATTER

    return SpineRole.BODY


def _classify_size(size_bytes: int) -> str:
    if size_bytes < 30_000:
        return "small"
    if size_bytes <= 80_000:
        return "medium"
    return "large"


def join_epub_path(content_dir: str, href: str) -> str:
    clean_href = unquote(href.split("#", 1)[0].split("?", 1)[0]).lstrip("/")
    if not content_dir:
        return posixpath.normpath(clean_href)
    return posixpath.normpath(posixpath.join(content_dir, clean_href))


def _source_fingerprint(source_path: Path) -> Dict[str, object]:
    stat = source_path.stat()
    return {
        "source_path": str(source_path.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _can_reuse_unpacked(source_path: Path, work_dir: Path) -> bool:
    if not source_path.is_file() or source_path.suffix.lower() != ".epub":
        return False
    work_root = work_dir.resolve()
    stamp_path = work_root / _UNPACK_STAMP_NAME
    if not stamp_path.is_file() or not (work_root / "META-INF" / "container.xml").is_file():
        return False
    try:
        recorded = json.loads(stamp_path.read_text(encoding="utf-8"))
        if recorded != _source_fingerprint(source_path):
            return False
        opf_rel, _ = locate_opf(work_root)
        return (work_root / opf_rel).is_file()
    except (OSError, json.JSONDecodeError, ET.ParseError, EpubError):
        return False


def unpack_epub(source_path: Path, work_dir: Path) -> Path:
    if not source_path.is_file():
        raise EpubError(f"File not found: {source_path}")
    if source_path.suffix.lower() != ".epub":
        raise EpubError(f"Not an ePub file: {source_path}")

    work_dir.mkdir(parents=True, exist_ok=True)
    work_root = work_dir.resolve()
    try:
        with zipfile.ZipFile(source_path, "r") as zf:
            for member in zf.infolist():
                target = (work_root / member.filename).resolve()
                if work_root != target and work_root not in target.parents:
                    raise EpubError(f"Unsafe ZIP entry path: {member.filename}")
                zf.extract(member, work_root)
    except zipfile.BadZipFile as exc:
        raise EpubError(f"Failed to extract ePub (corrupted ZIP): {source_path}") from exc

    container = work_root / "META-INF" / "container.xml"
    if not container.is_file():
        raise EpubError("Invalid ePub: missing META-INF/container.xml")

    _check_drm(work_root)
    (work_root / _UNPACK_STAMP_NAME).write_text(
        json.dumps(_source_fingerprint(source_path), ensure_ascii=False),
        encoding="utf-8",
    )
    return work_root


def _check_drm(work_dir: Path) -> None:
    enc_path = work_dir / "META-INF" / "encryption.xml"
    if not enc_path.is_file():
        return
    try:
        tree = ET.parse(enc_path)
    except ET.ParseError:
        return
    root = tree.getroot()
    for elem in root.iter():
        if elem.tag.endswith("CipherReference"):
            uri = elem.attrib.get("URI", "").lower()
            if uri.endswith((".xhtml", ".html", ".htm")):
                raise EpubError(
                    f"This ePub appears to be DRM-protected (encrypted XHTML: {uri})"
                )


def locate_opf(work_dir: Path) -> Tuple[str, str]:
    container_path = work_dir / "META-INF" / "container.xml"
    if not container_path.is_file():
        raise EpubError("Invalid ePub: missing META-INF/container.xml")
    tree = ET.parse(container_path)
    root = tree.getroot()
    for elem in root.iter():
        if elem.tag.endswith("rootfile"):
            full_path = elem.attrib.get("full-path")
            if full_path:
                opf_rel = posixpath.normpath(unquote(full_path))
                parent = posixpath.dirname(opf_rel)
                return opf_rel, parent
    raise EpubError("Invalid container.xml: no <rootfile full-path=...> found")


def is_valid_translated_file(path: Path, *, expected_root: str) -> bool:
    """Return True if a checkpoint file exists, is non-empty valid XML, and matches expected root tag."""
    if not path.is_file():
        return False
    raw = read_xml_text(path)
    if not raw.strip():
        return False
    try:
        root = parse_xml_text(raw)
    except ET.ParseError:
        return False
    return root.tag.split("}", 1)[-1].lower() == expected_root


def inspect_epub(
    source_path: Path,
    work_dir: Path,
    *,
    force_unpack: bool = False,
) -> EpubInspection:
    if not force_unpack and _can_reuse_unpacked(source_path, work_dir):
        work_root = work_dir.resolve()
    else:
        work_root = unpack_epub(source_path, work_dir)
    opf_rel, content_dir = locate_opf(work_root)
    opf_abs = work_root / opf_rel
    if not opf_abs.is_file():
        raise EpubError(f"OPF file referenced by container.xml not found: {opf_rel}")

    tree = ET.parse(opf_abs)
    root = tree.getroot()

    metadata = _parse_metadata(root)
    is_fixed_layout = _detect_fixed_layout(root)
    guide_roles = parse_guide_roles(root, content_dir)

    manifest_by_id: Dict[str, Dict[str, str]] = {}
    toc_ncx: Optional[str] = None
    toc_ncx_item: Optional[Dict[str, str]] = None
    toc_xhtml: Optional[str] = None
    toc_xhtml_item: Optional[Dict[str, str]] = None
    css_files: List[str] = []

    for elem in root.iter():
        if elem.tag.endswith("}item") or elem.tag == "item":
            item_id = elem.attrib.get("id", "")
            href = elem.attrib.get("href", "")
            media_type = elem.attrib.get("media-type", "")
            props = elem.attrib.get("properties", "")
            if not item_id or not href:
                continue
            rel_path = join_epub_path(content_dir, href)
            item_info = {
                "id": item_id,
                "href": href,
                "rel_path": rel_path,
                "media_type": media_type,
                "properties": props,
            }
            manifest_by_id[item_id] = item_info
            if media_type == "application/x-dtbncx+xml":
                toc_ncx = rel_path
                toc_ncx_item = item_info
            if "nav" in props.split():
                toc_xhtml = rel_path
                toc_xhtml_item = item_info
            if media_type == "text/css":
                css_files.append(rel_path)

    translated_root = work_root / "_translated"
    spine: List[SpineItem] = []
    non_utf8_files: List[str] = []
    layout_issues: List[LayoutIssue] = []
    invalid_translated_files: List[str] = []

    spine_items_raw: List[Tuple[str, Dict[str, str]]] = []
    for elem in root.iter():
        if elem.tag.endswith("}itemref") or elem.tag == "itemref":
            idref = elem.attrib.get("idref", "")
            item = manifest_by_id.get(idref)
            if not item or item["media_type"] != "application/xhtml+xml":
                continue
            spine_items_raw.append((idref, item))

    spine_total = len(spine_items_raw)
    for spine_index, (idref, item) in enumerate(spine_items_raw):
        rel_path = item["rel_path"]
        abs_path = work_root / rel_path
        size_bytes = abs_path.stat().st_size if abs_path.is_file() else 0
        trans_path = translated_root / rel_path
        if trans_path.is_file():
            if is_valid_translated_file(trans_path, expected_root="html"):
                translated = True
            else:
                translated = False
                invalid_translated_files.append(rel_path)
        else:
            translated = False
        role = classify_spine_role(
            rel_path=rel_path,
            abs_path=abs_path,
            spine_index=spine_index,
            spine_total=spine_total,
            toc_xhtml=toc_xhtml,
            guide_roles=guide_roles,
        )
        spine.append(
            SpineItem(
                id=idref,
                href=item["href"],
                rel_path=rel_path,
                size_bytes=size_bytes,
                size_bucket=_classify_size(size_bytes),
                translated=translated,
                role=role,
            )
        )
        if abs_path.is_file():
            raw = abs_path.read_bytes()
            enc_match = _XML_DECL_ENCODING_RE.search(raw[:256])
            if enc_match:
                enc = enc_match.group(1).decode("ascii", errors="ignore").lower()
                if enc not in ("utf-8", "utf8"):
                    non_utf8_files.append(rel_path)
            text = read_xml_text(abs_path)
            if len(_DIV_PARA_RE.findall(text)) >= 2:
                layout_issues.append(
                    LayoutIssue(
                        code="DIV_PARAGRAPHS",
                        file=rel_path,
                        detail="Body paragraphs use <div> instead of <p>, breaking reader paragraph spacing controls.",
                    )
                )

    for css_rel in css_files:
        css_abs = work_root / css_rel
        if not css_abs.is_file():
            continue
        css_text = css_abs.read_text(encoding="utf-8", errors="replace")
        profile = analyze_css(css_text)
        if has_css_margin_zero(css_text) or profile.zero_margin_body_selectors:
            layout_issues.append(
                LayoutIssue(
                    code="CSS_MARGIN_ZERO",
                    file=css_rel,
                    detail="CSS hardcodes margin: 0 on body paragraph selector.",
                )
            )
        if has_css_small_font(css_text):
            layout_issues.append(
                LayoutIssue(
                    code="CSS_SMALL_FONT_SIZE",
                    file=css_rel,
                    detail="CSS sets a small base font-size (<= 0.89rem).",
                )
            )
        if profile.tight_line_height_selectors:
            sels = ", ".join(profile.tight_line_height_selectors)
            layout_issues.append(
                LayoutIssue(
                    code="CSS_TIGHT_LINE_HEIGHT",
                    file=css_rel,
                    detail=f"CSS sets tight line-height (< 1.45) on body selector(s): {sels}.",
                )
            )
        if profile.short_indent_body_selectors:
            sels = ", ".join(profile.short_indent_body_selectors)
            layout_issues.append(
                LayoutIssue(
                    code="CSS_SHORT_CJK_INDENT",
                    file=css_rel,
                    detail=f"CSS sets short paragraph text-indent (< 1.8em) on body selector(s): {sels}.",
                )
            )

    spine_rel_set = {s.rel_path for s in spine}
    nav_items: List[SpineItem] = []
    for nav_item, expected_root in ((toc_ncx_item, "ncx"), (toc_xhtml_item, "html")):
        if nav_item is None:
            continue
        nav_rel = nav_item["rel_path"]
        if nav_rel in spine_rel_set:
            continue
        nav_abs = work_root / nav_rel
        if not nav_abs.is_file():
            continue
        nav_trans = translated_root / nav_rel
        if nav_trans.is_file():
            if is_valid_translated_file(nav_trans, expected_root=expected_root):
                nav_translated = True
            else:
                nav_translated = False
                invalid_translated_files.append(nav_rel)
        else:
            nav_translated = False
        nav_size = nav_abs.stat().st_size
        nav_items.append(
            SpineItem(
                id=nav_item["id"],
                href=nav_item["href"],
                rel_path=nav_rel,
                size_bytes=nav_size,
                size_bucket=_classify_size(nav_size),
                translated=nav_translated,
                role=SpineRole.TOC,
            )
        )

    resumed_count = sum(1 for s in spine if s.translated) + sum(1 for n in nav_items if n.translated)
    has_style_profile = (translated_root / "style_profile.md").is_file()

    spine_count = len(spine)
    total_xhtml_bytes = sum(s.size_bytes for s in spine)
    oversized_files = [s.rel_path for s in spine if s.size_bytes > OVERSIZED_CHAPTER_BYTES]
    is_large_book = (
        spine_count >= LARGE_BOOK_SPINE_THRESHOLD
        or total_xhtml_bytes >= LARGE_BOOK_BYTES_THRESHOLD
        or bool(oversized_files)
    )
    recommended_max_workers = 6 if is_large_book else 3
    recommendations: List[str] = []
    if is_large_book:
        recommendations.extend(
            [
                "Use higher parallelism: python3 -m epub_translator plan <source> --max-workers 6",
                "Add a short key-term glossary to <work_dir>/_translated/style_profile.md",
                "Run python3 -m epub_translator review <source> --files <round_files> per round to avoid oversized full-book review output",
            ]
        )
        if oversized_files:
            recommendations.append(
                "Write >200KB chapters in chunks (append mode) to avoid output truncation"
            )
    large_book = LargeBookInfo(
        is_large_book=is_large_book,
        spine_count=spine_count,
        total_xhtml_bytes=total_xhtml_bytes,
        oversized_files=oversized_files,
        recommended_max_workers=recommended_max_workers,
        recommendations=recommendations,
    )

    opening_sample = _extract_opening_sample(work_root, spine)

    return EpubInspection(
        source_path=str(source_path.resolve()),
        work_dir=str(work_root),
        opf_path=opf_rel,
        content_dir=content_dir,
        metadata=metadata,
        spine=spine,
        toc_ncx=toc_ncx,
        toc_xhtml=toc_xhtml,
        css_files=css_files,
        is_fixed_layout=is_fixed_layout,
        non_utf8_files=non_utf8_files,
        layout_issues=layout_issues,
        resumed_count=resumed_count,
        has_style_profile=has_style_profile,
        large_book=large_book,
        nav_items=nav_items,
        invalid_translated_files=invalid_translated_files,
        opening_sample=opening_sample,
    )


def _extract_opening_sample(work_root: Path, spine: List[SpineItem]) -> List[str]:
    """Extract up to 3 prose paragraphs from the first substantive body chapter."""
    fallback: List[str] = []
    for item in spine:
        if item.role != SpineRole.BODY:
            continue
        stem = Path(item.rel_path).stem
        if _FRONTMATTER_STEM_RE.search(stem):
            continue
        abs_path = work_root / item.rel_path
        if not abs_path.is_file():
            continue
        try:
            root = parse_xml_file(abs_path)
        except (ET.ParseError, OSError):
            continue
        paras: List[str] = []
        for elem in root.iter():
            if elem.tag.split("}", 1)[-1].lower() != "p":
                continue
            if "translated" in elem.attrib.get("class", "").split():
                continue
            text = " ".join("".join(elem.itertext()).split())
            if len(text) >= 40:
                paras.append(text)
        long_paras = [p for p in paras if len(p) >= 80]
        if len(long_paras) >= 2:
            return _cap_sample(long_paras)
        if not fallback and paras:
            fallback = _cap_sample(paras)
    return fallback


def _cap_sample(paragraphs: List[str]) -> List[str]:
    selected: List[str] = []
    total = 0
    for para in paragraphs:
        if len(selected) >= _OPENING_SAMPLE_MAX_PARAS:
            break
        if selected and total + len(para) > _OPENING_SAMPLE_MAX_CHARS:
            break
        selected.append(para)
        total += len(para)
    return selected


def _parse_metadata(root: ET.Element) -> EpubMetadata:
    meta = EpubMetadata()
    for elem in root.iter():
        local = elem.tag.split("}", 1)[-1]
        text = (elem.text or "").strip()
        if elem.tag.startswith(f"{{{DC_NS}}}"):
            if local == "title" and text:
                meta.titles.append(text)
            elif local == "creator" and text:
                meta.creators.append(text)
            elif local == "language" and text and meta.language is None:
                meta.language = text
            elif local == "description" and text and meta.description is None:
                meta.description = text
            elif local == "subject" and text:
                meta.subjects.append(text)
            elif local == "identifier" and text:
                meta.identifiers.append(text)
        elif local == "meta" and elem.attrib.get("property") == "dcterms:modified" and text:
            meta.modified = text
    return meta


def _detect_fixed_layout(root: ET.Element) -> bool:
    for elem in root.iter():
        local = elem.tag.split("}", 1)[-1]
        if local != "meta":
            continue
        if (
            elem.attrib.get("property") == "rendition:layout"
            and (elem.text or "").strip().lower() == "pre-paginated"
        ):
            return True
        if (
            elem.attrib.get("name") == "fixed-layout"
            and elem.attrib.get("content", "").strip().lower() == "true"
        ):
            return True
    return False


def plan_batches(
    inspection: EpubInspection,
    max_workers: int = 3,
    max_files_per_worker: int = 3,
    max_bytes_per_worker: int = 200_000,
) -> BatchPlan:
    all_items = list(inspection.spine) + list(inspection.nav_items)
    skipped = [item.rel_path for item in all_items if item.translated]
    remaining = [item for item in all_items if not item.translated]

    size_summary = {"small": 0, "medium": 0, "large": 0}
    for item in remaining:
        size_summary[item.size_bucket] += 1

    if not remaining:
        return BatchPlan(
            remaining_count=0,
            skipped_files=skipped,
            size_summary=size_summary,
            mode="none",
            round_assignments=[],
            deferred_files=[],
            phase="done",
            phase_deferred_files=[],
        )

    phases = (
        ("body", [i for i in remaining if i.role == SpineRole.BODY]),
        ("backmatter", [i for i in remaining if i.role == SpineRole.BACKMATTER]),
        ("toc", [i for i in remaining if i.role == SpineRole.TOC]),
    )
    active_phase = "body"
    active_items: List[SpineItem] = []
    phase_deferred: List[str] = []
    found_active = False
    for phase_name, items in phases:
        if not found_active and items:
            active_phase = phase_name
            active_items = items
            found_active = True
        elif found_active:
            phase_deferred.extend(i.rel_path for i in items)

    if len(active_items) == 1:
        item = active_items[0]
        return BatchPlan(
            remaining_count=len(remaining),
            skipped_files=skipped,
            size_summary=size_summary,
            mode="direct",
            round_assignments=[
                BatchAssignment(
                    worker_index=1,
                    files=[item.rel_path],
                    total_bytes=item.size_bytes,
                )
            ],
            deferred_files=[],
            phase=active_phase,
            phase_deferred_files=phase_deferred,
        )

    worker_count = min(max_workers, len(active_items))
    buckets: List[BatchAssignment] = [
        BatchAssignment(worker_index=i + 1, files=[], total_bytes=0)
        for i in range(worker_count)
    ]
    deferred: List[str] = []

    for item in sorted(active_items, key=lambda x: x.size_bytes, reverse=True):
        eligible = [
            b
            for b in buckets
            if len(b.files) < max_files_per_worker
            and (not b.files or b.total_bytes + item.size_bytes <= max_bytes_per_worker)
        ]
        if not eligible:
            deferred.append(item.rel_path)
            continue
        target = min(eligible, key=lambda b: (b.total_bytes, len(b.files), b.worker_index))
        target.files.append(item.rel_path)
        target.total_bytes += item.size_bytes

    non_empty = [b for b in buckets if b.files]
    return BatchPlan(
        remaining_count=len(remaining),
        skipped_files=skipped,
        size_summary=size_summary,
        mode="parallel",
        round_assignments=non_empty,
        deferred_files=deferred,
        phase=active_phase,
        phase_deferred_files=phase_deferred,
    )
