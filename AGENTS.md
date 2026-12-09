# Workspace

Use `python3 -m epub_translator --help` for ePub inspect, batch planning, review, OPF metadata updates, packaging, and linting.
Translated chapters and TOC files go under `<work_dir>/_translated/<relative_path>`; in `bilingual` mode, place each translated block right after the original with `class="translated"` and without duplicating `id` attributes (TOC and `<img alt>` stay translation-only).
Before translating chapters, confirm unspecified options with the user: target language, mode (`pure`/`bilingual`), `--optimize-layout` (if `inspect` reports `layout_issues`), `large_book.recommendations` (if `inspect` reports `large_book.is_large_book`), and translation style — if `has_style_profile` is false, propose a brief style profile from the opening paragraphs and save the confirmed profile (only after confirmation) to `<work_dir>/_translated/style_profile.md` (reuse it on resume).
Follow `plan` batches in parallel without pausing between rounds; after each round (using `--files` when `large_book.is_large_book` is true) or once all chapters are translated, run `python3 -m epub_translator review <source> --lang <lang> --mode <mode>` to inspect heading translations in context (idioms, metaphors, allusions) and catch per-file XML/ID/completeness errors before packaging.
Run `python3 -m unittest discover -s tests` to verify code changes.
