---
name: epub-translator
description: Translate ePub e-books into a target language (pure or bilingual) using the bundled epub_translator Python toolkit, with style profiling, review, OPF updates, CJK typography normalization, and linting.
---

# ePub Translator

Run the bundled Python toolkit from a writable working directory by pointing `PYTHONPATH` at the folder containing this `SKILL.md` and `epub_translator/`:

```bash
PYTHONPATH="<skill_dir>" python3 -m epub_translator --help
```

1. Start with `inspect <source.epub>` to unpack the book and check DRM, layout issues, book size, resume state, and `opening_sample`.
2. Before translating chapters, confirm unspecified options with the user: target language (by default generate two books in one pass: one bilingual edition and one pure-translation edition, unless the user explicitly asks for only one), `--optimize-layout` (when `inspect` reports `layout_issues`), `large_book.recommendations` (when `inspect` reports `large_book.is_large_book`), and translation style. If `has_style_profile` is false, propose a style profile from `opening_sample` covering authorial voice/register, register guardrails, 2-3 calibrated `source -> target` sample translations, and initial key terms. Save the confirmed profile (only after confirmation) to `<work_dir>/_translated/style_profile.md` and reuse it across all chapters and resumes.
3. Run `plan <source.epub> --work-dir <work_dir>` and follow the staged batches in order (or in parallel if subagents are available) without pausing between rounds. Keep all `epub_translator` CLI commands (`inspect`, `plan`, `review`, `update-opf`, `package`) on the **main agent** in the main working directory, passing `--work-dir <work_dir>` explicitly.
4. Subagents only read source chapters and `<work_dir>/_translated/style_profile.md`, and write translated chapters and TOC files under `<work_dir>/_translated/<relative_path>`. Do **not** run `PYTHONPATH=... python3 -m epub_translator` inside a subagent (in isolated cloud sandboxes such as online Gemini, cross-session CLI execution triggers security blocks). Unless the user asked for pure-only, translate in `bilingual` mode: place each translated block immediately after the original with `class="translated"` and without duplicating `id` attributes (TOC and `<img alt>` stay translation-only).
5. After each round (using `--files` when `large_book.is_large_book` is true) or once all chapters are translated, have the main agent run `review <source.epub> --work-dir <work_dir> --lang <lang> --mode <bilingual|pure>` to check heading translations in context and fix (or dispatch targeted edits for) any per-file XML, ID, or completeness errors.
6. Run `update-opf --work-dir <work_dir> --lang <lang> --mode bilingual --title "<translated_title>"` (adding `--description "<translated_description>"` whenever `inspect` reports `metadata.description`, and `--subtitle` when multiple titles exist; or `--mode pure` for pure-only), then `package <source.epub> --work-dir <work_dir> --lang <lang> --mode both` (adding `--optimize-layout` if confirmed; or `--mode pure`/`--mode bilingual` for single-edition requests) to build and lint both `.epub` files in `output/`, and deliver the generated `.epub` file(s) to the user.
