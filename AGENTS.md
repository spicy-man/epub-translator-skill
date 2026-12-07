# Workspace

Use `python3 -m epub_translator --help` for ePub inspect, batch planning, OPF metadata updates, packaging, and linting.
Translated chapters and TOC files go under `<work_dir>/_translated/<relative_path>`.
Before translating chapters, confirm unspecified options with the user: target language, mode (`pure`/`bilingual`), `--optimize-layout` (if `inspect` reports `layout_issues`), and translation style — if `has_style_profile` is false, propose a brief style profile from the opening paragraphs and save the confirmed profile to `<work_dir>/_translated/style_profile.md` (reuse it on resume).
Run `python3 -m unittest discover -s tests` to verify code changes.
