"""Heading extraction, italicized title tracking, and cross-file consistency review."""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .epub_io import classify_spine_role, locate_opf, parse_guide_roles
from .naming import normalize_language
from .types import (
    FileReview,
    HeadingEntry,
    ItalicVariant,
    LintIssue,
    OutputMode,
    ReviewReport,
    SpineRole,
)

_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_HEADING_CLASS_RE = re.compile(
    r"^(?:h[1-6]|h\d+title|title|chapter[-_]?title|section[-_]?title|part[-_]?title|"
    r"subhead(?:ing)?|subtitle|heading|head\d*|ct|cn)$",
    re.IGNORECASE,
)
_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote"}
_PAIR_BLOCK_TAGS = {"p", "li", "blockquote", "dd", "td", "h1", "h2", "h3", "h4", "h5", "h6"}
_PUNCT_STRIP_RE = re.compile(r"[:：\-—–.·•“”‘’\"'«»「」『』《》()（）,，!！?？\[\]【】;；]+")
_WS_RE = re.compile(r"\s+")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_STOPWORDS = {
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into",
    "nor", "of", "on", "or", "over", "the", "to", "up", "via", "with",
}


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1].lower()


def _collect_text(elem: ET.Element) -> str:
    return _WS_RE.sub(" ", "".join(elem.itertext())).strip()


def normalize_title(text: str) -> str:
    """Normalize a heading/title for cross-file comparison."""
    collapsed = _WS_RE.sub(" ", text).strip().lower()
    stripped = _PUNCT_STRIP_RE.sub(" ", collapsed)
    return _WS_RE.sub(" ", stripped).strip()


def _has_translated_class(elem: ET.Element) -> bool:
    return "translated" in elem.attrib.get("class", "").split()


def _is_heading_element(elem: ET.Element) -> bool:
    tag = _local(elem.tag)
    if tag in _HEADING_TAGS:
        return True
    if tag not in ("p", "div"):
        return False
    classes = elem.attrib.get("class", "").split()
    if not any(_HEADING_CLASS_RE.match(c) for c in classes):
        return False
    text = _collect_text(elem)
    if not text or len(text) > 200:
        return False
    if tag == "div":
        for child in elem:
            if _local(child.tag) in _BLOCK_TAGS:
                return False
    return True


def _find_body(root: ET.Element) -> Optional[ET.Element]:
    for elem in root.iter():
        if _local(elem.tag) == "body":
            return elem
    return None


def _is_bilingual_root(root: ET.Element) -> bool:
    body = _find_body(root)
    if body is None:
        return False
    return any(_has_translated_class(e) for e in body.iter())


def _iter_ordered_blocks_with_siblings(
    body: ET.Element,
) -> List[Tuple[ET.Element, Optional[ET.Element]]]:
    """Walk body tree in document order, returning (elem, next_sibling) for every element."""
    out: List[Tuple[ET.Element, Optional[ET.Element]]] = []

    def _walk(parent: ET.Element) -> None:
        children = list(parent)
        for idx, child in enumerate(children):
            next_sib = children[idx + 1] if idx + 1 < len(children) else None
            out.append((child, next_sib))
            _walk(child)

    _walk(body)
    return out


