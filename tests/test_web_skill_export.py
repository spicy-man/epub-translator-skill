"""Tests for exporting the web Skill folder and zip archive."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.export_web_skill import ALLOWED_SUFFIXES, SKILL_NAME, export_web_skill

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestWebSkillExport(unittest.TestCase):
    def test_export_contains_only_skill_md_and_package_py(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir, zip_path = export_web_skill(REPO_ROOT, Path(tmp))

            self.assertEqual(skill_dir.name, SKILL_NAME)
            self.assertTrue((skill_dir / "SKILL.md").is_file())
            self.assertTrue(zip_path.is_file())

            skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            match = re.search(r"^name:\s*([a-z0-9-]+)\s*$", skill_md, flags=re.MULTILINE)
            self.assertIsNotNone(match, "SKILL.md must declare a kebab-case name")
            self.assertEqual(match.group(1), SKILL_NAME)
            self.assertIn("--work-dir <work_dir>", skill_md)
            self.assertIn("main agent", skill_md.lower())

            exported_files = sorted(
                p.relative_to(skill_dir).as_posix() for p in skill_dir.rglob("*") if p.is_file()
            )
            source_py = sorted(
                f"epub_translator/{p.relative_to(REPO_ROOT / 'epub_translator').as_posix()}"
                for p in (REPO_ROOT / "epub_translator").rglob("*.py")
                if "__pycache__" not in p.parts
            )
            self.assertEqual(exported_files, sorted(["SKILL.md", *source_py]))

            for rel in exported_files:
                self.assertIn(Path(rel).suffix.lower(), ALLOWED_SUFFIXES)

            with zipfile.ZipFile(zip_path) as zf:
                names = sorted(zf.namelist())
            self.assertEqual(names, sorted(f"{SKILL_NAME}/{rel}" for rel in exported_files))

    def test_exported_skill_cli_runs_with_pythonpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir, _ = export_web_skill(REPO_ROOT, Path(tmp))
            env = os.environ.copy()
            env["PYTHONPATH"] = str(skill_dir)
            proc = subprocess.run(
                [sys.executable, "-m", "epub_translator", "--help"],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("inspect", proc.stdout)
            self.assertIn("package", proc.stdout)


if __name__ == "__main__":
    unittest.main()
