"""Mechanical linter/validator enforcing all structural, metadata, TOC, and translation invariants."""

from __future__ import annotations

from collections import Counter
import os
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .epub_io import (
    DC_NS,
    classify_spine_role,
    join_epub_path,
    locate_opf,
    parse_guide_roles,
    parse_xml_file,
    parse_xml_text,
    read_xml_text,
)
from .naming import is_valid_bcp47, normalize_language
from .review import _collect_toc_links_from_xhtml, analyze_cross_file_consistency
from .types import LanguageSpec, LintIssue, LintReport, OutputMode, SpineRole

_FORBIDDEN_ARCHIVE_EXTS = {".py", ".txt", ".md", ".log"}
_FORBIDDEN_ARCHIVE_PARTS = {"_translation_work", "_translated", "_staging", "__pycache__"}
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_BILINGUAL_SEP_RE = re.compile(r"(?:/|\||—|–|\s-\s|\(|（|\[|【)")
_WS_COLLAPSE_RE = re.compile(r"\s+")
_CJK_LANG_CODES = {"zh", "ja", "ko"}


def _is_cjk_lang(lang_spec: LanguageSpec) -> bool:
    return lang_spec.bcp47.split("-", 1)[0].lower() in _CJK_LANG_CODES


def _matches_lang(actual: str, lang_spec: LanguageSpec) -> bool:
    actual_l = actual.strip().lower()
    expected = lang_spec.short_code.lower()
    if expected == "zh-tw":
        return actual_l.startswith(("zh-tw", "zh-hant"))
    return actual_l.startswith(expected)


def _norm_ws(text: str) -> str:
    return _WS_COLLAPSE_RE.sub(" ", text).strip()


def _check_html_lang(
    trans_root: ET.Element,
    rel_name: str,
    lang_spec: Optional[LanguageSpec],
) -> List[LintIssue]:
    if lang_spec is None:
        return []
    errors: List[LintIssue] = []
    html_lang = trans_root.attrib.get("lang", "")
    xml_lang = trans_root.attrib.get("{http://www.w3.org/XML/1998/namespace}lang", "")
    if html_lang and not _matches_lang(html_lang, lang_spec):
        errors.append(
            LintIssue(
                "error",
                "XHTML_LANG_MISMATCH",
                rel_name,
                f"<html lang={html_lang!r}> does not match target language {lang_spec.bcp47!r}.",
            )
        )
    if xml_lang and not _matches_lang(xml_lang, lang_spec):
        errors.append(
            LintIssue(
                "error",
                "XHTML_XMLLANG_MISMATCH",
                rel_name,
                f"<html xml:lang={xml_lang!r}> does not match target language {lang_spec.bcp47!r}.",
            )
        )
    return errors


def _is_bilingual_concat(
    orig_text: str,
    trans_text: str,
    lang_spec: Optional[LanguageSpec],
) -> bool:
    if lang_spec is None:
        return False
    o_norm = _norm_ws(orig_text)
    t_norm = _norm_ws(trans_text)
    if len(o_norm) < 6 or o_norm == t_norm or o_norm not in t_norm:
        return False
    if _is_cjk_lang(lang_spec):
        if not _CJK_RE.search(t_norm):
            return False
        return len(_LATIN_WORD_RE.findall(o_norm)) >= 2 or bool(_BILINGUAL_SEP_RE.search(t_norm))
    if _CJK_RE.search(o_norm) and _LATIN_WORD_RE.search(t_norm):
        return True
    remainder = t_norm.replace(o_norm, " ", 1).strip()
    if len(_LATIN_WORD_RE.findall(remainder)) < 2:
        return False
    return bool(_BILINGUAL_SEP_RE.search(t_norm)) or len(t_norm) >= int(len(o_norm) * 1.6)


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _collect_text(elem: ET.Element) -> str:
    return "".join(elem.itertext()).strip()


def _extract_code_blocks(root: ET.Element) -> List[str]:
    blocks: List[str] = []
    for elem in root.iter():
        tag = _local(elem.tag).lower()
        if tag in ("pre", "code"):
            blocks.append("".join(elem.itertext()))
    return blocks