def extract_headings(root: ET.Element, *, bilingual: Optional[bool] = None) -> List[Dict[str, str]]:
    """Extract headings (h1-h6 and heading-classed p/div) with surrounding context."""
    body = _find_body(root)
    if body is None:
        return []
    is_bi = _is_bilingual_root(root) if bilingual is None else bilingual
    ordered = _iter_ordered_blocks_with_siblings(body)

    # Resolve headings and extract surrounding non-heading context.
    results: List[Dict[str, str]] = []
    consumed_siblings: Set[int] = set()
    elem_to_pos = {id(e): i for i, (e, _) in enumerate(ordered)}
    heading_ids: Set[int] = set()
    raw_items: List[Tuple[int, str, str, str, str, int]] = []

    for idx, (elem, next_sib) in enumerate(ordered):
        if id(elem) in consumed_siblings:
            continue
        if is_bi and _has_translated_class(elem):
            continue
        if not _is_heading_element(elem):
            continue
        text = _collect_text(elem)
        if not text:
            continue
        heading_ids.add(id(elem))
        after_idx = idx
        if is_bi and next_sib is not None and _has_translated_class(next_sib):
            trans_text = _collect_text(next_sib)
            if trans_text:
                text = trans_text
            consumed_siblings.add(id(next_sib))
            after_idx = elem_to_pos.get(id(next_sib), idx)
        raw_items.append(
            (
                idx,
                _local(elem.tag),
                elem.attrib.get("class", ""),
                elem.attrib.get("id", ""),
                text,
                after_idx,
            )
        )

    for item_pos, (idx, tag, css_class, elem_id, text, after_idx) in enumerate(raw_items):
        next_heading_idx = (
            raw_items[item_pos + 1][0] if item_pos + 1 < len(raw_items) else len(ordered)
        )
        ctx_parts: List[str] = []
        seen_ctx: Set[int] = set()
        for j in range(after_idx + 1, next_heading_idx):
            cand, _ = ordered[j]
            if id(cand) in heading_ids or id(cand) in seen_ctx:
                continue
            ctag = _local(cand.tag)
            if ctag not in _PAIR_BLOCK_TAGS:
                continue
            if is_bi and not _has_translated_class(cand):
                # In bilingual mode, prefer .translated paragraphs for translated context
                # if any sibling is translated, otherwise take the paragraph text.
                _, cand_sib = ordered[j]
                if cand_sib is not None and _has_translated_class(cand_sib):
                    continue
            ctext = _collect_text(cand)
            if not ctext:
                continue
            for desc in cand.iter():
                seen_ctx.add(id(desc))
            ctx_parts.append(ctext)
            if len(ctx_parts) >= 2 or sum(len(p) for p in ctx_parts) >= 280:
                break
        context = " ".join(ctx_parts)
        if len(context) > 280:
            context = context[:277] + "..."
        results.append(
            {
                "tag": tag,
                "css_class": css_class,
                "elem_id": elem_id,
                "text": text,
                "context": context,
            }
        )

    return results


def is_title_like_italic(text: str) -> bool:
    """Return True if an italicized English span looks like a book/article/work title."""
    cleaned = _WS_RE.sub(" ", text).strip()
    if len(cleaned) < 6 or cleaned.endswith("."):
        return False
    words = re.findall(r"[A-Za-z0-9'’-]+", cleaned)
    latin_words = [w for w in words if re.search(r"[A-Za-z]", w)]
    if len(latin_words) < 2:
        return False
    if not latin_words[0][0].isupper():
        return False
    content_words = [w for w in latin_words if w.lower() not in _STOPWORDS]
    if not content_words:
        return False
    cap_count = sum(1 for w in content_words if w[0].isupper())
    return cap_count * 2 >= len(content_words)


def _collect_italic_spans(elem: ET.Element) -> List[str]:
    spans: List[str] = []
    for sub in elem.iter():
        if _local(sub.tag) in ("em", "i"):
            txt = _collect_text(sub)
            if txt:
                spans.append(txt)
    return spans


def _extract_block_pairs(
    orig_root: ET.Element, trans_root: ET.Element, *, bilingual: Optional[bool] = None
) -> List[Tuple[ET.Element, ET.Element]]:
    orig_body = _find_body(orig_root)
    trans_body = _find_body(trans_root)
    if orig_body is None or trans_body is None:
        return []

    is_bi = _is_bilingual_root(trans_root) if bilingual is None else bilingual
    orig_blocks = [
        e for e in orig_body.iter() if _local(e.tag) in _PAIR_BLOCK_TAGS
    ]

    if not is_bi:
        trans_blocks = [
            e for e in trans_body.iter() if _local(e.tag) in _PAIR_BLOCK_TAGS
        ]
        return list(zip(orig_blocks, trans_blocks))

    ordered = _iter_ordered_blocks_with_siblings(trans_body)
    trans_blocks_bi: List[ET.Element] = []
    consumed: Set[int] = set()
    for elem, next_sib in ordered:
        if id(elem) in consumed:
            continue
        if _local(elem.tag) not in _PAIR_BLOCK_TAGS:
            continue
        if _has_translated_class(elem):
            continue
        if next_sib is not None and _has_translated_class(next_sib):
            trans_blocks_bi.append(next_sib)
            consumed.add(id(next_sib))
        else:
            trans_blocks_bi.append(elem)
    return list(zip(orig_blocks, trans_blocks_bi))


