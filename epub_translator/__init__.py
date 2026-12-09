"""Typed, mechanically-verified ePub translation toolkit."""

from .types import (
    BatchAssignment,
    BatchPlan,
    EpubError,
    EpubInspection,
    EpubMetadata,
    LanguageSpec,
    LayoutIssue,
    LintIssue,
    LintReport,
    OutputMode,
)

__version__ = "2.0.0"

__all__ = [
    "__version__",
    "BatchAssignment",
    "BatchPlan",
    "EpubError",
    "EpubInspection",
    "EpubMetadata",
    "LanguageSpec",
    "LayoutIssue",
    "LintIssue",
    "LintReport",
    "OutputMode",
]