def _extract_attrs(root: ET.Element, attr_name: str) -> List[str]:
    vals: List[str] = []
    for elem in root.iter():
        if attr_name in elem.attrib:
            vals.append(elem.attrib[attr_name])
    return vals


def _extract_linked_stylesheets(xhtml_path: Path, xhtml_rel: str) -> List[str]:
    try:
        root = parse_xml_file(xhtml_path)
    except ET.ParseError:
        return []
    base_dir = posixpath.dirname(xhtml_rel)
    linked: List[str] = []
    for elem in root.iter():
        if _local(elem.tag).lower() != "link":
            continue
        rel_tokens = {tok.lower() for tok in elem.attrib.get("rel", "").split()}
        href = (elem.attrib.get("href") or "").strip()
        if "stylesheet" in rel_tokens and href and not href.startswith(("http://", "https://")):
            resolved = join_epub_path(base_dir, href)
            linked.append(resolved)
    return linked


def lint_xhtml_pair(
    orig_path: Path,
    trans_path: Path,
    rel_name: str,
    lang_spec: Optional[LanguageSpec] = None,
    mode: Optional[OutputMode] = None,
    *,
    is_toc: bool = False,
    is_backmatter: bool = False,
) -> Tuple[List[LintIssue], List[LintIssue]]:
    errors: List[LintIssue] = []
    warnings: List[LintIssue] = []

    raw = read_xml_text(trans_path)
    if "</html>" not in raw.lower():
        errors.append(
            LintIssue("error", "XHTML_TRUNCATED", rel_name, "Missing closing </html> tag.")
        )

    try:
        trans_root = parse_xml_text(raw)
    except ET.ParseError as exc:
        errors.append(
            LintIssue("error", "XHTML_INVALID_XML", rel_name, f"Malformed XML: {exc}")
        )
        return errors, warnings

    try:
        orig_root = parse_xml_file(orig_path)
    except ET.ParseError:
        orig_root = None

    # 1. Check <html lang / xml:lang>
    errors.extend(_check_html_lang(trans_root, rel_name, lang_spec))

    if orig_root is not None:
        # 2. Check <pre>/<code> preservation
        orig_code = _extract_code_blocks(orig_root)
        trans_code = _extract_code_blocks(trans_root)
        if orig_code and orig_code != trans_code:
            # In bilingual mode, code blocks should still appear verbatim (possibly duplicated or once)
            if not all(c in trans_code for c in orig_code):
                errors.append(
                    LintIssue(
                        "error",
                        "CODE_BLOCK_MODIFIED",
                        rel_name,
                        "Content inside <code> or <pre> was altered during translation.",
                    )
                )

        # 3. Check src & href attribute preservation
        for attr in ("src", "href"):
            orig_vals = set(_extract_attrs(orig_root, attr))
            trans_vals = set(_extract_attrs(trans_root, attr))
            missing = orig_vals - trans_vals
            if missing:
                errors.append(
                    LintIssue(
                        "error",
                        f"ATTR_{attr.upper()}_MODIFIED",
                        rel_name,
                        f"Original {attr} attribute value(s) missing/modified: {sorted(missing)[:5]}",
                    )
                )

        # 3a. Check id preservation and prevent duplicate ids introduced by bilingual cloning
        orig_ids = [v for v in _extract_attrs(orig_root, "id") if v]
        trans_ids = [v for v in _extract_attrs(trans_root, "id") if v]
        missing_ids = set(orig_ids) - set(trans_ids)
        if missing_ids:
            errors.append(
                LintIssue(
                    "error",
                    "ATTR_ID_MODIFIED",
                    rel_name,
                    f"Original id attribute value(s) missing/modified: {sorted(missing_ids)[:5]}",
                )
            )
        orig_id_counts = Counter(orig_ids)
        trans_id_counts = Counter(trans_ids)
        new_dups = [
            ident
            for ident, cnt in trans_id_counts.items()
            if cnt > 1 and orig_id_counts.get(ident, 0) <= 1
        ]
        if new_dups:
            errors.append(
                LintIssue(
                    "error",
                    "DUPLICATE_HTML_ID",
                    rel_name,
                    f"Duplicate id attribute(s) introduced in translated XHTML (do not duplicate id on bilingual copies): {sorted(new_dups)[:5]}",
                )
            )

        # 3b. Check <img alt> is not concatenating original + translation
        if lang_spec is not None:
            orig_alts = _extract_attrs(orig_root, "alt")
            trans_alts = _extract_attrs(trans_root, "alt")
            for o_alt, t_alt in zip(orig_alts, trans_alts):
                if _is_bilingual_concat(o_alt, t_alt, lang_spec):
                    errors.append(
                        LintIssue(
                            "error",
                            "IMG_ALT_BILINGUAL_CONCAT",
                            rel_name,
                            f"<img alt> must be translation-only, not concatenated with original: {t_alt!r}",
                        )
                    )

        # 3c. Internal HTML TOC pages must not concatenate original + translation in links
        if is_toc and lang_spec is not None:
            o_links = _collect_toc_links_from_xhtml(orig_root, rel_name, is_nav_toc=False)
            t_links = _collect_toc_links_from_xhtml(trans_root, rel_name, is_nav_toc=False)
            for (_, _, o_txt), (_, _, t_txt) in zip(o_links, t_links):
                if _is_bilingual_concat(o_txt, t_txt, lang_spec):
                    errors.append(
                        LintIssue(
                            "error",
                            "TOC_BILINGUAL_CONCAT",
                            rel_name,
                            f"TOC link must be translation-only, not concatenated: {t_txt!r}",
                        )
                    )

    # 4. Bilingual mode check: at least one .translated block if body has text paragraphs
    body = None
    for elem in trans_root.iter():
        if _local(elem.tag).lower() == "body":
            body = elem
            break
    if body is not None:
        paragraphs = [
            _collect_text(e)
            for e in body.iter()
            if _local(e.tag).lower() in ("p", "h1", "h2", "h3", "h4", "li", "blockquote")
            and len(_collect_text(e)) >= 15
        ]
        if mode == OutputMode.BILINGUAL and paragraphs and not is_toc:
            translated_els = [
                e
                for e in body.iter()
                if "translated" in e.attrib.get("class", "").split()
            ]
            if not translated_els:
                errors.append(
                    LintIssue(
                        "error",
                        "BILINGUAL_MISSING_CLASS",
                        rel_name,
                        'Bilingual mode requires each translated block placed right after the original with class="translated" (without duplicating id attributes).',
                    )
                )

        # 5. Completeness check for CJK and non-CJK target languages
        if lang_spec is not None and paragraphs:
            if _is_cjk_lang(lang_spec):
                body_has_cjk = bool(_CJK_RE.search(_collect_text(body)))
                if not body_has_cjk:
                    if is_backmatter:
                        warnings.append(
                            LintIssue(
                                "warning",
                                "UNTRANSLATED_CHAPTER",
                                rel_name,
                                f"No {lang_spec.bcp47} text found in backmatter paragraphs.",
                            )
                        )
                    else:
                        errors.append(
                            LintIssue(
                                "error",
                                "UNTRANSLATED_CHAPTER",
                                rel_name,
                                f"No {lang_spec.bcp47} text found in body paragraphs.",
                            )
                        )
                elif mode == OutputMode.PURE:
                    untranslated = [
                        p
                        for p in paragraphs
                        if not _CJK_RE.search(p) and len(_LATIN_WORD_RE.findall(p)) >= 8
                    ]
                    if untranslated:
                        issue = LintIssue(
                            "warning" if is_backmatter else "error",
                            "PARTIAL_UNTRANSLATED_PARAGRAPHS",
                            rel_name,
                            f"{len(untranslated)} paragraph(s) still appear untranslated in pure mode.",
                        )
                        if is_backmatter:
                            warnings.append(issue)
                        else:
                            errors.append(issue)
            elif orig_root is not None:
                orig_body = None
                for elem in orig_root.iter():
                    if _local(elem.tag).lower() == "body":
                        orig_body = elem
                        break
                orig_paragraphs = (
                    [
                        _collect_text(e)
                        for e in orig_body.iter()
                        if _local(e.tag).lower() in ("p", "h1", "h2", "h3", "h4", "li", "blockquote")
                        and len(_collect_text(e)) >= 15
                    ]
                    if orig_body is not None
                    else []
                )
                source_has_cjk = any(_CJK_RE.search(p) for p in orig_paragraphs)
                if source_has_cjk:
                    translated_latin = sum(
                        1 for p in paragraphs if not _CJK_RE.search(p) and len(_LATIN_WORD_RE.findall(p)) >= 2
                    )
                    if translated_latin == 0 and any(_CJK_RE.search(p) for p in paragraphs):
                        errors.append(
                            LintIssue(
                                "error",
                                "UNTRANSLATED_CHAPTER",
                                rel_name,
                                f"No {lang_spec.bcp47} translation found; source CJK text remains untranslated.",
                            )
                        )
                    elif mode == OutputMode.PURE:
                        leftover_cjk = [p for p in paragraphs if len(_CJK_RE.findall(p)) >= 6]
                        if leftover_cjk:
                            errors.append(
                                LintIssue(
                                    "error",
                                    "PARTIAL_UNTRANSLATED_PARAGRAPHS",
                                    rel_name,
                                    f"{len(leftover_cjk)} paragraph(s) still contain untranslated CJK text in pure mode.",
                                )
                            )
                elif mode == OutputMode.PURE:
                    long_orig = [
                        _norm_ws(p)
                        for p in orig_paragraphs
                        if len(_norm_ws(p)) >= 30 and len(_LATIN_WORD_RE.findall(p)) >= 5
                    ]
                    norm_trans_set = {_norm_ws(p) for p in paragraphs}
                    if long_orig and all(p in norm_trans_set for p in long_orig):
                        errors.append(
                            LintIssue(
                                "error",
                                "UNTRANSLATED_CHAPTER",
                                rel_name,
                                f"Body paragraphs are identical to the source text (expected {lang_spec.bcp47}).",
                            )
                        )
                    else:
                        unchanged = [
                            p
                            for p in long_orig
                            if len(p) >= 40 and len(_LATIN_WORD_RE.findall(p)) >= 7 and p in norm_trans_set
                        ]
                        if unchanged:
                            errors.append(
                                LintIssue(
                                    "error",
                                    "PARTIAL_UNTRANSLATED_PARAGRAPHS",
                                    rel_name,
                                    f"{len(unchanged)} paragraph(s) remain identical to source text in pure mode.",
                                )
                            )
                elif mode == OutputMode.BILINGUAL and not is_toc:
                    orig_norm_set = {
                        _norm_ws(p)
                        for p in orig_paragraphs
                        if len(_norm_ws(p)) >= 30 and len(_LATIN_WORD_RE.findall(p)) >= 5
                    }
                    trans_blocks = [
                        _norm_ws(_collect_text(e))
                        for e in body.iter()
                        if "translated" in e.attrib.get("class", "").split()
                        and len(_norm_ws(_collect_text(e))) >= 30
                    ]
                    if orig_norm_set and trans_blocks and all(t in orig_norm_set for t in trans_blocks):
                        errors.append(
                            LintIssue(
                                "error",
                                "UNTRANSLATED_CHAPTER",
                                rel_name,
                                f"All .translated blocks are identical to the source text (expected {lang_spec.bcp47}).",
                            )
                        )

    return errors, warnings