def extract_title_italics(
    orig_root: ET.Element, trans_root: ET.Element, *, bilingual: Optional[bool] = None
) -> List[Tuple[str, str]]:
    """Extract (orig_italic_title, trans_italic_title) pairs from aligned blocks."""
    pairs, _ = _analyze_title_italics(orig_root, trans_root, bilingual=bilingual)
    return pairs


def _analyze_title_italics(
    orig_root: ET.Element, trans_root: ET.Element, *, bilingual: Optional[bool] = None
) -> Tuple[List[Tuple[str, str]], List[str]]:
    """Return (matched (orig, trans) pairs, dropped orig italic titles)."""
    pairs: List[Tuple[str, str]] = []
    dropped: List[str] = []
    for o_blk, t_blk in _extract_block_pairs(orig_root, trans_root, bilingual=bilingual):
        o_spans = _collect_italic_spans(o_blk)
        t_spans = _collect_italic_spans(t_blk)
        if not o_spans:
            continue
        if len(o_spans) != len(t_spans):
            for o_span in o_spans:
                if is_title_like_italic(o_span):
                    dropped.append(o_span)
            continue
        for o_span, t_span in zip(o_spans, t_spans):
            if is_title_like_italic(o_span):
                pairs.append((o_span, t_span))
    return pairs, dropped


def _resolve_link_target(source_rel: str, href: str) -> Tuple[str, str]:
    """Resolve an href from source_rel into (normalized_target_rel, fragment)."""
    if "#" in href:
        path_part, frag = href.split("#", 1)
    else:
        path_part, frag = href, ""
    if not path_part:
        return source_rel, frag
    src_dir = posixpath.dirname(source_rel)
    joined = posixpath.join(src_dir, path_part) if src_dir else path_part
    return posixpath.normpath(joined), frag


def _collect_links_recursive(
    elem: ET.Element,
    source_rel: str,
    bilingual: bool,
    out: List[Tuple[str, str, str]],
) -> None:
    children = list(elem)
    for idx, child in enumerate(children):
        next_sib = children[idx + 1] if idx + 1 < len(children) else None
        if (
            bilingual
            and not _has_translated_class(child)
            and next_sib is not None
            and _has_translated_class(next_sib)
        ):
            continue
        if _local(child.tag) == "a":
            href = (child.attrib.get("href") or "").strip()
            if href and not href.startswith(("http://", "https://", "mailto:")):
                txt = _collect_text(child)
                if txt:
                    target_rel, frag = _resolve_link_target(source_rel, href)
                    out.append((target_rel, frag, txt))
        _collect_links_recursive(child, source_rel, bilingual, out)


def _collect_toc_links_from_xhtml(
    root: ET.Element, toc_rel: str, *, is_nav_toc: bool, bilingual: bool = False
) -> List[Tuple[str, str, str]]:
    """Return [(target_rel, fragment, link_text)] from nav[toc] or body links."""
    out: List[Tuple[str, str, str]] = []
    scope_elems: List[ET.Element] = []
    if is_nav_toc:
        for elem in root.iter():
            if _local(elem.tag) == "nav":
                etype = elem.attrib.get("{http://www.idpf.org/2007/ops}type", "")
                if etype == "toc":
                    scope_elems.append(elem)
    if not scope_elems:
        body = _find_body(root)
        if body is not None:
            scope_elems.append(body)

    for scope in scope_elems:
        _collect_links_recursive(scope, toc_rel, bilingual and not is_nav_toc, out)
    return out


def _collect_toc_links_from_ncx(
    root: ET.Element, ncx_rel: str
) -> List[Tuple[str, str, str]]:
    out: List[Tuple[str, str, str]] = []
    for elem in root.iter():
        if _local(elem.tag) == "navPoint":
            label = ""
            src = ""
            for child in elem:
                clocal = _local(child.tag)
                if clocal == "navLabel":
                    for sub in child.iter():
                        if _local(sub.tag) == "text":
                            label = _collect_text(sub)
                            break
                elif clocal == "content":
                    src = (child.attrib.get("src") or "").strip()
            if label and src:
                target_rel, frag = _resolve_link_target(ncx_rel, src)
                out.append((target_rel, frag, label))
    return out


def _pair_headings(
    orig_root: ET.Element, trans_root: ET.Element, *, bilingual: Optional[bool] = None
) -> List[Tuple[Dict[str, str], Dict[str, str]]]:
    orig_h = extract_headings(orig_root, bilingual=False)
    trans_h = extract_headings(trans_root, bilingual=bilingual)
    return list(zip(orig_h, trans_h))


