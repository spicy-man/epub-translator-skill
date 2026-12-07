"""Pure-Python ePub unpacking, OPF inspection, layout detection, and batch planning."""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .types import (
    BatchAssignment,
    BatchPlan,
    EpubError,
    EpubInspection,
    EpubMetadata,
    LayoutIssue,
    SpineItem,
)

CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
ENC_NS = "http://www.w3.org/2001/04/xmlenc#"

_XML_DECL_ENCODING_RE = re.compile(
    rb'<\?xml[^>]+encoding=["\']([^"\']+)["\']', re.IGNORECASE
)
_DIV_PARA_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\b(?:item|calibre\d*|para|paragraph)\b[^"\']*["\'][^>]*>',
    re.IGNORECASE,
)
_CSS_MARGIN_ZERO_RE = re.compile(
    r"(?:^|[},])\s*(?:p|div\.(?:item|calibre\d*))\s*\{[^}]*margin\s*:\s*0(?:px|em|rem|pt)?\s*;",
    re.IGNORECASE | re.MULTILINE,
)
_CSS_SMALL_FONT_RE = re.compile(
    r"font-size\s*:\s*(0?\.[0-8]\d*)\s*rem\b",
    re.IGNORECASE,
)


def _classify_size(size_bytes: int) -> str:
    if size_bytes < 30_000:
        return "small"
    if size_bytes <= 80_000:
        return "medium"
    return "large"


def _join_epub_path(content_dir: str, href: str) -> str:
    clean_href = href.split("#", 1)[0]
    if not content_dir:
        return posixpath.normpath(clean_href)
    return posixpath.normpath(posixpath.join(content_dir, clean_href))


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
                opf_rel = posixpath.normpath(full_path)
                parent = posixpath.dirname(opf_rel)
                return opf_rel, parent
    raise EpubError("Invalid container.xml: no <rootfile full-path=...> found")


def inspect_epub(source_path: Path, work_dir: Path) -> EpubInspection:
    work_root = unpack_epub(source_path, work_dir)
    opf_rel, content_dir = locate_opf(work_root)
    opf_abs = work_root / opf_rel
    if not opf_abs.is_file():
        raise EpubError(f"OPF file referenced by container.xml not found: {opf_rel}")

    tree = ET.parse(opf_abs)
    root = tree.getroot()

    metadata = _parse_metadata(root)
    is_fixed_layout = _detect_fixed_layout(root)

    manifest_by_id: Dict[str, Dict[str, str]] = {}
    toc_ncx: Optional[str] = None
    toc_xhtml: Optional[str] = None
    css_files: List[str] = []

    for elem in root.iter():
        if elem.tag.endswith("}item") or elem.tag == "item":
            item_id = elem.attrib.get("id", "")
            href = elem.attrib.get("href", "")
            media_type = elem.attrib.get("media-type", "")
            props = elem.attrib.get("properties", "")
            if not item_id or not href:
                continue
            rel_path = _join_epub_path(content_dir, href)
            manifest_by_id[item_id] = {
                "id": item_id,
                "href": href,
                "rel_path": rel_path,
                "media_type": media_type,
                "properties": props,
            }
            if media_type == "application/x-dtbncx+xml":
                toc_ncx = rel_path
            if "nav" in props.split():
                toc_xhtml = rel_path
            if media_type == "text/css":
                css_files.append(rel_path)

    translated_root = work_root / "_translated"
    spine: List[SpineItem] = []
    non_utf8_files: List[str] = []
    layout_issues: List[LayoutIssue] = []

    for elem in root.iter():
        if elem.tag.endswith("}itemref") or elem.tag == "itemref":
            idref = elem.attrib.get("idref", "")
            item = manifest_by_id.get(idref)
            if not item or item["media_type"] != "application/xhtml+xml":
                continue
            rel_path = item["rel_path"]
            abs_path = work_root / rel_path
            size_bytes = abs_path.stat().st_size if abs_path.is_file() else 0
            translated = (translated_root / rel_path).is_file()
            spine.append(
                SpineItem(
                    id=idref,
                    href=item["href"],
                    rel_path=rel_path,
                    size_bytes=size_bytes,
                    size_bucket=_classify_size(size_bytes),
                    translated=translated,
                )
            )
            if abs_path.is_file():
                raw = abs_path.read_bytes()
                enc_match = _XML_DECL_ENCODING_RE.search(raw[:256])
                if enc_match:
                    enc = enc_match.group(1).decode("ascii", errors="ignore").lower()
                    if enc not in ("utf-8", "utf8"):
                        non_utf8_files.append(rel_path)
                text = raw.decode("utf-8", errors="replace")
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
        if _CSS_MARGIN_ZERO_RE.search(css_text):
            layout_issues.append(
                LayoutIssue(
                    code="CSS_MARGIN_ZERO",
                    file=css_rel,
                    detail="CSS hardcodes margin: 0 on body paragraph selector.",
                )
            )
        if _CSS_SMALL_FONT_RE.search(css_text):
            layout_issues.append(
                LayoutIssue(
                    code="CSS_SMALL_FONT_SIZE",
                    file=css_rel,
                    detail="CSS sets a small base font-size (<= 0.89rem).",
                )
            )

    resumed_count = sum(1 for s in spine if s.translated)
    has_style_profile = (translated_root / "style_profile.md").is_file()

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
    )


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
    skipped = [item.rel_path for item in inspection.spine if item.translated]
    remaining = [item for item in inspection.spine if not item.translated]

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
        )

    if len(remaining) == 1:
        item = remaining[0]
        return BatchPlan(
            remaining_count=1,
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
        )

    worker_count = min(max_workers, len(remaining))
    buckets: List[BatchAssignment] = [
        BatchAssignment(worker_index=i + 1, files=[], total_bytes=0)
        for i in range(worker_count)
    ]
    deferred: List[str] = []

    for item in sorted(remaining, key=lambda x: x.size_bytes, reverse=True):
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
    )