def lint_opf(
    orig_opf: Path,
    trans_opf: Path,
    lang_spec: LanguageSpec,
    mode: OutputMode,
) -> Tuple[List[LintIssue], List[LintIssue]]:
    errors: List[LintIssue] = []
    warnings: List[LintIssue] = []
    rel = trans_opf.name

    try:
        orig_root = ET.parse(orig_opf).getroot()
        trans_root = ET.parse(trans_opf).getroot()
    except ET.ParseError as exc:
        errors.append(LintIssue("error", "OPF_INVALID_XML", rel, f"Malformed OPF XML: {exc}"))
        return errors, warnings

    # 1. dc:language must be valid BCP-47 matching target
    trans_langs = [(e.text or "").strip() for e in trans_root.iter(f"{{{DC_NS}}}language")]
    if not trans_langs or not is_valid_bcp47(trans_langs[0]):
        errors.append(
            LintIssue(
                "error",
                "OPF_INVALID_LANGUAGE",
                rel,
                f"<dc:language> must be a valid BCP-47 code, got {trans_langs!r}.",
            )
        )
    elif not _matches_lang(trans_langs[0], lang_spec):
        errors.append(
            LintIssue(
                "error",
                "OPF_WRONG_LANGUAGE",
                rel,
                f"<dc:language> is {trans_langs[0]!r}, expected {lang_spec.bcp47!r}.",
            )
        )

    # 2. dc:title format: 译名（中译版） or 译名（双语对照版）
    expected_edition = (
        lang_spec.bilingual_edition_label
        if mode == OutputMode.BILINGUAL
        else lang_spec.pure_edition_label
    )
    expected_suffix = f"（{expected_edition}）"
    trans_titles = [(e.text or "").strip() for e in trans_root.iter(f"{{{DC_NS}}}title")]
    if not trans_titles or not trans_titles[0].endswith(expected_suffix):
        errors.append(
            LintIssue(
                "error",
                "OPF_TITLE_FORMAT",
                rel,
                f"Main <dc:title> must end with {expected_suffix!r}, got {trans_titles[:1]!r}.",
            )
        )

    # 3. dc:creator must NOT be translated or altered
    orig_creators = [
        ((e.text or "").strip(), dict(e.attrib))
        for e in orig_root.iter(f"{{{DC_NS}}}creator")
    ]
    trans_creators = [
        ((e.text or "").strip(), dict(e.attrib))
        for e in trans_root.iter(f"{{{DC_NS}}}creator")
    ]
    if orig_creators != trans_creators:
        errors.append(
            LintIssue(
                "error",
                "OPF_CREATOR_MODIFIED",
                rel,
                f"<dc:creator> must remain unchanged. Expected {orig_creators!r}, got {trans_creators!r}.",
            )
        )

    # 4. dc:identifier must append -<lang> or -<lang>-bilingual without altering id attr
    expected_id_suffix = (
        f"-{lang_spec.short_code}-bilingual"
        if mode == OutputMode.BILINGUAL
        else f"-{lang_spec.short_code}"
    )
    orig_ids = [
        ((e.text or "").strip(), e.attrib.get("id"))
        for e in orig_root.iter(f"{{{DC_NS}}}identifier")
    ]
    trans_ids = [
        ((e.text or "").strip(), e.attrib.get("id"))
        for e in trans_root.iter(f"{{{DC_NS}}}identifier")
    ]
    for (o_val, o_attr), (t_val, t_attr) in zip(orig_ids, trans_ids):
        if o_attr != t_attr:
            errors.append(
                LintIssue(
                    "error",
                    "OPF_IDENTIFIER_ATTR_CHANGED",
                    rel,
                    f"<dc:identifier> id attribute changed from {o_attr!r} to {t_attr!r}.",
                )
            )
        if not t_val.endswith(expected_id_suffix):
            errors.append(
                LintIssue(
                    "error",
                    "OPF_IDENTIFIER_SUFFIX",
                    rel,
                    f"<dc:identifier> must end with {expected_id_suffix!r}, got {t_val!r}.",
                )
            )

    # 5. dc:description: if originally present, must retain both translated and original text
    orig_descs = [(e.text or "").strip() for e in orig_root.iter(f"{{{DC_NS}}}description")]
    trans_descs = [(e.text or "").strip() for e in trans_root.iter(f"{{{DC_NS}}}description")]
    if orig_descs and orig_descs[0]:
        if not trans_descs or orig_descs[0] not in trans_descs[0]:
            errors.append(
                LintIssue(
                    "error",
                    "OPF_DESCRIPTION_MISSING_ORIGINAL",
                    rel,
                    "<dc:description> must retain the original foreign-language text alongside the translation.",
                )
            )
        elif trans_descs[0] == orig_descs[0]:
            errors.append(
                LintIssue(
                    "error",
                    "OPF_DESCRIPTION_UNTRANSLATED",
                    rel,
                    "<dc:description> was not translated.",
                )
            )

    # 6. dcterms:modified format if present
    for meta in trans_root.iter():
        if _local(meta.tag) == "meta" and meta.attrib.get("property") == "dcterms:modified":
            val = (meta.text or "").strip()
            if not _UTC_ISO_RE.match(val):
                errors.append(
                    LintIssue(
                        "error",
                        "OPF_MODIFIED_FORMAT",
                        rel,
                        f"dcterms:modified must be UTC YYYY-MM-DDTHH:MM:SSZ, got {val!r}.",
                    )
                )

    return errors, warnings