def _match_body_heading(
    orig_label: str,
    target_rel: str,
    target_frag: str,
    heading_index: Dict[str, List[Tuple[Dict[str, str], Dict[str, str]]]],
) -> Optional[Tuple[Dict[str, str], Dict[str, str]]]:
    pairs = heading_index.get(target_rel, [])
    norm_lbl = normalize_title(orig_label)
    if not norm_lbl:
        return None
    if target_frag:
        for o_h, t_h in pairs:
            if o_h["elem_id"] == target_frag and normalize_title(o_h["text"]) == norm_lbl:
                return (o_h, t_h)
    for o_h, t_h in pairs:
        if normalize_title(o_h["text"]) == norm_lbl:
            return (o_h, t_h)
    return None


def analyze_cross_file_consistency(
    orig_dir: Path,
    trans_dir: Path,
    spine_roles: List[Tuple[str, SpineRole]],
    toc_ncx: Optional[str],
    toc_xhtml: Optional[str],
    *,
    check_untranslated_headings: bool = True,
    bilingual: Optional[bool] = None,
    target_lang: Optional[str] = None,
) -> Tuple[
    List[LintIssue],
    Dict[str, List[Tuple[Dict[str, str], Dict[str, str]]]],
    List[ItalicVariant],
]:
    """Run shared TOC, backmatter, untranslated-heading, and italic-title checks."""
    issues: List[LintIssue] = []
    heading_index: Dict[str, List[Tuple[Dict[str, str], Dict[str, str]]]] = {}
    italic_occurrences: Dict[str, Dict[str, List[str]]] = {}

    for rel_path, role in spine_roles:
        orig_abs = orig_dir / rel_path
        trans_abs = trans_dir / rel_path
        if not orig_abs.is_file() or not trans_abs.is_file():
            continue
        try:
            orig_root = ET.fromstring(orig_abs.read_text(encoding="utf-8", errors="replace"))
            trans_root = ET.fromstring(trans_abs.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue

        if role != SpineRole.TOC:
            pairs = _pair_headings(orig_root, trans_root, bilingual=bilingual)
            heading_index[rel_path] = pairs

            if check_untranslated_headings:
                is_cjk_target = target_lang is None or target_lang.lower() in ("zh", "ja", "ko")
                for o_h, t_h in pairs:
                    if normalize_title(o_h["text"]) != normalize_title(t_h["text"]):
                        continue
                    is_untranslated = False
                    if is_cjk_target:
                        is_untranslated = (
                            len(_LATIN_WORD_RE.findall(o_h["text"])) >= 2
                            and not _CJK_RE.search(t_h["text"])
                        )
                    elif _CJK_RE.search(o_h["text"]) and _CJK_RE.search(t_h["text"]):
                        is_untranslated = True
                    elif len(_LATIN_WORD_RE.findall(o_h["text"])) >= 3:
                        is_untranslated = True
                    if is_untranslated:
                        issues.append(
                            LintIssue(
                                "error",
                                "UNTRANSLATED_HEADING",
                                rel_path,
                                f"Heading appears untranslated: {t_h['text']!r}",
                            )
                        )

        italic_pairs, dropped_italics = _analyze_title_italics(orig_root, trans_root, bilingual=bilingual)
        for o_em, t_em in italic_pairs:
            by_file = italic_occurrences.setdefault(o_em, {})
            by_file.setdefault(rel_path, []).append(t_em)
        for dropped_em in dropped_italics:
            issues.append(
                LintIssue(
                    "warning",
                    "ITALIC_MARKUP_DROPPED",
                    rel_path,
                    f"Title-like italic span {dropped_em!r} lost <em>/<i> markup in translation.",
                )
            )

    # 1. TOC alignment checks across toc.ncx, toc.xhtml, and internal HTML TOC spine pages
    toc_files: List[Tuple[str, str]] = []  # (rel_path, kind: ncx | nav | html)
    seen_toc: Set[str] = set()
    if toc_ncx:
        toc_files.append((toc_ncx, "ncx"))
        seen_toc.add(toc_ncx)
    if toc_xhtml:
        toc_files.append((toc_xhtml, "nav"))
        seen_toc.add(toc_xhtml)
    for rel_path, role in spine_roles:
        if role == SpineRole.TOC and rel_path not in seen_toc:
            toc_files.append((rel_path, "html"))
            seen_toc.add(rel_path)

    # (target_rel, frag) -> list of (toc_rel, orig_label, trans_label)
    entries_by_target: Dict[Tuple[str, str], List[Tuple[str, str, str]]] = {}

    for toc_rel, kind in toc_files:
        orig_toc = orig_dir / toc_rel
        trans_toc = trans_dir / toc_rel
        if not orig_toc.is_file() or not trans_toc.is_file():
            continue
        try:
            o_root = ET.fromstring(orig_toc.read_text(encoding="utf-8", errors="replace"))
            t_root = ET.fromstring(trans_toc.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue

        if kind == "ncx":
            o_links = _collect_toc_links_from_ncx(o_root, toc_rel)
            t_links = _collect_toc_links_from_ncx(t_root, toc_rel)
        else:
            o_links = _collect_toc_links_from_xhtml(o_root, toc_rel, is_nav_toc=(kind == "nav"))
            t_links = _collect_toc_links_from_xhtml(t_root, toc_rel, is_nav_toc=(kind == "nav"))

        for (o_tgt, o_frag, o_lbl), (t_tgt, t_frag, t_lbl) in zip(o_links, t_links):
            if o_tgt != t_tgt:
                continue
            entries_by_target.setdefault((o_tgt, o_frag), []).append((toc_rel, o_lbl, t_lbl))

            matched = _match_body_heading(o_lbl, o_tgt, o_frag, heading_index)
            if matched is not None:
                _, t_head = matched
                if normalize_title(t_lbl) != normalize_title(t_head["text"]):
                    issues.append(
                        LintIssue(
                            "error",
                            "TOC_HEADING_MISMATCH",
                            toc_rel,
                            f"TOC entry {t_lbl!r} for {o_tgt} differs from body heading {t_head['text']!r}.",
                        )
                    )

    for (tgt, frag), group in entries_by_target.items():
        if len(group) < 2:
            continue
        # Compare entries whose original normalized labels match
        by_orig: Dict[str, List[Tuple[str, str]]] = {}
        for toc_rel, o_lbl, t_lbl in group:
            by_orig.setdefault(normalize_title(o_lbl), []).append((toc_rel, t_lbl))
        for norm_o, items in by_orig.items():
            if not norm_o or len(items) < 2:
                continue
            trans_norms = {normalize_title(t) for _, t in items}
            if len(trans_norms) > 1:
                summary = "; ".join(f"{r}: {t!r}" for r, t in items)
                issues.append(
                    LintIssue(
                        "error",
                        "TOC_MISMATCH_ACROSS_TOCS",
                        items[0][0],
                        f"TOC translations disagree for {tgt}{('#' + frag) if frag else ''}: {summary}",
                    )
                )

    # 2. Body heading lookup for backmatter checks
    body_files = {rel for rel, role in spine_roles if role == SpineRole.BODY}
    global_body_headings: Dict[str, str] = {}
    citation_candidates: List[Tuple[str, str]] = []  # (orig_h, trans_h)
    for rel_path in body_files:
        for o_h, t_h in heading_index.get(rel_path, []):
            norm_o = normalize_title(o_h["text"])
            if len(o_h["text"]) >= 6 and norm_o and norm_o not in global_body_headings:
                global_body_headings[norm_o] = t_h["text"]
            if len(o_h["text"]) >= 10 and len(_LATIN_WORD_RE.findall(o_h["text"])) >= 2:
                citation_candidates.append((o_h["text"], t_h["text"]))

    for rel_path, role in spine_roles:
        if role != SpineRole.BACKMATTER:
            continue
        orig_abs = orig_dir / rel_path
        trans_abs = trans_dir / rel_path
        if not orig_abs.is_file() or not trans_abs.is_file():
            continue
        try:
            o_root = ET.fromstring(orig_abs.read_text(encoding="utf-8", errors="replace"))
            t_root = ET.fromstring(trans_abs.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue

        # 2a. Backmatter headings matching body headings
        for o_h, t_h in heading_index.get(rel_path, []):
            norm_o = normalize_title(o_h["text"])
            expected = global_body_headings.get(norm_o)
            if expected and normalize_title(t_h["text"]) != normalize_title(expected):
                issues.append(
                    LintIssue(
                        "error",
                        "BACKMATTER_HEADING_MISMATCH",
                        rel_path,
                        f"Backmatter heading {t_h['text']!r} differs from finalized body heading {expected!r}.",
                    )
                )

        # 2b. Backmatter links pointing to body chapters
        is_bi_back = _is_bilingual_root(t_root) if bilingual is None else bilingual
        o_links = _collect_toc_links_from_xhtml(o_root, rel_path, is_nav_toc=False, bilingual=False)
        t_links = _collect_toc_links_from_xhtml(t_root, rel_path, is_nav_toc=False, bilingual=is_bi_back)
        for (o_tgt, o_frag, o_lbl), (t_tgt, _, t_lbl) in zip(o_links, t_links):
            if o_tgt != t_tgt or o_tgt not in body_files:
                continue
            matched = _match_body_heading(o_lbl, o_tgt, o_frag, heading_index)
            if matched is not None:
                _, t_head = matched
                if normalize_title(t_lbl) != normalize_title(t_head["text"]):
                    issues.append(
                        LintIssue(
                            "error",
                            "BACKMATTER_HEADING_MISMATCH",
                            rel_path,
                            f"Backmatter link {t_lbl!r} to {o_tgt} differs from body heading {t_head['text']!r}.",
                        )
                    )

        # 2c. Backmatter prose citations of body headings
        if citation_candidates:
            for o_blk, t_blk in _extract_block_pairs(o_root, t_root, bilingual=bilingual):
                if _is_heading_element(o_blk):
                    continue
                o_txt_lower = _collect_text(o_blk).lower()
                t_norm = normalize_title(_collect_text(t_blk))
                for orig_bh, trans_bh in citation_candidates:
                    if orig_bh.lower() in o_txt_lower:
                        norm_tbh = normalize_title(trans_bh)
                        if norm_tbh and norm_tbh not in t_norm:
                            issues.append(
                                LintIssue(
                                    "warning",
                                    "BACKMATTER_CITATION_DRIFT",
                                    rel_path,
                                    f"Backmatter prose cites {orig_bh!r}, expected finalized title {trans_bh!r}.",
                                )
                            )

    # 3. Italic title consistency across >= 2 files
    italic_refs: List[ItalicVariant] = []
    for orig_em, by_file in sorted(italic_occurrences.items()):
        if len(by_file) < 2:
            continue
        all_norms = {normalize_title(t) for ts in by_file.values() for t in ts}
        consistent = len(all_norms) <= 1
        italic_refs.append(
            ItalicVariant(orig=orig_em, occurrences=by_file, consistent=consistent)
        )
        if not consistent:
            detail = "; ".join(f"{f}: {ts}" for f, ts in sorted(by_file.items()))
            issues.append(
                LintIssue(
                    "warning",
                    "ITALIC_TITLE_INCONSISTENT",
                    ", ".join(sorted(by_file.keys())),
                    f"Italicized title {orig_em!r} translated inconsistently: {detail}",
                )
            )

    return issues, heading_index, italic_refs


def _matches_filter(rel: str, filter_set: Optional[Set[str]]) -> bool:
    if filter_set is None:
        return True
    return rel in filter_set or posixpath.basename(rel) in filter_set


def review_translations(
    work_dir: Path,
    files: Optional[List[str]] = None,
    *,
    target_lang: Optional[str] = None,
    mode: Optional[OutputMode] = None,
) -> ReviewReport:
    """Inspect translated chapters in _translated/ and emit headings, context, and issues."""
    from .linter import lint_toc_ncx, lint_toc_xhtml, lint_xhtml_pair

    work_root = work_dir.resolve()
    translated_root = work_root / "_translated"
    lang_spec = normalize_language(target_lang) if target_lang else None
    opf_rel, content_dir = locate_opf(work_root)
    opf_root = ET.parse(work_root / opf_rel).getroot()
    guide_roles = parse_guide_roles(opf_root, content_dir)

    manifest_by_id: Dict[str, Dict[str, str]] = {}
    toc_ncx: Optional[str] = None
    toc_xhtml: Optional[str] = None
    for elem in opf_root.iter():
        if _local(elem.tag) == "item":
            iid = elem.attrib.get("id", "")
            href = elem.attrib.get("href", "")
            mt = elem.attrib.get("media-type", "")
            props = elem.attrib.get("properties", "")
            if not iid or not href:
                continue
            rel = posixpath.normpath(posixpath.join(content_dir, href)) if content_dir else posixpath.normpath(href)
            manifest_by_id[iid] = {"rel": rel, "mt": mt}
            if mt == "application/x-dtbncx+xml":
                toc_ncx = rel
            if "nav" in props.split():
                toc_xhtml = rel

    spine_items: List[str] = []
    for elem in opf_root.iter():
        if _local(elem.tag) == "itemref":
            item = manifest_by_id.get(elem.attrib.get("idref", ""))
            if item and item["mt"] == "application/xhtml+xml":
                spine_items.append(item["rel"])

    spine_roles: List[Tuple[str, SpineRole]] = []
    total = len(spine_items)
    for idx, rel in enumerate(spine_items):
        role = classify_spine_role(
            rel_path=rel,
            abs_path=work_root / rel,
            spine_index=idx,
            spine_total=total,
            toc_xhtml=toc_xhtml,
            guide_roles=guide_roles,
        )
        spine_roles.append((rel, role))

    bilingual_flag = (mode == OutputMode.BILINGUAL) if mode is not None else None
    check_untranslated = mode != OutputMode.BILINGUAL
    issues, heading_index, italic_refs = analyze_cross_file_consistency(
        orig_dir=work_root,
        trans_dir=translated_root,
        spine_roles=spine_roles,
        toc_ncx=toc_ncx,
        toc_xhtml=toc_xhtml,
        check_untranslated_headings=check_untranslated,
        bilingual=bilingual_flag,
        target_lang=lang_spec.short_code if lang_spec is not None else None,
    )

    filter_set = set(files) if files else None
    for rel, role in spine_roles:
        if rel == toc_xhtml or not _matches_filter(rel, filter_set):
            continue
        orig_abs = work_root / rel
        trans_abs = translated_root / rel
        if orig_abs.is_file() and trans_abs.is_file():
            errs, warns = lint_xhtml_pair(
                orig_abs,
                trans_abs,
                rel,
                lang_spec,
                mode,
                is_toc=(role == SpineRole.TOC),
            )
            issues.extend(errs)
            issues.extend(warns)

    if toc_ncx and _matches_filter(toc_ncx, filter_set):
        orig_ncx = work_root / toc_ncx
        trans_ncx = translated_root / toc_ncx
        if orig_ncx.is_file() and trans_ncx.is_file():
            errs, warns = lint_toc_ncx(orig_ncx, trans_ncx, lang_spec)
            issues.extend(errs)
            issues.extend(warns)

    if toc_xhtml and _matches_filter(toc_xhtml, filter_set):
        orig_toc = work_root / toc_xhtml
        trans_toc = translated_root / toc_xhtml
        if orig_toc.is_file() and trans_toc.is_file():
            errs, warns = lint_toc_xhtml(orig_toc, trans_toc, lang_spec)
            issues.extend(errs)
            issues.extend(warns)

    body_title_map: Dict[str, List[Dict[str, str]]] = {}
    for rel, role in spine_roles:
        if role == SpineRole.BODY and rel in heading_index:
            body_title_map[rel] = [
                {
                    "id": o_h["elem_id"],
                    "orig": o_h["text"],
                    "translated": t_h["text"],
                }
                for o_h, t_h in heading_index[rel]
            ]

    reviewed_files: List[FileReview] = []
    for rel, role in spine_roles:
        if not (translated_root / rel).is_file():
            continue
        if not _matches_filter(rel, filter_set):
            continue
        pairs = heading_index.get(rel, [])
        if role == SpineRole.TOC and not pairs:
            try:
                o_root = ET.fromstring((work_root / rel).read_text(encoding="utf-8", errors="replace"))
                t_root = ET.fromstring((translated_root / rel).read_text(encoding="utf-8", errors="replace"))
                pairs = _pair_headings(o_root, t_root)
            except ET.ParseError:
                pairs = []

        headings = [
            HeadingEntry(
                tag=o_h["tag"],
                css_class=o_h["css_class"],
                elem_id=o_h["elem_id"],
                orig=o_h["text"],
                translated=t_h["text"],
                context_orig=o_h["context"],
                context_translated=t_h["context"],
            )
            for o_h, t_h in pairs
        ]
        reviewed_files.append(FileReview(file=rel, role=role.value, headings=headings))

    return ReviewReport(
        work_dir=str(work_root),
        reviewed_files=reviewed_files,
        body_title_map=body_title_map,
        italic_refs=italic_refs,
        issues=issues,
    )
