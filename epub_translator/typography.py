"""CSS analysis and CJK typography normalization for pure-Chinese EPUB output."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional, Tuple

from .types import LanguageSpec

CJK_TYPOGRAPHY_MARKER = "/* CJK typography normalization (epub_translator) */"

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_IMPORTANT_RE = re.compile(r"\s*!important\s*$", re.IGNORECASE)
_NUMBER_UNIT_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*([a-z%]*)\s*$", re.IGNORECASE)

_BARE_OR_CLASSED_P_RE = re.compile(r"^(?:p(?:\.([A-Za-z0-9_-]+))?|\.([A-Za-z0-9_-]+))$", re.IGNORECASE)
_BARE_NOINDENT_CLASS_RE = re.compile(r"^\.(noindent|no-indent|first|first-para|firstpara)$", re.IGNORECASE)
_LIST_ITEM_SELECTOR_RE = re.compile(r"^(?:li(?:\.[A-Za-z0-9_-]+)*|\.[A-Za-z0-9_-]*list[A-Za-z0-9_-]*)$", re.IGNORECASE)
_NOTE_SELECTOR_RE = re.compile(r"^(?:(?:p|li)?\.([A-Za-z0-9_-]+))$", re.IGNORECASE)
_HEADING_OR_LI_RE = re.compile(r"^(?:h[1-6]|li)(?:\.[A-Za-z0-9_-]+)*$", re.IGNORECASE)

_NON_BODY_LONG_TOKENS = (
    "caption",
    "credit",
    "copyright",
    "dedication",
    "epigraph",
    "quote",
    "verse",
    "poem",
    "title",
    "head",
    "footnote",
    "endnote",
    "biblio",
    "index",
    "table",
    "center",
    "right",
    "header",
    "footer",
    "author",
    "figure",
    "list",
    "dropcap",
    "note",
    "cover",
    "illcap",
    "ornament",
)
_NON_BODY_PREFIX_RE = re.compile(
    r"^(?:cap|fig|ded|epi|bq|tit|tp|toc|nav|fn|bib|ix)[a-z0-9]*$",
    re.IGNORECASE,
)
_NON_BODY_EXACT_RE = re.compile(
    r"^(?:au|cn|ct|pt|col|code|pre|cr|ch)\d*$",
    re.IGNORECASE,
)
_NON_BODY_RAW_PREFIX_RE = re.compile(r"(?:^|[-_])(?:cr_|ch_)", re.IGNORECASE)

_NOTE_LONG_TOKENS = ("footnote", "endnote", "biblio", "index", "note")
_NOTE_PREFIX_RE = re.compile(r"^(?:fn|bib|ix)[a-z0-9]*$", re.IGNORECASE)
_INLINE_NOTE_TOKENS = ("ref", "noteref", "marker", "num", "link", "sup")


@dataclass(frozen=True)
class CssRule:
    selector: str
    declarations: Dict[str, str]


@dataclass
class CssProfile:
    tight_line_height_selectors: List[str] = field(default_factory=list)
    body_paragraph_selectors: List[str] = field(default_factory=list)
    zero_margin_body_selectors: List[str] = field(default_factory=list)
    short_indent_body_selectors: List[str] = field(default_factory=list)
    small_note_selectors: List[str] = field(default_factory=list)
    italic_heading_selectors: List[str] = field(default_factory=list)
    tight_list_selectors: List[str] = field(default_factory=list)


def is_chinese_lang(lang_spec: LanguageSpec) -> bool:
    return lang_spec.bcp47.lower().startswith("zh")


def _strip_important(value: str) -> str:
    return _IMPORTANT_RE.sub("", value).strip()


def _parse_number_unit(value: str) -> Optional[Tuple[float, str]]:
    match = _NUMBER_UNIT_RE.match(_strip_important(value))
    if not match:
        return None
    return float(match.group(1)), match.group(2).lower()


def _parse_em_equivalent(value: str) -> Optional[float]:
    parsed = _parse_number_unit(value)
    if parsed is None:
        return None
    num, unit = parsed
    if unit in ("em", "rem"):
        return num
    if unit == "%":
        return num / 100.0
    return None


def _parse_line_height_ratio(value: str) -> Optional[float]:
    parsed = _parse_number_unit(value)
    if parsed is None:
        return None
    num, unit = parsed
    if unit in ("", "em", "rem"):
        return num
    if unit == "%":
        return num / 100.0
    return None


def _is_zero_length(value: Optional[str]) -> bool:
    if value is None:
        return False
    parsed = _parse_number_unit(value)
    return parsed is not None and parsed[0] == 0.0


def _is_nonzero_length(value: Optional[str]) -> bool:
    if value is None:
        return False
    parsed = _parse_number_unit(value)
    return parsed is not None and parsed[0] != 0.0


def _effective_margins(
    declarations: Dict[str, str],
) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    top = right = bottom = left = None
    margin = declarations.get("margin")
    if margin is not None:
        parts = _strip_important(margin).split()
        if len(parts) == 1:
            top = right = bottom = left = parts[0]
        elif len(parts) == 2:
            top = bottom = parts[0]
            right = left = parts[1]
        elif len(parts) == 3:
            top, right, bottom, left = parts[0], parts[1], parts[2], parts[1]
        elif len(parts) >= 4:
            top, right, bottom, left = parts[0], parts[1], parts[2], parts[3]

    if "margin-top" in declarations:
        top = _strip_important(declarations["margin-top"])
    if "margin-right" in declarations:
        right = _strip_important(declarations["margin-right"])
    if "margin-bottom" in declarations:
        bottom = _strip_important(declarations["margin-bottom"])
    if "margin-left" in declarations:
        left = _strip_important(declarations["margin-left"])
    return top, right, bottom, left


def _is_non_body_class(class_name: str) -> bool:
    if _NON_BODY_RAW_PREFIX_RE.search(class_name):
        return True
    segments = [seg for seg in re.split(r"[-_]+", class_name.lower()) if seg]
    for seg in segments:
        if any(tok in seg for tok in _NON_BODY_LONG_TOKENS):
            return True
        if _NON_BODY_PREFIX_RE.match(seg) or _NON_BODY_EXACT_RE.match(seg):
            return True
    return False


def _is_note_class(class_name: str) -> bool:
    segments = [seg for seg in re.split(r"[-_]+", class_name.lower()) if seg]
    for seg in segments:
        if any(tok in seg for tok in _NOTE_LONG_TOKENS):
            return True
        if _NOTE_PREFIX_RE.match(seg):
            return True
    return False


def _is_inline_note_rule(class_name: str, decls: Dict[str, str]) -> bool:
    if _is_zero_length(decls.get("line-height")) or "vertical-align" in decls:
        return True
    display = _strip_important(decls.get("display", "")).lower()
    if display in ("inline", "inline-block"):
        return True
    segments = [seg for seg in re.split(r"[-_]+", class_name.lower()) if seg]
    for seg in segments:
        if seg in _INLINE_NOTE_TOKENS or seg.endswith("ref"):
            return True
    return False


def _parse_declarations(body: str) -> Dict[str, str]:
    decls: Dict[str, str] = {}
    for item in body.split(";"):
        if ":" not in item:
            continue
        prop, val = item.split(":", 1)
        prop_clean = prop.strip().lower()
        val_clean = val.strip()
        if prop_clean and val_clean:
            decls[prop_clean] = val_clean
    return decls


def parse_css_rules(css_text: str) -> List[CssRule]:
    cleaned = _CSS_COMMENT_RE.sub("", css_text)
    rules: List[CssRule] = []
    n = len(cleaned)
    i = 0

    while i < n:
        while i < n and cleaned[i].isspace():
            i += 1
        if i >= n:
            break

        if cleaned[i] == "@":
            while i < n and cleaned[i] not in "{;":
                i += 1
            if i >= n:
                break
            if cleaned[i] == ";":
                i += 1
                continue
            depth = 1
            i += 1
            while i < n and depth > 0:
                if cleaned[i] == "{":
                    depth += 1
                elif cleaned[i] == "}":
                    depth -= 1
                i += 1
            continue

        sel_start = i
        while i < n and cleaned[i] != "{":
            i += 1
        if i >= n:
            break
        raw_selector = cleaned[sel_start:i].strip()
        i += 1

        body_start = i
        depth = 1
        while i < n and depth > 0:
            if cleaned[i] == "{":
                depth += 1
            elif cleaned[i] == "}":
                depth -= 1
            i += 1
        body = cleaned[body_start : i - 1]
        decls = _parse_declarations(body)
        if not decls:
            continue

        for part in raw_selector.split(","):
            sel = " ".join(part.split())
            if sel:
                rules.append(CssRule(selector=sel, declarations=dict(decls)))

    return rules


def _is_body_paragraph_rule(selector: str, decls: Dict[str, str]) -> bool:
    match = _BARE_OR_CLASSED_P_RE.match(selector)
    if not match:
        return False
    class_name = match.group(1) or match.group(2)
    if class_name and _is_non_body_class(class_name):
        return False

    float_val = _strip_important(decls.get("float", "")).lower()
    if float_val in ("left", "right"):
        return False

    display_val = _strip_important(decls.get("display", "")).lower()
    if display_val in ("inline", "inline-block", "none"):
        return False

    if "vertical-align" in decls or _is_zero_length(decls.get("line-height")):
        return False

    text_align = _strip_important(decls.get("text-align", "")).lower()
    if text_align in ("center", "right"):
        return False

    if "text-indent" in decls:
        indent = _parse_number_unit(decls["text-indent"])
        if indent is not None and indent[0] < 0:
            return False

    top, right, bottom, left = _effective_margins(decls)
    if _is_nonzero_length(left) or _is_nonzero_length(right):
        return False

    if "font-size" in decls:
        fs_em = _parse_em_equivalent(decls["font-size"])
        if fs_em is not None and (fs_em < 0.9 or fs_em > 1.15):
            return False

    if class_name is None:
        return True

    has_signal = (
        text_align == "justify"
        or "text-indent" in decls
        or _is_zero_length(bottom)
        or _is_zero_length(top)
        or (
            "font-size" in decls
            and (_parse_em_equivalent(decls["font-size"]) == 1.0)
        )
    )
    return has_signal


def _append_unique(items: List[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _merge_declarations(bucket: Dict[str, str], decls: Dict[str, str]) -> None:
    for prop, val in decls.items():
        if prop == "margin":
            parts = _strip_important(val).split()
            if len(parts) == 1:
                t = r = b = l = parts[0]
            elif len(parts) == 2:
                t = b = parts[0]
                r = l = parts[1]
            elif len(parts) == 3:
                t, r, b, l = parts[0], parts[1], parts[2], parts[1]
            elif len(parts) >= 4:
                t, r, b, l = parts[0], parts[1], parts[2], parts[3]
            else:
                continue
            bucket["margin-top"] = t
            bucket["margin-right"] = r
            bucket["margin-bottom"] = b
            bucket["margin-left"] = l
            bucket["margin"] = val
        else:
            bucket[prop] = val


def analyze_css(css_text: str) -> CssProfile:
    merged: Dict[str, Dict[str, str]] = {}
    for rule in parse_css_rules(css_text):
        bucket = merged.setdefault(rule.selector, {})
        _merge_declarations(bucket, rule.declarations)

    profile = CssProfile()
    raw_body_set = set()

    for selector, decls in merged.items():
        if _is_body_paragraph_rule(selector, decls):
            _append_unique(profile.body_paragraph_selectors, selector)
            raw_body_set.add(selector)
        elif _BARE_NOINDENT_CLASS_RE.match(selector):
            _append_unique(profile.body_paragraph_selectors, selector)
            raw_body_set.add(selector)

    for selector, decls in merged.items():
        sel_lower = selector.lower()

        if sel_lower in ("html", "body") or selector in raw_body_set:
            if "line-height" in decls:
                lh = _parse_line_height_ratio(decls["line-height"])
                if lh is not None and 0 < lh < 1.45:
                    _append_unique(profile.tight_line_height_selectors, selector)

        if selector in raw_body_set:
            _, _, bottom, _ = _effective_margins(decls)
            if _is_zero_length(bottom):
                _append_unique(profile.zero_margin_body_selectors, selector)

            if "text-indent" in decls:
                indent_em = _parse_em_equivalent(decls["text-indent"])
                if indent_em is not None and 0 < indent_em < 1.8:
                    _append_unique(profile.short_indent_body_selectors, selector)

        note_match = _NOTE_SELECTOR_RE.match(selector)
        if note_match and not sel_lower.startswith("sup"):
            class_name = note_match.group(1)
            if (
                _is_note_class(class_name)
                and not _is_inline_note_rule(class_name, decls)
                and "font-size" in decls
            ):
                fs_em = _parse_em_equivalent(decls["font-size"])
                if fs_em is not None and 0 < fs_em <= 0.82:
                    _append_unique(profile.small_note_selectors, selector)

        if _HEADING_OR_LI_RE.match(selector):
            fs_style = _strip_important(decls.get("font-style", "")).lower()
            if fs_style in ("italic", "oblique"):
                _append_unique(profile.italic_heading_selectors, selector)

        if _LIST_ITEM_SELECTOR_RE.match(selector) and "line-height" in decls:
            lh = _parse_line_height_ratio(decls["line-height"])
            if lh is not None and 0 < lh < 1.45:
                _append_unique(profile.tight_list_selectors, selector)

    return profile


def build_cjk_typography_css(css_text: str, lang_spec: LanguageSpec) -> str:
    if not is_chinese_lang(lang_spec) or CJK_TYPOGRAPHY_MARKER in css_text:
        return ""

    profile = analyze_css(css_text)
    has_classed_rules = any("." in rule.selector for rule in parse_css_rules(css_text))
    classed_body_sels = [s for s in profile.body_paragraph_selectors if s.lower() != "p"]
    classed_zero_margin_sels = [s for s in profile.zero_margin_body_selectors if s.lower() != "p"]
    short_indent_sels = (
        [s for s in profile.short_indent_body_selectors if s.lower() != "p"]
        if has_classed_rules
        else list(profile.short_indent_body_selectors)
    )
    tight_body_lh_sels = [
        s
        for s in profile.tight_line_height_selectors
        if s.lower() not in ("html", "body") and not (has_classed_rules and s.lower() == "p")
    ]

    lines = [
        f"\n{CJK_TYPOGRAPHY_MARKER}",
        "body { line-height: 1.6; -webkit-hyphens: none; hyphens: none; }",
    ]
    if short_indent_sels:
        lines.append(
            f"{', '.join(short_indent_sels)} {{ text-indent: 2em; }}"
        )
    if classed_zero_margin_sels:
        lines.append(
            f"{', '.join(classed_zero_margin_sels)} {{ margin-bottom: 0.6em; }}"
        )
    if tight_body_lh_sels:
        lines.append(
            f"{', '.join(tight_body_lh_sels)} {{ line-height: 1.6; }}"
        )
    if classed_body_sels:
        small_sels = [f"{sel} > small:first-child" for sel in classed_body_sels]
        lines.append(
            f"{', '.join(small_sels)} {{ font-size: 1em; font-variant: normal; "
            "text-transform: none; }"
        )
    if profile.small_note_selectors:
        lines.append(
            f"{', '.join(profile.small_note_selectors)} {{ font-size: 0.88em; line-height: 1.55; }}"
        )
    if profile.italic_heading_selectors:
        lines.append(
            f"{', '.join(profile.italic_heading_selectors)} {{ font-style: normal; }}"
        )
    if profile.tight_list_selectors:
        lines.append(
            f"{', '.join(profile.tight_list_selectors)} {{ line-height: 1.6; margin-bottom: 0.35em; }}"
        )
    lines.append(
        'em, i { font-style: normal; font-family: "Kaiti SC", "STKaiti", "KaiTi", "FangSong", serif; }'
    )
    return "\n".join(lines) + "\n"


def apply_cjk_typography_css(css_text: str, lang_spec: LanguageSpec) -> str:
    addition = build_cjk_typography_css(css_text, lang_spec)
    if not addition:
        return css_text
    return css_text + addition