def lint_toc_ncx(
    orig_ncx: Path, trans_ncx: Path, lang_spec: Optional[LanguageSpec] = None
) -> Tuple[List[LintIssue], List[LintIssue]]:
    errors: List[LintIssue] = []
    warnings: List[LintIssue] = []
    rel = trans_ncx.name

    try:
        orig_root = parse_xml_file(orig_ncx)
        trans_root = parse_xml_file(trans_ncx)
    except ET.ParseError as exc:
        errors.append(LintIssue("error", "NCX_INVALID_XML", rel, f"Malformed NCX XML: {exc}"))
        return errors, warnings

    orig_srcs = [e.attrib.get("src") for e in orig_root.iter() if _local(e.tag) == "content"]
    trans_srcs = [e.attrib.get("src") for e in trans_root.iter() if _local(e.tag) == "content"]
    if orig_srcs != trans_srcs:
        errors.append(
            LintIssue("error", "NCX_SRC_MODIFIED", rel, "<content src> attributes were modified.")
        )

    orig_labels = [
        _collect_text(e) for e in orig_root.iter() if _local(e.tag) == "text"
    ]
    trans_labels = [
        _collect_text(e) for e in trans_root.iter() if _local(e.tag) == "text"
    ]
    # Check TOC does NOT concatenate original + translation (pure translated only!)
    if lang_spec is not None:
        for orig_lbl, trans_lbl in zip(orig_labels, trans_labels):
            if _is_bilingual_concat(orig_lbl, trans_lbl, lang_spec):
                errors.append(
                    LintIssue(
                        "error",
                        "TOC_BILINGUAL_CONCAT",
                        rel,
                        f"TOC entry must be translation-only, not concatenated with original: {trans_lbl!r}",
                    )
                )
    return errors, warnings


