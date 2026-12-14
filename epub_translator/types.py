"""Core data types and exceptions for epub_translator."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class EpubError(Exception):
    """Raised when an ePub violates structural or workflow invariants."""


class OutputMode(str, Enum):
    PURE = "pure"
    BILINGUAL = "bilingual"


class SpineRole(str, Enum):
    BODY = "body"
    BACKMATTER = "backmatter"
    TOC = "toc"


@dataclass(frozen=True)
class LanguageSpec:
    bcp47: str
    short_code: str
    zh_name: str
    pure_edition_label: str
    bilingual_edition_label: str = "双语对照版"


@dataclass
class EpubMetadata:
    titles: List[str] = field(default_factory=list)
    creators: List[str] = field(default_factory=list)
    language: Optional[str] = None
    description: Optional[str] = None
    subjects: List[str] = field(default_factory=list)
    identifiers: List[str] = field(default_factory=list)
    modified: Optional[str] = None


@dataclass
class LayoutIssue:
    code: str
    file: str
    detail: str


@dataclass
class SpineItem:
    id: str
    href: str
    rel_path: str
    size_bytes: int
    size_bucket: str
    translated: bool
    role: SpineRole = SpineRole.BODY


@dataclass
class LargeBookInfo:
    is_large_book: bool
    spine_count: int
    total_xhtml_bytes: int
    oversized_files: List[str] = field(default_factory=list)
    recommended_max_workers: int = 3
    recommendations: List[str] = field(default_factory=list)


@dataclass
class EpubInspection:
    source_path: str
    work_dir: str
    opf_path: str
    content_dir: str
    metadata: EpubMetadata
    spine: List[SpineItem]
    toc_ncx: Optional[str]
    toc_xhtml: Optional[str]
    css_files: List[str]
    is_fixed_layout: bool
    non_utf8_files: List[str]
    layout_issues: List[LayoutIssue]
    resumed_count: int
    has_style_profile: bool
    large_book: LargeBookInfo = field(default_factory=lambda: LargeBookInfo(False, 0, 0))
    nav_items: List[SpineItem] = field(default_factory=list)
    invalid_translated_files: List[str] = field(default_factory=list)
    opening_sample: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BatchAssignment:
    worker_index: int
    files: List[str]
    total_bytes: int


@dataclass
class BatchPlan:
    remaining_count: int
    skipped_files: List[str]
    size_summary: Dict[str, int]
    mode: str  # "none" | "direct" | "parallel"
    round_assignments: List[BatchAssignment]
    deferred_files: List[str]
    phase: str = "done"  # "body" | "backmatter" | "toc" | "done"
    phase_deferred_files: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class LintIssue:
    severity: str  # "error" | "warning"
    code: str
    file: str
    message: str


@dataclass
class LintReport:
    ok: bool
    target: str
    errors: List[LintIssue] = field(default_factory=list)
    warnings: List[LintIssue] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class HeadingEntry:
    tag: str
    css_class: str
    elem_id: str
    orig: str
    translated: str
    context_orig: str
    context_translated: str


@dataclass
class FileReview:
    file: str
    role: str
    headings: List[HeadingEntry] = field(default_factory=list)


@dataclass
class ItalicVariant:
    orig: str
    occurrences: Dict[str, List[str]] = field(default_factory=dict)
    consistent: bool = True


@dataclass
class ReviewReport:
    work_dir: str
    reviewed_files: List[FileReview] = field(default_factory=list)
    body_title_map: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    italic_refs: List[ItalicVariant] = field(default_factory=list)
    issues: List[LintIssue] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