def lint_toc_xhtml(
    orig_toc: Path, trans_toc: Path, lang_spec: Optional[LanguageSpec] = None
) -> Tuple[List[LintIssue], List[LintIssue]]:
    errors: List[LintIssue] = []
    warnings: List[LintIssue] = []
    rel = trans_toc.name

    try:
        orig_root = parse_xml_file(orig_toc)
        trans_root = parse_xml_file(trans_toc)
    except ET.ParseError as exc:
        errors.append(LintIssue("error", "TOC_INVALID_XML", rel, f"Malformed TOC XHTML: {exc}"))
        return errors, warnings

    errors.extend(_check_html_lang(trans_root, rel, lang_spec))

    orig_hrefs = _extract_attrs(orig_root, "href")
    trans_hrefs = _extract_attrs(trans_root, "href")
    if orig_hrefs != trans_hrefs:
        errors.append(
            LintIssue("error", "TOC_HREF_MODIFIED", rel, "TOC href attributes were modified.")
        )

    def _nav_texts(root: ET.Element, nav_type: str) -> List[str]:
        out: List[str] = []
        for elem in root.iter():
            if _local(elem.tag) == "nav":
                etype = elem.attrib.get("{http://www.idpf.org/2007/ops}type", "")
                if nav_type in etype.split():
                    for a in elem.iter():
                        if _local(a.tag) == "a":
                            out.append(_collect_text(a))
        return out

    # page-list must remain untouched
    if _nav_texts(orig_root, "page-list") != _nav_texts(trans_root, "page-list"):
        errors.append(
            LintIssue(
                "error",
                "TOC_PAGELIST_MODIFIED",
                rel,
                '<nav epub:type="page-list"> entries must not be translated.',
            )
        )

    # toc and landmarks entries must not concatenate original + translation
    if lang_spec is not None:
        for nav_type in ("toc", "landmarks"):
            for o_txt, t_txt in zip(_nav_texts(orig_root, nav_type), _nav_texts(trans_root, nav_type)):
                if _is_bilingual_concat(o_txt, t_txt, lang_spec):
                    errors.append(
                        LintIssue(
                            "error",
                            "TOC_BILINGUAL_CONCAT",
                            rel,
                            f"TOC {nav_type} nav entry must be translation-only, not concatenated: {t_txt!r}",
                        )
                    )

    return errors, warnings


def lint_epub(
    source_epub: Path,
    output_epub: Path,
    target_lang: str,
    mode: OutputMode,
) -> LintReport:
    """Run all mechanical checks on a packaged ePub against its source ePub."""
    lang_spec = normalize_language(target_lang)
    errors: List[LintIssue] = []
    warnings: List[LintIssue] = []

    if not output_epub.is_file() or output_epub.stat().st_size == 0:
        errors.append(
            LintIssue("error", "EPUB_MISSING_OR_EMPTY", str(output_epub), "Output ePub is missing or 0 bytes.")
        )
        return LintReport(ok=False, target=str(output_epub), errors=errors, warnings=warnings)

    # 1. ZIP container invariants
    try:
        with zipfile.ZipFile(output_epub, "r") as zf:
            infos = zf.infolist()
            if not infos or infos[0].filename != "mimetype":
                errors.append(
                    LintIssue("error", "ZIP_MIMETYPE_NOT_FIRST", output_epub.name, "mimetype must be the first ZIP entry.")
                )
            elif infos[0].compress_type != zipfile.ZIP_STORED:
                errors.append(
                    LintIssue("error", "ZIP_MIMETYPE_COMPRESSED", output_epub.name, "mimetype must be uncompressed (ZIP_STORED).")
                )

            for info in infos:
                parts = set(Path(info.filename).parts)
                if parts & _FORBIDDEN_ARCHIVE_PARTS:
                    errors.append(
                        LintIssue("error", "ZIP_LEAKED_WORKDIR", info.filename, "Work directory leaked into ePub archive.")
                    )
                if Path(info.filename).suffix.lower() in _FORBIDDEN_ARCHIVE_EXTS:
                    errors.append(
                        LintIssue("error", "ZIP_LEAKED_ARTIFACT", info.filename, "Forbidden non-ePub artifact leaked into archive.")
                    )
    except zipfile.BadZipFile as exc:
        errors.append(LintIssue("error", "ZIP_CORRUPTED", output_epub.name, f"Invalid ZIP archive: {exc}"))
        return LintReport(ok=False, target=str(output_epub), errors=errors, warnings=warnings)

    # 2. Extract both source & output into temp directories for deep XML/content validation
    with tempfile.TemporaryDirectory() as tmp:
        orig_dir = Path(tmp) / "orig"
        out_dir = Path(tmp) / "out"
        for epub_path, dest_dir in ((source_epub, orig_dir), (output_epub, out_dir)):
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_resolved = dest_dir.resolve()
            with zipfile.ZipFile(epub_path, "r") as zf:
                for member in zf.infolist():
                    target_path = (dest_dir / member.filename).resolve()
                    if not (target_path == dest_resolved or str(target_path).startswith(str(dest_resolved) + os.sep)):
                        raise ValueError(f"Unsafe zip member path: {member.filename}")
                zf.extractall(dest_dir)

        orig_opf_rel, orig_cdir = locate_opf(orig_dir)
        out_opf_rel, out_cdir = locate_opf(out_dir)

        e, w = lint_opf(orig_dir / orig_opf_rel, out_dir / out_opf_rel, lang_spec, mode)
        errors.extend(e)
        warnings.extend(w)

        out_opf_root = ET.parse(out_dir / out_opf_rel).getroot()
        manifest: Dict[str, Dict[str, str]] = {}
        toc_ncx: Optional[str] = None
        toc_xhtml: Optional[str] = None
        css_files: List[str] = []

        for elem in out_opf_root.iter():
            if _local(elem.tag) == "item":
                iid = elem.attrib.get("id", "")
                href = elem.attrib.get("href", "")
                mt = elem.attrib.get("media-type", "")
                props = elem.attrib.get("properties", "")
                rel = join_epub_path(out_cdir, href)
                manifest[iid] = {"rel": rel, "mt": mt, "props": props}
                if mt == "application/x-dtbncx+xml":
                    toc_ncx = rel
                if "nav" in props.split():
                    toc_xhtml = rel
                if mt == "text/css":
                    css_files.append(rel)

        # Bilingual CSS check
        css_has_translated: Dict[str, bool] = {}
        if mode == OutputMode.BILINGUAL:
            for c in css_files:
                css_path = out_dir / c
                css_has_translated[c] = (
                    css_path.is_file()
                    and ".translated" in css_path.read_text(encoding="utf-8", errors="replace")
                )
            if not any(css_has_translated.values()):
                errors.append(
                    LintIssue("error", "BILINGUAL_CSS_MISSING", output_epub.name, "Bilingual mode requires .translated CSS rule.")
                )

        if toc_ncx and (orig_dir / toc_ncx).is_file() and (out_dir / toc_ncx).is_file():
            e, w = lint_toc_ncx(orig_dir / toc_ncx, out_dir / toc_ncx, lang_spec)
            errors.extend(e)
            warnings.extend(w)

        if toc_xhtml and (orig_dir / toc_xhtml).is_file() and (out_dir / toc_xhtml).is_file():
            e, w = lint_toc_xhtml(orig_dir / toc_xhtml, out_dir / toc_xhtml, lang_spec)
            errors.extend(e)
            warnings.extend(w)

        spine_rels: List[str] = []
        for elem in out_opf_root.iter():
            if _local(elem.tag) != "itemref":
                continue
            item = manifest.get(elem.attrib.get("idref", ""))
            if not item or item["mt"] != "application/xhtml+xml":
                continue
            spine_rels.append(item["rel"])

        guide_roles = parse_guide_roles(out_opf_root, out_cdir)
        spine_roles: List[Tuple[str, SpineRole]] = []
        total_spine = len(spine_rels)
        for idx, rel in enumerate(spine_rels):
            role = classify_spine_role(
                rel_path=rel,
                abs_path=orig_dir / rel,
                spine_index=idx,
                spine_total=total_spine,
                toc_xhtml=toc_xhtml,
                guide_roles=guide_roles,
            )
            spine_roles.append((rel, role))
            if rel == toc_xhtml:
                continue
            if (orig_dir / rel).is_file() and (out_dir / rel).is_file():
                if mode == OutputMode.BILINGUAL and role != SpineRole.TOC and any(css_has_translated.values()):
                    linked_css = _extract_linked_stylesheets(out_dir / rel, rel)
                    if linked_css and not any(css_has_translated.get(c, False) for c in linked_css):
                        errors.append(
                            LintIssue(
                                "error",
                                "BILINGUAL_CSS_MISSING",
                                rel,
                                f"Linked stylesheet(s) {linked_css} do not define a .translated CSS rule.",
                            )
                        )
                e, w = lint_xhtml_pair(
                    orig_dir / rel,
                    out_dir / rel,
                    rel,
                    lang_spec,
                    mode,
                    is_toc=(role == SpineRole.TOC),
                    is_backmatter=(role == SpineRole.BACKMATTER),
                )
                errors.extend(e)
                warnings.extend(w)

        cross_issues, _, _ = analyze_cross_file_consistency(
            orig_dir=orig_dir,
            trans_dir=out_dir,
            spine_roles=spine_roles,
            toc_ncx=toc_ncx,
            toc_xhtml=toc_xhtml,
            check_untranslated_headings=(mode == OutputMode.PURE),
            bilingual=(mode == OutputMode.BILINGUAL),
            target_lang=lang_spec.short_code,
        )
        for issue in cross_issues:
            if issue.severity == "error":
                errors.append(issue)
            else:
                warnings.append(issue)

    return LintReport(ok=len(errors) == 0, target=str(output_epub), errors=errors, warnings=warnings)
