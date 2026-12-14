"""Unit and integration tests for epub_translator."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from epub_translator.cli import main as cli_main
from epub_translator.epub_io import DC_NS, classify_spine_role, inspect_epub, plan_batches
from epub_translator.linter import lint_epub
from epub_translator.naming import (
    build_output_path,
    is_valid_bcp47,
    normalize_language,
    resolve_input_path,
    sanitize_stem,
)
from epub_translator.review import review_translations
from epub_translator.transforms import package_epub, update_opf_metadata
from epub_translator.types import EpubError, OutputMode, SpineRole
from epub_translator.typography import CJK_TYPOGRAPHY_MARKER
from tests.fixtures import _write_epub, create_rich_epub, create_sample_epub


class TestNaming(unittest.TestCase):
    def test_sanitize_stem_strips_download_site_tags(self) -> None:
        self.assertEqual(
            sanitize_stem("The Theft of a Decade (Joseph C. Sternberg) (z-library.sk, 1lib.sk, z-lib.sk)(1).epub"),
            "The Theft of a Decade (Joseph C. Sternberg)",
        )
        self.assertEqual(
            sanitize_stem("Clean Code (Z-Library).epub"),
            "Clean Code",
        )
        self.assertEqual(
            sanitize_stem("Design Patterns (z-lib.org) .epub"),
            "Design Patterns",
        )

    def test_output_path_pure_and_bilingual(self) -> None:
        lang = normalize_language("Chinese")
        self.assertEqual(lang.bcp47, "zh-CN")
        src = Path("/tmp/Systems (Z-Library).epub")
        out_dir = Path("/tmp/output")
        self.assertEqual(
            build_output_path(src, lang, OutputMode.PURE, out_dir).name,
            "Systems_中文.epub",
        )
        self.assertEqual(
            build_output_path(src, lang, OutputMode.BILINGUAL, out_dir).name,
            "Systems_中文双语.epub",
        )

    def test_bcp47_validation(self) -> None:
        self.assertTrue(is_valid_bcp47("zh-CN"))
        self.assertTrue(is_valid_bcp47("ja"))
        self.assertFalse(is_valid_bcp47("Chinese"))

    def test_resolve_input_from_input_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            epub = create_sample_epub(root / "input" / "demo.epub")
            self.assertEqual(resolve_input_path("demo.epub", root), epub.resolve())
            self.assertEqual(resolve_input_path("demo", root), epub.resolve())


class TestInspectionAndPlanning(unittest.TestCase):
    def test_drm_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            epub = create_sample_epub(root / "drm.epub", with_drm=True)
            with self.assertRaises(EpubError) as ctx:
                inspect_epub(epub, root / "_work" / "drm")
            self.assertIn("DRM", str(ctx.exception))

    def test_layout_and_fixed_layout_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            epub = create_sample_epub(
                root / "book.epub", with_layout_issues=True, fixed_layout=True
            )
            info = inspect_epub(epub, root / "_work" / "book")
            self.assertTrue(info.is_fixed_layout)
            codes = {issue.code for issue in info.layout_issues}
            self.assertIn("DIV_PARAGRAPHS", codes)
            self.assertIn("CSS_MARGIN_ZERO", codes)
            self.assertIn("CSS_SMALL_FONT_SIZE", codes)
            self.assertEqual(len(info.spine), 2)

    def test_plan_batches_respects_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "_work" / "book"
            epub = create_sample_epub(root / "book.epub")
            info = inspect_epub(epub, work)
            plan = plan_batches(info)
            self.assertEqual(plan.mode, "parallel")
            self.assertEqual(plan.phase, "body")
            self.assertEqual(plan.remaining_count, 4)
            self.assertEqual(len(plan.round_assignments), 2)
            self.assertEqual(plan.phase_deferred_files, ["OEBPS/toc.ncx", "OEBPS/toc.xhtml"])

            # Mark ch01 translated -> only 1 body remaining -> direct mode
            cp = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text("<html/>", encoding="utf-8")
            info2 = inspect_epub(epub, work)
            plan2 = plan_batches(info2)
            self.assertEqual(plan2.mode, "direct")
            self.assertEqual(plan2.phase, "body")
            self.assertEqual(plan2.remaining_count, 3)
            self.assertEqual(plan2.skipped_files, ["OEBPS/Text/ch01.xhtml"])

    def test_inspect_detects_large_book_and_oversized_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            small_epub = create_sample_epub(root / "small.epub")
            small_info = inspect_epub(small_epub, root / "_work" / "small")
            self.assertFalse(small_info.large_book.is_large_book)
            self.assertEqual(small_info.large_book.recommended_max_workers, 3)
            self.assertEqual(small_info.large_book.oversized_files, [])

            # >=30 spine files triggers large_book
            files_30 = {
                "META-INF/container.xml": (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
                ),
            }
            manifest_items = []
            spine_items = []
            for idx in range(1, 31):
                cid = f"ch{idx:02d}"
                href = f"Text/{cid}.xhtml"
                manifest_items.append(f'<item id="{cid}" href="{href}" media-type="application/xhtml+xml"/>')
                spine_items.append(f'<itemref idref="{cid}"/>')
                files_30[f"OEBPS/{href}"] = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Short chapter.</p></body></html>'
                )
            files_30["OEBPS/content.opf"] = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">u1</dc:identifier>'
                '<dc:title>Large</dc:title><dc:language>en</dc:language></metadata>'
                f'<manifest>{"".join(manifest_items)}</manifest><spine>{"".join(spine_items)}</spine></package>'
            )
            epub_30 = _write_epub(root / "many.epub", files_30)
            info_30 = inspect_epub(epub_30, root / "_work" / "many")
            self.assertTrue(info_30.large_book.is_large_book)
            self.assertEqual(info_30.large_book.spine_count, 30)
            self.assertEqual(info_30.large_book.recommended_max_workers, 6)
            self.assertTrue(any("--max-workers 6" in r for r in info_30.large_book.recommendations))

            # >200KB single chapter triggers oversized_files + large_book
            big_text = ("Long analytical paragraph for testing oversized chapters. " * 4000)
            files_over = {
                "META-INF/container.xml": files_30["META-INF/container.xml"],
                "OEBPS/content.opf": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">u2</dc:identifier>'
                    '<dc:title>Oversized</dc:title><dc:language>en</dc:language></metadata>'
                    '<manifest><item id="c1" href="Text/big.xhtml" media-type="application/xhtml+xml"/></manifest>'
                    '<spine><itemref idref="c1"/></spine></package>'
                ),
                "OEBPS/Text/big.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    f'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>{big_text}</p></body></html>'
                ),
            }
            epub_over = _write_epub(root / "over.epub", files_over)
            info_over = inspect_epub(epub_over, root / "_work" / "over")
            self.assertTrue(info_over.large_book.is_large_book)
            self.assertEqual(info_over.large_book.oversized_files, ["OEBPS/Text/big.xhtml"])
            self.assertTrue(any("chunks" in r for r in info_over.large_book.recommendations))

    def test_index_suffix_variant_classified_as_backmatter_not_calibre_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx_k = root / "39-indexK.xhtml"
            idx_k.write_text('<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Index</h1></body></html>', encoding="utf-8")
            calibre = root / "index_split_011.html"
            calibre.write_text('<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Chapter 5</h1></body></html>', encoding="utf-8")

            self.assertEqual(
                classify_spine_role("OEBPS/Book2/39-indexK.xhtml", idx_k, 8, 10, None, {}),
                SpineRole.BACKMATTER,
            )
            self.assertEqual(
                classify_spine_role("index_split_011.html", calibre, 8, 10, None, {}),
                SpineRole.BODY,
            )

    def test_inspect_and_plan_requeue_corrupted_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "_work" / "book"
            epub = create_sample_epub(root / "book.epub")
            inspect_epub(epub, work)

            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)
            # Valid chapter stub
            (t_root / "Text" / "ch01.xhtml").write_text(
                '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>好</p></body></html>',
                encoding="utf-8",
            )
            # Truncated XHTML (missing closing tags) & malformed toc.ncx
            (t_root / "Text" / "ch02.xhtml").write_text(
                '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>写到一半',
                encoding="utf-8",
            )
            (t_root / "toc.ncx").write_text("<ncx><navMap>", encoding="utf-8")

            info = inspect_epub(epub, work)
            by_rel = {item.rel_path: item for item in info.spine + info.nav_items}
            self.assertTrue(by_rel["OEBPS/Text/ch01.xhtml"].translated)
            self.assertFalse(by_rel["OEBPS/Text/ch02.xhtml"].translated)
            self.assertFalse(by_rel["OEBPS/toc.ncx"].translated)
            self.assertEqual(
                set(info.invalid_translated_files),
                {"OEBPS/Text/ch02.xhtml", "OEBPS/toc.ncx"},
            )

            plan = plan_batches(info)
            self.assertEqual(plan.phase, "body")
            self.assertEqual(plan.skipped_files, ["OEBPS/Text/ch01.xhtml"])
            self.assertEqual(plan.round_assignments[0].files, ["OEBPS/Text/ch02.xhtml"])
            self.assertIn("OEBPS/toc.ncx", plan.phase_deferred_files)

    def test_plan_schedules_non_spine_toc_files_before_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "_work" / "book"
            epub = create_sample_epub(root / "book.epub")
            inspect_epub(epub, work)

            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)
            for name in ("ch01.xhtml", "ch02.xhtml"):
                (t_root / "Text" / name).write_text(
                    '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>译文</p></body></html>',
                    encoding="utf-8",
                )

            plan_toc = plan_batches(inspect_epub(epub, work))
            self.assertEqual(plan_toc.phase, "toc")
            self.assertEqual(plan_toc.mode, "parallel")
            scheduled = {f for a in plan_toc.round_assignments for f in a.files}
            self.assertEqual(scheduled, {"OEBPS/toc.ncx", "OEBPS/toc.xhtml"})

            (t_root / "toc.ncx").write_text(
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap/></ncx>',
                encoding="utf-8",
            )
            (t_root / "toc.xhtml").write_text(
                '<html xmlns="http://www.w3.org/1999/xhtml"><body/></html>',
                encoding="utf-8",
            )
            plan_done = plan_batches(inspect_epub(epub, work))
            self.assertEqual(plan_done.phase, "done")
            self.assertEqual(plan_done.mode, "none")

    def test_inspect_and_plan_reuse_unpacked_workdir_until_source_changes_or_forced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "_work" / "cached_book"
            epub = create_sample_epub(root / "input" / "cached.epub")

            inspect_epub(epub, work)
            self.assertTrue((work / ".unpack_stamp.json").is_file())

            with mock.patch("epub_translator.epub_io.unpack_epub", side_effect=AssertionError("should not re-unpack")):
                info2 = inspect_epub(epub, work)
                self.assertEqual(len(info2.spine), 2)
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = cli_main(["--repo-root", str(root), "plan", str(epub), "--work-dir", str(work)])
                self.assertEqual(rc, 0)

            with mock.patch("epub_translator.epub_io.unpack_epub", wraps=__import__("epub_translator.epub_io", fromlist=["unpack_epub"]).unpack_epub) as spy:
                inspect_epub(epub, work, force_unpack=True)
                self.assertEqual(spy.call_count, 1)
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = cli_main(["--repo-root", str(root), "plan", str(epub), "--work-dir", str(work), "--force-unpack"])
                self.assertEqual(rc, 0)
                self.assertEqual(spy.call_count, 2)

                # Changing source file triggers automatic re-unpack
                create_sample_epub(epub, with_layout_issues=True)
                info3 = inspect_epub(epub, work)
                self.assertEqual(spy.call_count, 3)
                self.assertTrue(bool(info3.layout_issues))

            # Stamp file must never leak into packaged ePub
            out = package_epub(work, epub, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                self.assertNotIn(".unpack_stamp.json", zf.namelist())


class TestTransformsAndLinter(unittest.TestCase):
    def _populate_translated_pure(self, work: Path, *, break_code: bool = False) -> None:
        t_root = work / "_translated" / "OEBPS"
        (t_root / "Text").mkdir(parents=True, exist_ok=True)

        code_body = (
            'def 验证_epub(path: str) -> bool:\n    return path.endswith(".epub")'
            if break_code
            else 'def verify_epub(path: str) -> bool:\n    return path.endswith(".epub")'
        )
        (t_root / "Text" / "ch01.xhtml").write_text(
            f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head>
  <title>Chapter 1</title>
  <link rel="stylesheet" type="text/css" href="../Styles/main.css"/>
</head>
<body>
  <h1 id="top">第一章：可执行规则</h1>
  <p>这是现代工程师在<strong>Python</strong>编程中一个<em>非常重要</em>的概念。</p>
  <p>优秀的系统会将脆弱的文档转化为<em>经过验证的代码</em>和自动化检查。</p>
  <pre><code>{code_body}</code></pre>
  <p><img src="../Images/fig1.png" alt="流水线架构图"/></p>
</body>
</html>
""",
            encoding="utf-8",
        )
        (t_root / "Text" / "ch02.xhtml").write_text(
            """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head>
  <title>Chapter 2</title>
  <link rel="stylesheet" type="text/css" href="../Styles/main.css"/>
</head>
<body>
  <h1>第二章：实证消融</h1>
  <p>在第二章中，我们将衡量额外指令是否真正改善结果。</p>
  <p>当一条规则可以由编译器或检查器验证时，纯文本只会浪费上下文。</p>
  <p><a href="ch01.xhtml#top">返回第一章</a></p>
</body>
</html>
""",
            encoding="utf-8",
        )
        (t_root / "toc.ncx").write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="urn:uuid:12345678-1234-1234-1234-123456789abc"/></head>
  <docTitle><text>验证系统</text></docTitle>
  <navMap>
    <navPoint id="np-1" playOrder="1">
      <navLabel><text>第一章：可执行规则</text></navLabel>
      <content src="Text/ch01.xhtml"/>
    </navPoint>
    <navPoint id="np-2" playOrder="2">
      <navLabel><text>第二章：实证消融</text></navLabel>
      <content src="Text/ch02.xhtml"/>
    </navPoint>
  </navMap>
</ncx>
""",
            encoding="utf-8",
        )
        (t_root / "toc.xhtml").write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">
<head><title>Table of Contents</title></head>
<body>
  <nav epub:type="toc">
    <h1>目录</h1>
    <ol>
      <li><a href="Text/ch01.xhtml">第一章：可执行规则</a></li>
      <li><a href="Text/ch02.xhtml">第二章：实证消融</a></li>
    </ol>
  </nav>
  <nav epub:type="landmarks">
    <ol>
      <li><a epub:type="bodymatter" href="Text/ch01.xhtml">开始阅读</a></li>
    </ol>
  </nav>
  <nav epub:type="page-list">
    <ol>
      <li><a href="Text/ch01.xhtml#p1">1</a></li>
      <li><a href="Text/ch02.xhtml#p2">2</a></li>
    </ol>
  </nav>
</body>
</html>
""",
            encoding="utf-8",
        )
        # Drop a stray file in _translated to verify packager strips it
        (work / "_translated" / "style_profile.md").write_text("Genre: tech\n", encoding="utf-8")

    def test_end_to_end_pure_package_and_lint_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "Systems (Z-Library).epub")
            work = root / "_work" / "Systems (Z-Library)_translation_work"
            inspect_epub(src, work)
            self._populate_translated_pure(work)

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="验证系统",
                translated_subtitle="可执行规则实战指南",
                translated_description="面向<可靠>工作流的类型、检查与测试简明指南。",
            )

            out = package_epub(
                work_dir=work,
                source_path=src,
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                output_dir=root / "output",
            )
            self.assertEqual(out.name, "Systems_中文.epub")

            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertTrue(report.ok, f"Unexpected lint errors: {report.errors}")

            with zipfile.ZipFile(out, "r") as zf:
                names = zf.namelist()
                self.assertEqual(names[0], "mimetype")
                self.assertNotIn("style_profile.md", names)
                opf_root = ET.fromstring(zf.read("OEBPS/content.opf"))
                titles = [e.text for e in opf_root.iter(f"{{{DC_NS}}}title")]
                self.assertEqual(titles, ["验证系统（中译版）", "可执行规则实战指南"])
                creators = [e.text for e in opf_root.iter(f"{{{DC_NS}}}creator")]
                self.assertEqual(creators, ["Jane Doe"])

    def test_linter_catches_code_block_translation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "Systems.epub")
            work = root / "_work" / "Systems_translation_work"
            inspect_epub(src, work)
            self._populate_translated_pure(work, break_code=True)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="验证系统",
                translated_description="简明指南。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("CODE_BLOCK_MODIFIED", codes)

    def test_layout_optimization_and_bilingual_css(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(
                root / "input" / "LayoutTest.epub",
                with_layout_issues=True,
                include_css=False,
            )
            work = root / "_work" / "LayoutTest_translation_work"
            inspect_epub(src, work)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="排版测试",
                translated_description="测试描述。",
            )
            out = package_epub(
                work,
                src,
                "zh-CN",
                OutputMode.BILINGUAL,
                root / "output",
                optimize_layout=True,
            )
            with zipfile.ZipFile(out, "r") as zf:
                self.assertIn("OEBPS/Styles/bilingual.css", zf.namelist())
                ch1 = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
                self.assertIn('<p class="calibre1">', ch1)
                self.assertIn("bilingual.css", ch1)

    def test_linter_catches_toc_bilingual_concat_and_pagelist_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "TocTest.epub")
            work = root / "_work" / "TocTest_translation_work"
            inspect_epub(src, work)
            self._populate_translated_pure(work)
            # Corrupt toc.xhtml: concatenate English + Chinese and mutate page-list
            bad_toc = (work / "_translated" / "OEBPS" / "toc.xhtml").read_text(encoding="utf-8")
            bad_toc = bad_toc.replace("第一章：可执行规则", "Chapter 1: Executable Rules 第一章：可执行规则")
            bad_toc = bad_toc.replace(">1<", ">第一页<")
            (work / "_translated" / "OEBPS" / "toc.xhtml").write_text(bad_toc, encoding="utf-8")
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="目录测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("TOC_BILINGUAL_CONCAT", codes)
            self.assertIn("TOC_PAGELIST_MODIFIED", codes)

    def test_linter_catches_duplicate_and_missing_html_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "Ids.epub")
            work = root / "_work" / "Ids_translation_work"
            inspect_epub(src, work)
            self._populate_translated_pure(work)

            # 1) Bilingual clone duplicating id="top" triggers DUPLICATE_HTML_ID
            ch1_path = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            ch1_text = ch1_path.read_text(encoding="utf-8")
            ch1_dup = ch1_text.replace(
                '<h1 id="top">第一章：可执行规则</h1>',
                '<h1 id="top">Chapter 1: Executable Rules</h1>\n  <h1 id="top" class="translated">第一章：可执行规则</h1>',
            )
            ch1_path.write_text(ch1_dup, encoding="utf-8")

            # 2) Dropping original id in ch02 triggers ATTR_ID_MODIFIED
            ch2_path = work / "_translated" / "OEBPS" / "Text" / "ch02.xhtml"
            ch2_orig = work / "OEBPS" / "Text" / "ch02.xhtml"
            ch2_orig.write_text(
                ch2_orig.read_text(encoding="utf-8").replace("<p>", '<p id="keep-me">', 1),
                encoding="utf-8",
            )
            # Repack source epub with modified ch02 containing id="keep-me" and duplicate pre-existing id="src-dup"
            with zipfile.ZipFile(src, "r") as zin:
                src_files = {name: zin.read(name).decode("utf-8", errors="replace") for name in zin.namelist() if name != "mimetype"}
            src_files["OEBPS/Text/ch02.xhtml"] = (
                src_files["OEBPS/Text/ch02.xhtml"]
                .replace("<p>", '<p id="keep-me">', 1)
                .replace("</body>", '<p id="src-dup">A</p><p id="src-dup">B</p></body>')
            )
            _write_epub(src, src_files)
            ch2_path.write_text(
                ch2_path.read_text(encoding="utf-8").replace(
                    "</body>", '<p id="src-dup">甲</p><p id="src-dup">乙</p></body>'
                ),
                encoding="utf-8",
            )

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="编号测试",
                translated_description="测试。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.BILINGUAL, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.BILINGUAL)
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("DUPLICATE_HTML_ID", codes)
            self.assertIn("ATTR_ID_MODIFIED", codes)
            # Pre-existing duplicate id="src-dup" in source must NOT trigger DUPLICATE_HTML_ID
            dup_msgs = [e.message for e in report.errors if e.code == "DUPLICATE_HTML_ID"]
            self.assertTrue(all("src-dup" not in m for m in dup_msgs))

    def test_bilingual_without_css_preserves_opf_creator_attributes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "NoCss.epub", include_css=False)
            work = root / "_work" / "NoCss_translation_work"
            inspect_epub(src, work)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="无样式表测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.BILINGUAL, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                opf_root = ET.fromstring(zf.read("OEBPS/content.opf"))
                creators = list(opf_root.iter(f"{{{DC_NS}}}creator"))
                self.assertEqual(len(creators), 1)
                self.assertEqual(
                    creators[0].attrib.get("{http://www.idpf.org/2007/opf}file-as"),
                    "Doe, Jane",
                )
                self.assertEqual(
                    creators[0].attrib.get("{http://www.idpf.org/2007/opf}role"),
                    "aut",
                )

    def test_linter_catches_img_alt_bilingual_concat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "AltTest.epub")
            work = root / "_work" / "AltTest_translation_work"
            inspect_epub(src, work)
            self._populate_translated_pure(work)
            ch1_path = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            ch1_path.write_text(
                ch1_path.read_text(encoding="utf-8").replace(
                    'alt="流水线架构图"',
                    'alt="流水线架构图 (Architecture diagram of the pipeline)"',
                ),
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="图片属性测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertFalse(report.ok)
            self.assertIn("IMG_ALT_BILINGUAL_CONCAT", {e.code for e in report.errors})

    def test_layout_optimizer_skips_nested_div_wrappers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "Nested.epub", with_layout_issues=True)
            work = root / "_work" / "Nested_translation_work"
            inspect_epub(src, work)
            ch1 = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            ch1.parent.mkdir(parents=True, exist_ok=True)
            ch1.write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Ch1</title></head>
<body>
  <div class="item"><div class="inner">保留外层嵌套结构</div></div>
  <div class="calibre1">普通叶子段落</div>
</body>
</html>
""",
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="嵌套测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output", optimize_layout=True)
            with zipfile.ZipFile(out, "r") as zf:
                out_ch1 = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
                # Must parse cleanly as valid XML and only convert leaf paragraph div
                ET.fromstring(out_ch1)
                self.assertIn('<div class="item"><div class="inner">保留外层嵌套结构</div></div>', out_ch1)
                self.assertIn('<p class="calibre1">普通叶子段落</p>', out_ch1)

    def test_package_preserves_sibling_top_level_asset_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "SiblingAssets.epub")
            with zipfile.ZipFile(src, "a") as zf:
                zf.writestr("images/cover.png", b"PNGDATA", compress_type=zipfile.ZIP_DEFLATED)
                zf.writestr("fonts/body.ttf", b"TTFDATA", compress_type=zipfile.ZIP_DEFLATED)

            work = root / "_work" / "SiblingAssets_translation_work"
            inspect_epub(src, work)
            self._populate_translated_pure(work)
            (work / "_scratch").mkdir(exist_ok=True)
            (work / "_scratch" / "tmp.txt").write_text("ignore", encoding="utf-8")
            (work / "notes.md").write_text("ignore", encoding="utf-8")

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="同级资源测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("images/cover.png", names)
                self.assertIn("fonts/body.ttf", names)
                self.assertNotIn("notes.md", names)
                self.assertFalse(any(n.startswith("_scratch/") for n in names))

    def test_bilingual_multi_css_injection_and_linter_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "META-INF/container.xml": (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
                ),
                "OEBPS/content.opf": (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    '<dc:identifier id="id">urn:uuid:multi-css</dc:identifier>'
                    '<dc:title>Multi CSS</dc:title><dc:creator>Author</dc:creator>'
                    '<dc:language>en</dc:language><dc:description>Desc.</dc:description></metadata>'
                    '<manifest>'
                    '<item id="cover-css" href="Styles/cover.css" media-type="text/css"/>'
                    '<item id="body-css" href="Styles/body.css" media-type="text/css"/>'
                    '<item id="ch01" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/>'
                    '</manifest><spine><itemref idref="ch01"/></spine></package>'
                ),
                "OEBPS/Styles/cover.css": ".cover { text-align: center; }\n",
                "OEBPS/Styles/body.css": "body { font-family: serif; }\n",
                "OEBPS/Text/ch01.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
                    '<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/body.css"/></head>'
                    '<body><h1>Chapter One</h1><p>This is a full body paragraph for testing multi stylesheet bilingual injection.</p></body></html>'
                ),
            }
            src = _write_epub(root / "input" / "MultiCss.epub", files)
            work = root / "_work" / "MultiCss_translation_work"
            inspect_epub(src, work)
            ch1_t = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            ch1_t.parent.mkdir(parents=True, exist_ok=True)
            ch1_t.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                '<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/body.css"/></head>'
                '<body><h1>Chapter One</h1><h1 class="translated">第一章</h1>'
                '<p>This is a full body paragraph for testing multi stylesheet bilingual injection.</p>'
                '<p class="translated">这是用于测试多样式表双语注入的完整正文段落。</p></body></html>',
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="多样式表测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.BILINGUAL, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                self.assertIn(".translated", zf.read("OEBPS/Styles/cover.css").decode("utf-8"))
                self.assertIn(".translated", zf.read("OEBPS/Styles/body.css").decode("utf-8"))
            report = lint_epub(src, out, "zh-CN", OutputMode.BILINGUAL)
            self.assertTrue(report.ok, f"Unexpected errors: {report.errors}")

            # If only cover.css has .translated and body.css does not, linter must catch it.
            broken = root / "output" / "broken.epub"
            with zipfile.ZipFile(out, "r") as zin:
                broken_files = {
                    n: zin.read(n).decode("utf-8")
                    for n in zin.namelist()
                    if n != "mimetype"
                }
            broken_files["OEBPS/Styles/body.css"] = "body { font-family: serif; }\n"
            _write_epub(broken, broken_files)
            bad_report = lint_epub(src, broken, "zh-CN", OutputMode.BILINGUAL)
            self.assertFalse(bad_report.ok)
            self.assertIn("BILINGUAL_CSS_MISSING", {e.code for e in bad_report.errors})

    def test_layout_optimizer_scopes_css_rules_and_preserves_non_body_styles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            css_text = (
                "body { margin: 0; font-size: 0.8rem; }\n"
                "p, div.calibre1 { margin: 0; font-size: 0.85rem; }\n"
                "sup, .footnote { font-size: 0.75rem; margin: 0; }\n"
                "figure { margin: 0; }\n"
                "p.caption { font-size: 0.8rem; margin: 0; }\n"
            )
            src = create_sample_epub(root / "input" / "ScopedCss.epub", with_layout_issues=True)
            with zipfile.ZipFile(src, "r") as zin:
                src_files = {n: zin.read(n).decode("utf-8") for n in zin.namelist() if n != "mimetype"}
            src_files["OEBPS/Styles/main.css"] = css_text
            _write_epub(src, src_files)

            work = root / "_work" / "ScopedCss_translation_work"
            inspect_epub(src, work)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="样式作用域测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output", optimize_layout=True)
            with zipfile.ZipFile(out, "r") as zf:
                out_css = zf.read("OEBPS/Styles/main.css").decode("utf-8")
            self.assertIn("body { margin: 0; font-size: 1em; }", out_css)
            self.assertIn("p, div.calibre1 { margin: 6pt 0 0; font-size: 1em; }", out_css)
            self.assertIn("sup, .footnote { font-size: 0.75rem; margin: 0; }", out_css)
            self.assertIn("figure { margin: 0; }", out_css)
            self.assertIn("p.caption { font-size: 0.8rem; margin: 0; }", out_css)

            # Inspect must not flag layout issues when only sup/figure use small font or margin: 0.
            clean_src = create_sample_epub(root / "input" / "CleanScoped.epub", with_layout_issues=False)
            with zipfile.ZipFile(clean_src, "r") as zin:
                clean_files = {n: zin.read(n).decode("utf-8") for n in zin.namelist() if n != "mimetype"}
            clean_files["OEBPS/Styles/main.css"] = (
                "body { font-size: 1em; margin: 0; }\n"
                "sup { font-size: 0.75rem; }\n"
                "figure { margin: 0; }\n"
            )
            _write_epub(clean_src, clean_files)
            clean_info = inspect_epub(clean_src, root / "_work" / "CleanScoped")
            self.assertEqual(clean_info.layout_issues, [])


class TestReviewAndCrossFileConsistency(unittest.TestCase):
    def _write_rich_translations(
        self,
        work: Path,
        *,
        bilingual: bool = False,
        untranslated_heading: bool = False,
        mismatch_internal_toc: bool = False,
        mismatch_backmatter_heading: bool = False,
        drift_backmatter_citation: bool = False,
        inconsistent_italic: bool = False,
    ) -> None:
        t_root = work / "_translated" / "OEBPS"
        (t_root / "Text").mkdir(parents=True, exist_ok=True)

        book_myth_sources = "《人月神话》（新版）" if inconsistent_italic else "《人月神话》"
        tigers_trans = "Chasing Paper Tigers" if untranslated_heading else "追逐纸老虎"
        toc_tigers = "追猎纸老虎" if mismatch_internal_toc else tigers_trans
        back_tigers = "纸老虎追踪" if mismatch_backmatter_heading else tigers_trans
        back_citation_text = (
            "参见《虚假威胁》中的讨论" if drift_backmatter_citation else f"参见“{tigers_trans}”中的讨论"
        )

        if bilingual:
            (t_root / "Text" / "index_split_000.xhtml").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Prologue</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <p class="chapter-title">Prologue: The Quiet Failure</p>
  <p class="chapter-title translated">序言：悄然蔓延的失效</p>
  <p>As Fred Brooks argued in <em>The Mythical Man-Month</em>, essential complexity resists quick fixes.</p>
  <p class="translated">正如弗雷德·布鲁克斯在<em>《人月神话》</em>中所论证的那样，本质复杂性难以靠权宜之计化解。</p>
</body>
</html>
""",
                encoding="utf-8",
            )
            (t_root / "Text" / "ch01.xhtml").write_text(
                f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Chapter 1</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1 id="tigers">Chasing Paper Tigers</h1>
  <h1 class="translated">{tigers_trans}</h1>
  <p>Regulators spent years chasing powerless decoys while systemic risks multiplied unchecked.</p>
  <p class="translated">监管者多年来一直在追逐毫无威慑力的稻草人，系统性风险却在暗中成倍累积。</p>
  <p class="h2title">The Elephant in the Server Room</p>
  <p class="h2title translated">机房里视而不见的灰犀牛</p>
  <p>Everyone avoided mentioning the single point of failure in the core router, echoing <em>Seeing Like a State</em>.</p>
  <p class="translated">人人都避而不谈核心路由器的单点故障，这与<em>《国家的视角》</em>中的洞见如出一辙。</p>
</body>
</html>
""",
                encoding="utf-8",
            )
            (t_root / "Text" / "sources.xhtml").write_text(
                f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Sources</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1>Sources and Notes</h1>
  <h1 class="translated">资料来源与注释</h1>
  <h2>Chasing Paper Tigers</h2>
  <h2 class="translated">{back_tigers}</h2>
  <p>See the discussion in Chasing Paper Tigers and <a href="ch01.xhtml#tigers">Chasing Paper Tigers</a>.</p>
  <p class="translated">{back_citation_text}与<a href="ch01.xhtml#tigers">{back_tigers}</a>。</p>
  <p>Classic references include <em>The Mythical Man-Month</em> and <em>Seeing Like a State</em>.</p>
  <p class="translated">经典参考文献包括<em>{book_myth_sources}</em>和<em>《国家的视角》</em>。</p>
</body>
</html>
""",
                encoding="utf-8",
            )
        else:
            (t_root / "Text" / "index_split_000.xhtml").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Prologue</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <p class="chapter-title">序言：悄然蔓延的失效</p>
  <p>正如弗雷德·布鲁克斯在<em>《人月神话》</em>中所论证的那样，本质复杂性难以靠权宜之计化解。</p>
</body>
</html>
""",
                encoding="utf-8",
            )
            (t_root / "Text" / "ch01.xhtml").write_text(
                f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Chapter 1</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1 id="tigers">{tigers_trans}</h1>
  <p>监管者多年来一直在追逐毫无威慑力的稻草人，系统性风险却在暗中成倍累积。</p>
  <p class="h2title">机房里视而不见的灰犀牛</p>
  <p>人人都避而不谈核心路由器的单点故障，这与<em>《国家的视角》</em>中的洞见如出一辙。</p>
</body>
</html>
""",
                encoding="utf-8",
            )
            (t_root / "Text" / "sources.xhtml").write_text(
                f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>Sources</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1>资料来源与注释</h1>
  <h2>{back_tigers}</h2>
  <p>{back_citation_text}与<a href="ch01.xhtml#tigers">{back_tigers}</a>。</p>
  <p>经典参考文献包括<em>{book_myth_sources}</em>和<em>《国家的视角》</em>。</p>
</body>
</html>
""",
                encoding="utf-8",
            )

        # TOC files are always translation-only
        (t_root / "Text" / "contents.xhtml").write_text(
            f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><title>目录</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1>目录</h1>
  <p><a href="index_split_000.xhtml">序言：悄然蔓延的失效</a></p>
  <p><a href="ch01.xhtml">{toc_tigers}</a></p>
  <p><a href="sources.xhtml">资料来源与注释</a></p>
</body>
</html>
""",
            encoding="utf-8",
        )
        (t_root / "toc.ncx").write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="urn:uuid:rich-book-1234"/></head>
  <docTitle><text>可靠性架构</text></docTitle>
  <navMap>
    <navPoint id="np-0" playOrder="1">
      <navLabel><text>序言：悄然蔓延的失效</text></navLabel>
      <content src="Text/index_split_000.xhtml"/>
    </navPoint>
    <navPoint id="np-1" playOrder="2">
      <navLabel><text>{tigers_trans}</text></navLabel>
      <content src="Text/ch01.xhtml"/>
    </navPoint>
    <navPoint id="np-2" playOrder="3">
      <navLabel><text>资料来源与注释</text></navLabel>
      <content src="Text/sources.xhtml"/>
    </navPoint>
  </navMap>
</ncx>
""",
            encoding="utf-8",
        )
        (t_root / "toc.xhtml").write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">
<head><title>目录</title></head>
<body>
  <nav epub:type="toc">
    <h1>目录</h1>
    <ol>
      <li><a href="Text/index_split_000.xhtml">序言：悄然蔓延的失效</a></li>
      <li><a href="Text/ch01.xhtml">{tigers_trans}</a></li>
      <li><a href="Text/sources.xhtml">资料来源与注释</a></li>
    </ol>
  </nav>
</body>
</html>
""",
            encoding="utf-8",
        )

    def test_spine_role_classification_and_phased_plan_batches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "Rich.epub")
            work = root / "_work" / "Rich_translation_work"

            # Phase 1: body only (contents.xhtml and sources.xhtml deferred)
            info1 = inspect_epub(src, work)
            roles = {s.rel_path: s.role for s in info1.spine}
            self.assertEqual(roles["OEBPS/Text/contents.xhtml"], SpineRole.TOC)
            self.assertEqual(roles["OEBPS/Text/index_split_000.xhtml"], SpineRole.BODY)
            self.assertEqual(roles["OEBPS/Text/ch01.xhtml"], SpineRole.BODY)
            self.assertEqual(roles["OEBPS/Text/sources.xhtml"], SpineRole.BACKMATTER)

            plan1 = plan_batches(info1)
            self.assertEqual(plan1.phase, "body")
            assigned1 = {f for a in plan1.round_assignments for f in a.files}
            self.assertEqual(assigned1, {"OEBPS/Text/index_split_000.xhtml", "OEBPS/Text/ch01.xhtml"})
            self.assertEqual(
                plan1.phase_deferred_files,
                ["OEBPS/Text/sources.xhtml", "OEBPS/Text/contents.xhtml", "OEBPS/toc.ncx", "OEBPS/toc.xhtml"],
            )

            # Mark body translated -> Phase 2: backmatter (TOC files still deferred)
            self._write_rich_translations(work)
            (work / "_translated" / "OEBPS" / "Text" / "sources.xhtml").unlink()
            (work / "_translated" / "OEBPS" / "Text" / "contents.xhtml").unlink()
            (work / "_translated" / "OEBPS" / "toc.ncx").unlink()
            (work / "_translated" / "OEBPS" / "toc.xhtml").unlink()
            plan2 = plan_batches(inspect_epub(src, work))
            self.assertEqual(plan2.phase, "backmatter")
            self.assertEqual(plan2.mode, "direct")
            self.assertEqual(plan2.round_assignments[0].files, ["OEBPS/Text/sources.xhtml"])
            self.assertEqual(
                plan2.phase_deferred_files,
                ["OEBPS/Text/contents.xhtml", "OEBPS/toc.ncx", "OEBPS/toc.xhtml"],
            )

            # Mark backmatter translated -> Phase 3: toc (internal HTML TOC + toc.ncx + toc.xhtml)
            self._write_rich_translations(work)
            (work / "_translated" / "OEBPS" / "Text" / "contents.xhtml").unlink()
            (work / "_translated" / "OEBPS" / "toc.ncx").unlink()
            (work / "_translated" / "OEBPS" / "toc.xhtml").unlink()
            plan3 = plan_batches(inspect_epub(src, work))
            self.assertEqual(plan3.phase, "toc")
            self.assertEqual(plan3.mode, "parallel")
            toc_scheduled = {f for a in plan3.round_assignments for f in a.files}
            self.assertEqual(
                toc_scheduled,
                {"OEBPS/Text/contents.xhtml", "OEBPS/toc.ncx", "OEBPS/toc.xhtml"},
            )
            self.assertEqual(plan3.phase_deferred_files, [])

            # Mark all translated -> done
            self._write_rich_translations(work)
            plan4 = plan_batches(inspect_epub(src, work))
            self.assertEqual(plan4.phase, "done")
            self.assertEqual(plan4.mode, "none")

    def test_review_extracts_headings_context_and_italic_refs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "Rich.epub")
            work = root / "_work" / "Rich_translation_work"
            inspect_epub(src, work)
            self._write_rich_translations(work, inconsistent_italic=True)

            report = review_translations(work, files=["ch01.xhtml"])
            self.assertEqual(len(report.reviewed_files), 1)
            ch1_review = report.reviewed_files[0]
            self.assertEqual(ch1_review.file, "OEBPS/Text/ch01.xhtml")
            self.assertEqual(len(ch1_review.headings), 2)
            self.assertEqual(ch1_review.headings[0].orig, "Chasing Paper Tigers")
            self.assertEqual(ch1_review.headings[0].translated, "追逐纸老虎")
            self.assertIn("稻草人", ch1_review.headings[0].context_translated)
            self.assertEqual(ch1_review.headings[1].tag, "p")
            self.assertEqual(ch1_review.headings[1].css_class, "h2title")
            self.assertEqual(ch1_review.headings[1].translated, "机房里视而不见的灰犀牛")

            # body_title_map contains Prologue + ch01 headings
            self.assertIn("OEBPS/Text/index_split_000.xhtml", report.body_title_map)
            self.assertIn("OEBPS/Text/ch01.xhtml", report.body_title_map)

            # italic_refs flags inconsistent translation of "The Mythical Man-Month"
            myth = [r for r in report.italic_refs if r.orig == "The Mythical Man-Month"][0]
            self.assertFalse(myth.consistent)
            self.assertIn("ITALIC_TITLE_INCONSISTENT", {i.code for i in report.issues})

    def test_linter_clean_bilingual_with_internal_toc_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "Rich.epub")
            work = root / "_work" / "Rich_translation_work"
            inspect_epub(src, work)
            self._write_rich_translations(work, bilingual=True)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="可靠性架构",
                translated_description="关于软件可靠性的随笔。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.BILINGUAL, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.BILINGUAL)
            self.assertTrue(report.ok, f"Unexpected errors: {report.errors}")
            self.assertEqual(report.warnings, [])

    def test_linter_catches_untranslated_heading_and_toc_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "Rich.epub")
            work = root / "_work" / "Rich_translation_work"
            inspect_epub(src, work)
            self._write_rich_translations(
                work,
                untranslated_heading=True,
                mismatch_internal_toc=True,
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="可靠性架构",
                translated_description="关于软件可靠性的随笔。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("UNTRANSLATED_HEADING", codes)
            self.assertIn("TOC_MISMATCH_ACROSS_TOCS", codes)
            self.assertIn("TOC_HEADING_MISMATCH", codes)

    def test_linter_catches_backmatter_drift_and_italic_inconsistency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "Rich.epub")
            work = root / "_work" / "Rich_translation_work"
            inspect_epub(src, work)
            self._write_rich_translations(
                work,
                mismatch_backmatter_heading=True,
                drift_backmatter_citation=True,
                inconsistent_italic=True,
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="可靠性架构",
                translated_description="关于软件可靠性的随笔。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertFalse(report.ok)
            err_codes = {e.code for e in report.errors}
            warn_codes = {w.code for w in report.warnings}
            self.assertIn("BACKMATTER_HEADING_MISMATCH", err_codes)
            self.assertIn("BACKMATTER_CITATION_DRIFT", warn_codes)
            self.assertIn("ITALIC_TITLE_INCONSISTENT", warn_codes)

    def test_linter_warns_when_title_italic_markup_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "Rich.epub")
            work = root / "_work" / "Rich_translation_work"
            inspect_epub(src, work)
            self._write_rich_translations(work)
            ch1_path = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            ch1_path.write_text(
                ch1_path.read_text(encoding="utf-8").replace("<em>《国家的视角》</em>", "《国家的视角》"),
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="可靠性架构",
                translated_description="关于软件可靠性的随笔。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertTrue(report.ok)
            self.assertIn("ITALIC_MARKUP_DROPPED", {w.code for w in report.warnings})

    def test_review_catches_per_file_lint_errors_before_packaging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "EarlyReview.epub")
            work = root / "_work" / "EarlyReview_translation_work"
            inspect_epub(src, work)

            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)
            # ch01: code modified + duplicate id + lang mismatch + img alt concat + untranslated paragraph
            (t_root / "Text" / "ch01.xhtml").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1 id="top">第一章：可执行规则</h1>
  <p id="top">这是一个足够长的中文翻译段落，用于验证局部未译检查。</p>
  <p>This second paragraph still remains completely untranslated in English with many words here.</p>
  <pre><code>def 已改动(): pass</code></pre>
  <p><img src="../Images/fig1.png" alt="流水线图 Architecture diagram of the pipeline"/></p>
</body>
</html>
""",
                encoding="utf-8",
            )
            # ch02: truncated malformed XML; toc.ncx: malformed XML
            (t_root / "Text" / "ch02.xhtml").write_text(
                '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>半截',
                encoding="utf-8",
            )
            (t_root / "toc.ncx").write_text("<ncx><navMap>", encoding="utf-8")

            # Without target_lang/mode: catches structural/XML/ID/code/NCX errors
            report_struct = review_translations(work)
            codes_struct = {i.code for i in report_struct.issues}
            self.assertIn("CODE_BLOCK_MODIFIED", codes_struct)
            self.assertIn("DUPLICATE_HTML_ID", codes_struct)
            self.assertIn("XHTML_TRUNCATED", codes_struct)
            self.assertIn("XHTML_INVALID_XML", codes_struct)
            self.assertIn("NCX_INVALID_XML", codes_struct)

            # With target_lang + PURE mode scoped to ch01.xhtml
            report_pure = review_translations(
                work, files=["ch01.xhtml"], target_lang="zh-CN", mode=OutputMode.PURE
            )
            codes_pure = {i.code for i in report_pure.issues}
            self.assertIn("XHTML_LANG_MISMATCH", codes_pure)
            self.assertIn("IMG_ALT_BILINGUAL_CONCAT", codes_pure)
            self.assertIn("PARTIAL_UNTRANSLATED_PARAGRAPHS", codes_pure)
            self.assertNotIn("XHTML_INVALID_XML", codes_pure)

            # With target_lang + BILINGUAL mode scoped to ch01.xhtml
            report_bi = review_translations(
                work, files=["ch01.xhtml"], target_lang="zh-CN", mode=OutputMode.BILINGUAL
            )
            self.assertIn("BILINGUAL_MISSING_CLASS", {i.code for i in report_bi.issues})

    def test_cli_review_exit_codes_with_lang_and_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "CliReview.epub")
            work = root / "_work" / "CliReview_translation_work"
            inspect_epub(src, work)

            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)
            (t_root / "Text" / "ch01.xhtml").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>
<body>
  <h1 id="tigers">追逐纸老虎</h1>
  <p>监管者多年来一直在追逐毫无威慑力的稻草人。</p>
  <p class="h2title">机房里视而不见的灰犀牛</p>
  <p>人人都避而不谈核心路由器的单点故障。</p>
</body>
</html>
""",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                rc_err = cli_main(
                    [
                        "--repo-root",
                        str(root),
                        "review",
                        str(src),
                        "--files",
                        "ch01.xhtml",
                        "--lang",
                        "zh-CN",
                        "--mode",
                        "pure",
                    ]
                )
            self.assertEqual(rc_err, 2)

            ch1_path = t_root / "Text" / "ch01.xhtml"
            ch1_path.write_text(
                ch1_path.read_text(encoding="utf-8").replace(
                    'xml:lang="en" lang="en"', 'xml:lang="zh-CN" lang="zh-CN"'
                ),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                rc_ok = cli_main(
                    [
                        "--repo-root",
                        str(root),
                        "review",
                        str(src),
                        "--files",
                        "ch01.xhtml",
                        "--lang",
                        "zh-CN",
                        "--mode",
                        "pure",
                    ]
                )
            self.assertEqual(rc_ok, 0)

    def test_linter_and_review_validate_toc_xhtml_lang_and_landmarks_concat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "TocLang.epub")
            work = root / "_work" / "TocLang_translation_work"
            inspect_epub(src, work)

            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)
            (t_root / "Text" / "ch01.xhtml").write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                '<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>'
                '<body><h1 id="top">第一章：可执行规则</h1>'
                '<p>这是现代工程师在<strong>Python</strong>编程中一个<em>非常重要</em>的概念。</p>'
                '<p>优秀的系统会将脆弱的文档转化为<em>经过验证的代码</em>和自动化检查。</p>'
                '<pre><code>def verify_epub(path: str) -> bool:\n    return path.endswith(".epub")</code></pre>'
                '<p><img src="../Images/fig1.png" alt="流水线架构图"/></p></body></html>',
                encoding="utf-8",
            )
            (t_root / "Text" / "ch02.xhtml").write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                '<head><title>Ch2</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>'
                '<body><h1>第二章：实证消融</h1>'
                '<p>在第二章中，我们将衡量额外指令是否真正改善结果。</p>'
                '<p>当一条规则可以由编译器或检查器验证时，纯文本只会浪费上下文。</p>'
                '<p><a href="ch01.xhtml#top">返回第一章</a></p></body></html>',
                encoding="utf-8",
            )
            (t_root / "toc.ncx").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                '<head><meta name="dtb:uid" content="urn:uuid:12345678-1234-1234-1234-123456789abc"/></head>'
                '<docTitle><text>验证系统</text></docTitle><navMap>'
                '<navPoint id="np-1" playOrder="1"><navLabel><text>第一章：可执行规则</text></navLabel><content src="Text/ch01.xhtml"/></navPoint>'
                '<navPoint id="np-2" playOrder="2"><navLabel><text>第二章：实证消融</text></navLabel><content src="Text/ch02.xhtml"/></navPoint>'
                '</navMap></ncx>',
                encoding="utf-8",
            )
            # toc.xhtml keeps xml:lang="en" lang="en" and concatenates landmarks text
            (t_root / "toc.xhtml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">'
                '<head><title>目录</title></head><body>'
                '<nav epub:type="toc"><h1>目录</h1><ol>'
                '<li><a href="Text/ch01.xhtml">第一章：可执行规则</a></li>'
                '<li><a href="Text/ch02.xhtml">第二章：实证消融</a></li>'
                '</ol></nav>'
                '<nav epub:type="landmarks"><ol>'
                '<li><a epub:type="bodymatter" href="Text/ch01.xhtml">Start Reading 开始阅读</a></li>'
                '</ol></nav>'
                '<nav epub:type="page-list"><ol>'
                '<li><a href="Text/ch01.xhtml#p1">1</a></li>'
                '<li><a href="Text/ch02.xhtml#p2">2</a></li>'
                '</ol></nav></body></html>',
                encoding="utf-8",
            )

            rev = review_translations(work, target_lang="zh-CN", mode=OutputMode.PURE)
            rev_codes = {i.code for i in rev.issues}
            self.assertIn("XHTML_LANG_MISMATCH", rev_codes)
            self.assertIn("XHTML_XMLLANG_MISMATCH", rev_codes)
            self.assertIn("TOC_BILINGUAL_CONCAT", rev_codes)

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=t_root / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="验证系统",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            lint = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertFalse(lint.ok)
            lint_codes = {e.code for e in lint.errors}
            self.assertIn("XHTML_LANG_MISMATCH", lint_codes)
            self.assertIn("XHTML_XMLLANG_MISMATCH", lint_codes)
            self.assertIn("TOC_BILINGUAL_CONCAT", lint_codes)

    def test_linter_non_cjk_completeness_and_bilingual_concat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Case A: EN -> FR pure mode
            src = create_sample_epub(root / "input" / "EnToFr.epub")
            work = root / "_work" / "EnToFr_translation_work"
            inspect_epub(src, work)
            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)

            # ch01 completely untranslated + bilingual-concat img alt
            (t_root / "Text" / "ch01.xhtml").write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="fr" lang="fr">'
                '<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>'
                '<body><h1 id="top">Chapter 1: Executable Rules</h1>'
                '<p>This is a <em>very important</em> concept in <strong>Python</strong> programming for modern engineers.</p>'
                '<p>Good systems turn fragile prose into <em>verified code</em> and automated checks.</p>'
                '<pre><code>def verify_epub(path: str) -> bool:\n    return path.endswith(".epub")</code></pre>'
                '<p><img src="../Images/fig1.png" alt="Architecture diagram of the pipeline (Schéma d\'architecture du pipeline)"/></p>'
                '</body></html>',
                encoding="utf-8",
            )
            # ch02 partially translated (second paragraph left in English)
            (t_root / "Text" / "ch02.xhtml").write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="fr" lang="fr">'
                '<head><title>Ch2</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>'
                '<body><h1>Chapitre 2 : Ablation empirique</h1>'
                '<p>Dans le deuxième chapitre, nous mesurons si des instructions supplémentaires améliorent réellement les résultats.</p>'
                '<p>When a rule can be checked by a compiler or linter, prose only wastes context tokens.</p>'
                '<p><a href="ch01.xhtml#top">Retour au chapitre 1</a></p></body></html>',
                encoding="utf-8",
            )
            (t_root / "toc.ncx").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                '<head><meta name="dtb:uid" content="urn:uuid:12345678-1234-1234-1234-123456789abc"/></head>'
                '<docTitle><text>Systèmes de vérification</text></docTitle><navMap>'
                '<navPoint id="np-1" playOrder="1"><navLabel><text>Chapter 1: Executable Rules / Chapitre 1 : Règles exécutables</text></navLabel><content src="Text/ch01.xhtml"/></navPoint>'
                '<navPoint id="np-2" playOrder="2"><navLabel><text>Chapitre 2 : Ablation empirique</text></navLabel><content src="Text/ch02.xhtml"/></navPoint>'
                '</navMap></ncx>',
                encoding="utf-8",
            )
            (t_root / "toc.xhtml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="fr" lang="fr">'
                '<head><title>Table des matières</title></head><body>'
                '<nav epub:type="toc"><h1>Table des matières</h1><ol>'
                '<li><a href="Text/ch01.xhtml">Chapitre 1 : Règles exécutables</a></li>'
                '<li><a href="Text/ch02.xhtml">Chapitre 2 : Ablation empirique</a></li>'
                '</ol></nav>'
                '<nav epub:type="landmarks"><ol>'
                '<li><a epub:type="bodymatter" href="Text/ch01.xhtml">Start Reading / Commencer la lecture</a></li>'
                '</ol></nav>'
                '<nav epub:type="page-list"><ol>'
                '<li><a href="Text/ch01.xhtml#p1">1</a></li>'
                '<li><a href="Text/ch02.xhtml#p2">2</a></li>'
                '</ol></nav></body></html>',
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=t_root / "content.opf",
                target_lang="fr",
                mode=OutputMode.PURE,
                translated_title="Systèmes de vérification",
                translated_description="Un guide concis.",
            )
            out = package_epub(work, src, "fr", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "fr", OutputMode.PURE)
            self.assertFalse(report.ok)
            codes = {e.code for e in report.errors}
            self.assertIn("UNTRANSLATED_CHAPTER", codes)
            self.assertIn("PARTIAL_UNTRANSLATED_PARAGRAPHS", codes)
            self.assertIn("UNTRANSLATED_HEADING", codes)
            self.assertIn("IMG_ALT_BILINGUAL_CONCAT", codes)
            self.assertIn("TOC_BILINGUAL_CONCAT", codes)

            # Case B: ZH -> EN pure mode catches leftover Chinese paragraph and untranslated heading
            zh_files = {
                "META-INF/container.xml": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
                ),
                "OEBPS/content.opf": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    '<dc:identifier id="id">urn:uuid:zh-src</dc:identifier>'
                    '<dc:title>中文原书</dc:title><dc:creator>作者</dc:creator>'
                    '<dc:language>zh-CN</dc:language><dc:description>原书简介。</dc:description></metadata>'
                    '<manifest><item id="c1" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/></manifest>'
                    '<spine><itemref idref="c1"/></spine></package>'
                ),
                "OEBPS/Text/ch01.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                    '<head><title>第一章</title></head><body>'
                    '<h1>第一章：系统设计</h1>'
                    '<p>这是一个关于分布式系统可靠性的完整中文段落，用于验证中译英检查。</p>'
                    '<p>第二个段落同样包含足够多的中文内容以便触发漏译检测。</p>'
                    '</body></html>'
                ),
            }
            zh_src = _write_epub(root / "input" / "ZhToEn.epub", zh_files)
            zh_work = root / "_work" / "ZhToEn_work"
            inspect_epub(zh_src, zh_work)
            zh_ch1 = zh_work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            zh_ch1.parent.mkdir(parents=True, exist_ok=True)
            zh_ch1.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
                '<head><title>Ch1</title></head><body>'
                '<h1>第一章：系统设计</h1>'
                '<p>This is a translated English paragraph about distributed systems reliability.</p>'
                '<p>第二个段落同样包含足够多的中文内容以便触发漏译检测。</p>'
                '</body></html>',
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=zh_work / "OEBPS" / "content.opf",
                opf_dst=zh_work / "_translated" / "OEBPS" / "content.opf",
                target_lang="en",
                mode=OutputMode.PURE,
                translated_title="Original Book",
                translated_description="Book description.",
            )
            zh_out = package_epub(zh_work, zh_src, "en", OutputMode.PURE, root / "output")
            zh_report = lint_epub(zh_src, zh_out, "en", OutputMode.PURE)
            self.assertFalse(zh_report.ok)
            zh_codes = {e.code for e in zh_report.errors}
            self.assertIn("PARTIAL_UNTRANSLATED_PARAGRAPHS", zh_codes)
            self.assertIn("UNTRANSLATED_HEADING", zh_codes)

    def test_url_encoded_href_paths_work_across_inspect_review_package_and_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "META-INF/container.xml": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
                ),
                "OEBPS/content.opf": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    '<dc:identifier id="id">urn:uuid:url-enc</dc:identifier>'
                    '<dc:title>Encoded Paths</dc:title><dc:creator>Author</dc:creator>'
                    '<dc:language>en</dc:language><dc:description>Desc.</dc:description></metadata>'
                    '<manifest>'
                    '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
                    '<item id="css" href="Styles/my%20style.css" media-type="text/css"/>'
                    '<item id="c1" href="Text/Chapter%201.xhtml" media-type="application/xhtml+xml"/>'
                    '</manifest><spine toc="ncx"><itemref idref="c1"/></spine></package>'
                ),
                "OEBPS/Styles/my style.css": "body { font-family: serif; }\n",
                "OEBPS/toc.ncx": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                    '<head><meta name="dtb:uid" content="urn:uuid:url-enc"/></head>'
                    '<docTitle><text>Encoded Paths</text></docTitle><navMap>'
                    '<navPoint id="np-1" playOrder="1"><navLabel><text>Chapter One: Spaces</text></navLabel>'
                    '<content src="Text/Chapter%201.xhtml"/></navPoint></navMap></ncx>'
                ),
                "OEBPS/Text/Chapter 1.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
                    '<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/my%20style.css"/></head>'
                    '<body><h1>Chapter One: Spaces</h1>'
                    '<p>This chapter lives at a filename containing spaces encoded in OPF and TOC hrefs.</p>'
                    '</body></html>'
                ),
            }
            src = _write_epub(root / "input" / "Encoded.epub", files)
            work = root / "_work" / "Encoded_work"
            info = inspect_epub(src, work)
            self.assertEqual(info.spine[0].rel_path, "OEBPS/Text/Chapter 1.xhtml")
            self.assertGreater(info.spine[0].size_bytes, 0)
            self.assertEqual(info.css_files, ["OEBPS/Styles/my style.css"])

            t_root = work / "_translated" / "OEBPS"
            (t_root / "Text").mkdir(parents=True, exist_ok=True)
            (t_root / "Text" / "Chapter 1.xhtml").write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                '<head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/my%20style.css"/></head>'
                '<body><h1>Chapter One: Spaces</h1><h1 class="translated">第一章：空格路径</h1>'
                '<p>This chapter lives at a filename containing spaces encoded in OPF and TOC hrefs.</p>'
                '<p class="translated">这一章位于一个文件名含空格且在目录中被百分号编码的路径下。</p>'
                '</body></html>',
                encoding="utf-8",
            )
            (t_root / "toc.ncx").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                '<head><meta name="dtb:uid" content="urn:uuid:url-enc"/></head>'
                '<docTitle><text>编码路径</text></docTitle><navMap>'
                '<navPoint id="np-1" playOrder="1"><navLabel><text>第一章：空格路径</text></navLabel>'
                '<content src="Text/Chapter%201.xhtml"/></navPoint></navMap></ncx>',
                encoding="utf-8",
            )

            rev = review_translations(work, target_lang="zh-CN", mode=OutputMode.BILINGUAL)
            self.assertEqual([f.file for f in rev.reviewed_files], ["OEBPS/Text/Chapter 1.xhtml"])
            self.assertEqual([i for i in rev.issues if i.severity == "error"], [])

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=t_root / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="编码路径",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.BILINGUAL, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                self.assertIn(".translated", zf.read("OEBPS/Styles/my style.css").decode("utf-8"))
            report = lint_epub(src, out, "zh-CN", OutputMode.BILINGUAL)
            self.assertTrue(report.ok, f"Unexpected errors: {report.errors}")

    def test_epub2_named_html_entities_parsed_by_inspect_review_and_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "META-INF/container.xml": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
                ),
                "OEBPS/content.opf": (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    '<dc:identifier id="id">urn:uuid:entities</dc:identifier>'
                    '<dc:title>Entity Book</dc:title><dc:creator>Author</dc:creator>'
                    '<dc:language>en</dc:language><dc:description>Desc.</dc:description></metadata>'
                    '<manifest><item id="c1" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/></manifest>'
                    '<spine><itemref idref="c1"/></spine></package>'
                ),
                "OEBPS/Text/ch01.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
                    '<head><title>Ch1</title></head><body>'
                    '<h1>Chapter&nbsp;1&mdash;Author&rsquo;s Note</h1>'
                    '<p>Copyright&nbsp;&copy;&nbsp;2024&mdash;all rights reserved for modern systems.</p>'
                    '</body></html>'
                ),
            }
            src = _write_epub(root / "input" / "Entities.epub", files)
            work = root / "_work" / "Entities_work"
            inspect_epub(src, work)

            t_ch1 = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            t_ch1.parent.mkdir(parents=True, exist_ok=True)
            t_ch1.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                '<head><title>Ch1</title></head><body>'
                '<h1>第一章&mdash;作者说明</h1>'
                '<p>版权所有&nbsp;&copy;&nbsp;2024&mdash;面向现代系统的全部权利保留。</p>'
                '</body></html>',
                encoding="utf-8",
            )
            info = inspect_epub(src, work)
            self.assertTrue(info.spine[0].translated)
            self.assertEqual(info.invalid_translated_files, [])

            rev = review_translations(work, target_lang="zh-CN", mode=OutputMode.PURE)
            self.assertEqual([i for i in rev.issues if i.severity == "error"], [])
            self.assertEqual(rev.reviewed_files[0].headings[0].orig, "Chapter 1—Author’s Note")
            self.assertEqual(rev.reviewed_files[0].headings[0].translated, "第一章—作者说明")

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="实体测试",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "zh-CN", OutputMode.PURE)
            self.assertTrue(report.ok, f"Unexpected errors: {report.errors}")

    def test_non_utf8_source_encoding_decoded_for_review_and_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "input" / "GbkBook.epub"
            src.parent.mkdir(parents=True, exist_ok=True)
            gbk_xhtml = (
                '<?xml version="1.0" encoding="gbk"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">'
                '<head><title>第一章</title></head><body>'
                '<h1>第一章：系统架构</h1>'
                '<p>这是一个使用 GBK 编码保存的中文原书段落，用于测试非 UTF-8 源文件解码。</p>'
                '</body></html>'
            ).encode("gbk")
            with zipfile.ZipFile(src, "w") as zf:
                zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
                zf.writestr(
                    "META-INF/container.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
                    compress_type=zipfile.ZIP_DEFLATED,
                )
                zf.writestr(
                    "OEBPS/content.opf",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    '<dc:identifier id="id">urn:uuid:gbk-src</dc:identifier>'
                    '<dc:title>GBK 原书</dc:title><dc:creator>作者</dc:creator>'
                    '<dc:language>zh-CN</dc:language><dc:description>原书简介。</dc:description></metadata>'
                    '<manifest><item id="c1" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/></manifest>'
                    '<spine><itemref idref="c1"/></spine></package>',
                    compress_type=zipfile.ZIP_DEFLATED,
                )
                zf.writestr("OEBPS/Text/ch01.xhtml", gbk_xhtml, compress_type=zipfile.ZIP_DEFLATED)

            work = root / "_work" / "GbkBook_work"
            info = inspect_epub(src, work)
            self.assertEqual(info.non_utf8_files, ["OEBPS/Text/ch01.xhtml"])

            t_ch1 = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            t_ch1.parent.mkdir(parents=True, exist_ok=True)
            t_ch1.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
                '<head><title>Chapter 1</title></head><body>'
                '<h1>Chapter 1: System Architecture</h1>'
                '<p>This is a translated English paragraph from a GBK-encoded Chinese source ePub.</p>'
                '</body></html>',
                encoding="utf-8",
            )
            rev = review_translations(work, target_lang="en", mode=OutputMode.PURE)
            self.assertEqual(rev.reviewed_files[0].headings[0].orig, "第一章：系统架构")
            self.assertEqual([i for i in rev.issues if i.severity == "error"], [])

            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="en",
                mode=OutputMode.PURE,
                translated_title="GBK Source Book",
                translated_description="Source description.",
            )
            out = package_epub(work, src, "en", OutputMode.PURE, root / "output")
            report = lint_epub(src, out, "en", OutputMode.PURE)
            self.assertTrue(report.ok, f"Unexpected errors: {report.errors}")


class TestCjkTypography(unittest.TestCase):
    PUBLISHER_CSS = (
        "/* Publisher base stylesheet */\n"
        "@page { margin: 1em; }\n"
        "@media amzn-kf8 { p.TX { line-height: 1.1; } }\n"
        "body { font-family: serif; line-height: 1.25; }\n"
        "p.TX { font-size: 1em; text-align: justify; text-indent: 1.2em; margin-top: 0em; margin-bottom: 0em; }\n"
        "p.tni1 { font-size: 1em; text-align: justify; text-indent: 0em; margin-top: 0em; margin-bottom: 0em; }\n"
        "p.CAP { font-size: 0.85em; text-align: center; margin-bottom: 0em; }\n"
        "p.TPAU { font-size: 1.2em; text-align: center; margin-bottom: 0em; }\n"
        "p.DED { font-size: 1em; text-align: center; font-style: italic; margin-bottom: 0em; }\n"
        "p.FN { font-size: 0.78em; margin-bottom: 0.2em; }\n"
        "li.BIB { font-size: 0.8rem; text-indent: -1.5em; margin-left: 1.5em; }\n"
        "sup { font-size: 0.7em; }\n"
        "h2.BMH1 { font-size: 1.2em; font-style: italic; }\n"
        ".noindent { text-indent: 0em; }\n"
        ".bl-list { text-indent: 0em; line-height: 1.3em; }\n"
    )

    def _make_publisher_epub(self, path: Path, css_text: str) -> Path:
        src = create_sample_epub(path, with_layout_issues=False)
        with zipfile.ZipFile(src, "r") as zin:
            files = {n: zin.read(n).decode("utf-8") for n in zin.namelist() if n != "mimetype"}
        files["OEBPS/Styles/main.css"] = css_text
        return _write_epub(path, files)

    def test_inspect_detects_publisher_semantic_css_issues_and_ignores_non_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._make_publisher_epub(root / "input" / "Publisher.epub", self.PUBLISHER_CSS)
            info = inspect_epub(src, root / "_work" / "Publisher")
            by_code = {issue.code: issue.detail for issue in info.layout_issues}
            self.assertIn("CSS_TIGHT_LINE_HEIGHT", by_code)
            self.assertIn("CSS_MARGIN_ZERO", by_code)
            self.assertIn("CSS_SHORT_CJK_INDENT", by_code)
            self.assertIn("p.TX", by_code["CSS_SHORT_CJK_INDENT"])
            self.assertNotIn("p.CAP", by_code["CSS_SHORT_CJK_INDENT"])
            self.assertNotIn("p.TPAU", by_code["CSS_SHORT_CJK_INDENT"])
            self.assertNotIn("p.DED", by_code["CSS_SHORT_CJK_INDENT"])

            non_body_only = (
                "p.CAP { font-size: 0.85em; text-align: center; margin-bottom: 0em; line-height: 1.1; }\n"
                "p.TPAU { font-size: 1.2em; text-align: center; margin-bottom: 0em; }\n"
                "p.DED { font-size: 1em; text-align: center; text-indent: 1em; margin-bottom: 0em; }\n"
                "p.centered-note { text-align: center; margin-bottom: 0em; text-indent: 1em; }\n"
            )
            clean_src = self._make_publisher_epub(root / "input" / "NonBodyOnly.epub", non_body_only)
            clean_info = inspect_epub(clean_src, root / "_work" / "NonBodyOnly")
            self.assertEqual(clean_info.layout_issues, [])

    def test_package_pure_zh_injects_cjk_typography_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._make_publisher_epub(root / "input" / "PubBook.epub", self.PUBLISHER_CSS)
            work = root / "_work" / "PubBook_work"
            inspect_epub(src, work)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="排版规范",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                out_css = zf.read("OEBPS/Styles/main.css").decode("utf-8")

            self.assertIn(CJK_TYPOGRAPHY_MARKER, out_css)
            self.assertIn("body { line-height: 1.6; -webkit-hyphens: none; hyphens: none; }", out_css)
            self.assertIn("p.TX { text-indent: 2em; }", out_css)
            self.assertIn("p.TX, p.tni1 { margin-bottom: 0.6em; }", out_css)
            self.assertIn(
                "p.TX > small:first-child, p.tni1 > small:first-child, .noindent > small:first-child { font-size: 1em; font-variant: normal; text-transform: none; }",
                out_css,
            )
            self.assertIn("p.FN, li.BIB { font-size: 0.88em; line-height: 1.55; }", out_css)
            self.assertIn("h2.BMH1 { font-style: normal; }", out_css)
            self.assertIn(".bl-list { line-height: 1.6; margin-bottom: 0.35em; }", out_css)
            self.assertIn('em, i { font-style: normal; font-family: "Kaiti SC", "STKaiti", "KaiTi", "FangSong", serif; }', out_css)
            injected_block = out_css.split(CJK_TYPOGRAPHY_MARKER, 1)[1]
            self.assertNotIn("text-align: justify", injected_block)
            for excluded in ("p.CAP", "p.TPAU", "p.DED", "sup"):
                self.assertNotIn(excluded, injected_block)

            css_trans = work / "_translated" / "OEBPS" / "Styles" / "main.css"
            css_trans.parent.mkdir(parents=True, exist_ok=True)
            css_trans.write_bytes(out_css.encode("utf-8"))
            out2 = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out2, "r") as zf:
                out_css2 = zf.read("OEBPS/Styles/main.css").decode("utf-8")
            self.assertEqual(out_css2.count(CJK_TYPOGRAPHY_MARKER), 1)
            self.assertEqual(out_css2, out_css)

    def test_package_pure_zh_creates_stylesheet_when_source_has_no_css(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "NoCssZh.epub", include_css=False)
            work = root / "_work" / "NoCssZh_work"
            inspect_epub(src, work)
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.PURE,
                translated_title="无样式表中文书",
                translated_description="测试描述。",
            )
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                self.assertIn("OEBPS/Styles/cjk_typography.css", zf.namelist())
                css_text = zf.read("OEBPS/Styles/cjk_typography.css").decode("utf-8")
                self.assertIn(CJK_TYPOGRAPHY_MARKER, css_text)
                self.assertIn("body { line-height: 1.6; -webkit-hyphens: none; hyphens: none; }", css_text)
                self.assertNotIn("p { ", css_text)
                self.assertNotIn("text-indent: 2em", css_text)
                opf_text = zf.read("OEBPS/content.opf").decode("utf-8")
                self.assertIn('id="cjk-typography-css"', opf_text)
                self.assertIn('href="Styles/cjk_typography.css"', opf_text)
                ch1_text = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
                self.assertIn("../Styles/cjk_typography.css", ch1_text)
                nav_text = zf.read("OEBPS/toc.xhtml").decode("utf-8")
                self.assertNotIn("cjk_typography.css", nav_text)

    def test_package_skips_cjk_typography_when_disabled_or_non_zh_or_bilingual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._make_publisher_epub(root / "input" / "OptOut.epub", self.PUBLISHER_CSS)
            work = root / "_work" / "OptOut_work"
            inspect_epub(src, work)

            out_disabled = package_epub(
                work, src, "zh-CN", OutputMode.PURE, root / "output", cjk_typography=False
            )
            with zipfile.ZipFile(out_disabled, "r") as zf:
                self.assertNotIn(CJK_TYPOGRAPHY_MARKER, zf.read("OEBPS/Styles/main.css").decode("utf-8"))

            out_en = package_epub(work, src, "en", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out_en, "r") as zf:
                self.assertNotIn(CJK_TYPOGRAPHY_MARKER, zf.read("OEBPS/Styles/main.css").decode("utf-8"))

            out_bi = package_epub(work, src, "zh-CN", OutputMode.BILINGUAL, root / "output")
            with zipfile.ZipFile(out_bi, "r") as zf:
                bi_css = zf.read("OEBPS/Styles/main.css").decode("utf-8")
                self.assertIn(".translated", bi_css)
                self.assertNotIn(CJK_TYPOGRAPHY_MARKER, bi_css)

    def test_cli_package_no_cjk_typography_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._make_publisher_epub(root / "input" / "CliFlag.epub", self.PUBLISHER_CSS)
            work = root / "_work" / "CliFlag_work"
            inspect_epub(src, work)
            out_file = root / "output" / "cli_out.epub"
            with contextlib.redirect_stdout(io.StringIO()):
                cli_main(
                    [
                        "--repo-root",
                        str(root),
                        "package",
                        str(src),
                        "--work-dir",
                        str(work),
                        "--lang",
                        "zh-CN",
                        "--mode",
                        "pure",
                        "--output",
                        str(out_file),
                        "--no-cjk-typography",
                    ]
                )
            self.assertTrue(out_file.is_file())
            with zipfile.ZipFile(out_file, "r") as zf:
                self.assertNotIn(CJK_TYPOGRAPHY_MARKER, zf.read("OEBPS/Styles/main.css").decode("utf-8"))

    def test_package_pure_zh_does_not_clobber_centered_bare_p_stylesheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cover_css = "p { text-align: center; text-indent: 0; }\n"
            src = self._make_publisher_epub(root / "input" / "CoverCss.epub", cover_css)
            work = root / "_work" / "CoverCss_work"
            inspect_epub(src, work)
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                out_css = zf.read("OEBPS/Styles/main.css").decode("utf-8")
            injected = out_css.split(CJK_TYPOGRAPHY_MARKER, 1)[1]
            self.assertNotIn("text-indent: 2em", injected)
            self.assertNotIn("text-align: justify", injected)

    def test_package_pure_zh_prh_dual_css_bare_classes_and_footnote_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prh_base_css = (
                "body { font-family: serif; line-height: 1.25; }\n"
                "p { margin: 0; text-indent: 1em; }\n"
            )
            book_style_css = (
                ".para-p { font-size: 1em; text-align: justify; text-indent: 5.9%; margin-bottom: 0; }\n"
                ".para-pf { font-size: 1em; text-align: justify; text-indent: 0; margin-bottom: 0; }\n"
                ".para-sp { font-size: 1em; text-align: justify; margin-top: 1em; margin-bottom: 0; }\n"
                ".footnote_ref { font-size: 0.75em; line-height: 0; vertical-align: super; }\n"
                ".fn-marker { font-size: 0.75em; }\n"
                ".footnote-body { font-size: 0.78em; margin-bottom: 0.2em; }\n"
                ".dropcaps2line::first-letter { float: left; font-size: 3em; line-height: 0.85; margin-right: 0.1em; }\n"
                ".caption-text { font-size: 0.85em; text-align: center; margin-bottom: 0; }\n"
            )
            src = create_sample_epub(root / "input" / "PrhBook.epub", with_layout_issues=False)
            with zipfile.ZipFile(src, "r") as zin:
                files = {n: zin.read(n).decode("utf-8") for n in zin.namelist() if n != "mimetype"}
            files["OEBPS/Styles/main.css"] = prh_base_css
            files["OEBPS/Styles/book_style.css"] = book_style_css
            files["OEBPS/content.opf"] = files["OEBPS/content.opf"].replace(
                '<item id="css" href="Styles/main.css" media-type="text/css"/>',
                '<item id="css" href="Styles/main.css" media-type="text/css"/>\n'
                '    <item id="book-css" href="Styles/book_style.css" media-type="text/css"/>',
            )
            src = _write_epub(root / "input" / "PrhBook.epub", files)

            work = root / "_work" / "PrhBook_work"
            info = inspect_epub(src, work)
            book_issues = {i.code: i.detail for i in info.layout_issues if i.file == "OEBPS/Styles/book_style.css"}
            self.assertIn("CSS_MARGIN_ZERO", book_issues)
            self.assertIn("CSS_SHORT_CJK_INDENT", book_issues)
            self.assertIn(".para-p", book_issues["CSS_SHORT_CJK_INDENT"])

            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                out_book_css = zf.read("OEBPS/Styles/book_style.css").decode("utf-8")

            self.assertIn(CJK_TYPOGRAPHY_MARKER, out_book_css)
            injected = out_book_css.split(CJK_TYPOGRAPHY_MARKER, 1)[1]
            self.assertIn(".para-p { text-indent: 2em; }", injected)
            self.assertIn(".para-p, .para-pf, .para-sp { margin-bottom: 0.6em; }", injected)
            self.assertNotIn(".para-pf { text-indent: 2em; }", injected)
            self.assertIn(".footnote-body { font-size: 0.88em; line-height: 1.55; }", injected)
            self.assertNotIn(".footnote_ref", injected)
            self.assertNotIn(".fn-marker", injected)
            self.assertNotIn(".caption-text", injected)
            self.assertNotIn("dropcaps2line", injected)

    def test_package_pure_zh_does_not_inject_bare_p_indent_breaking_centered_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            css = (
                "body { font-family: serif; }\n"
                "p { margin: 0; }\n"
                ".para-ct { text-align: center; font-size: 1.5em; }\n"
                ".para-pt { text-align: center; font-size: 1.8em; }\n"
                ".para-illcap { text-align: center; font-size: 0.85em; }\n"
                ".para-p { font-size: 1em; text-align: justify; text-indent: 5.9%; margin-bottom: 0; }\n"
            )
            src = self._make_publisher_epub(root / "input" / "CenteredTitles.epub", css)
            work = root / "_work" / "CenteredTitles_work"
            inspect_epub(src, work)
            out = package_epub(work, src, "zh-CN", OutputMode.PURE, root / "output")
            with zipfile.ZipFile(out, "r") as zf:
                out_css = zf.read("OEBPS/Styles/main.css").decode("utf-8")
            injected = out_css.split(CJK_TYPOGRAPHY_MARKER, 1)[1]
            self.assertIn(".para-p { text-indent: 2em; }", injected)
            self.assertNotIn("\np { ", injected)
            self.assertNotIn("text-align: justify", injected)
            self.assertNotIn(".para-ct", injected)
            self.assertNotIn(".para-pt", injected)
            self.assertNotIn(".para-illcap", injected)

    def test_inspect_extracts_opening_sample_from_first_body_chapter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_rich_epub(root / "input" / "SampleBook.epub")
            work = root / "_work" / "SampleBook_work"
            inspection = inspect_epub(src, work)
            self.assertGreaterEqual(len(inspection.opening_sample), 1)
            self.assertLessEqual(len(inspection.opening_sample), 3)
            self.assertTrue(all(len(p) >= 40 for p in inspection.opening_sample))

    def test_cli_package_mode_both_produces_clean_bilingual_and_pure_epubs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "DualBook.epub", include_css=True)
            work = root / "_work" / "DualBook_work"
            inspect_epub(src, work)

            ch1 = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            ch1.parent.mkdir(parents=True, exist_ok=True)
            ch1.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">\n'
                '<head><title>第一章：可执行规则</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>\n'
                '<body>\n'
                '  <h1 id="top">Chapter 1: Executable Rules</h1>\n'
                '  <h1 class="translated">第一章：可执行规则</h1>\n'
                '  <p id="p1" class="noindent"><a id="page1"/>This is a <em>very important</em> concept in <strong>Python</strong> programming for modern engineers.</p>\n'
                '  <p class="translated">这是现代工程师在 <strong>Python</strong> 编程中一个<em>非常重要</em>的核心概念。</p>\n'
                '  <p>Good systems turn fragile prose into <em>verified code</em> and automated checks.</p>\n'
                '  <p class="translated">优秀的系统会把脆弱的散文规则变成<em>经过验证的代码</em>和自动化检查。</p>\n'
                '  <pre><code>def verify_epub(path: str) -> bool:\n    return path.endswith(".epub")</code></pre>\n'
                '  <p><img src="../Images/fig1.png" alt="流水线架构示意图"/></p>\n'
                '</body></html>\n',
                encoding="utf-8",
            )
            ch2 = work / "_translated" / "OEBPS" / "Text" / "ch02.xhtml"
            ch2.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">\n'
                '<head><title>第二章：实证消融</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>\n'
                '<body>\n'
                '  <h1>Chapter 2: Empirical Ablation</h1>\n'
                '  <h1 class="translated">第二章：实证消融</h1>\n'
                '  <p>In the second chapter, we measure whether extra instructions actually improve outcomes.</p>\n'
                '  <p class="translated">在第二章中，我们实际测量额外的指令是否真的能提升最终输出效果。</p>\n'
                '  <p>When a rule can be checked by a compiler or linter, prose only wastes context tokens.</p>\n'
                '  <p class="translated">当一条规则能用编译器或校验器检查时，纯文字说明只会白白浪费上下文。</p>\n'
                '  <p><a href="ch01.xhtml#top">Return to Chapter 1</a></p>\n'
                '  <p class="translated"><a href="ch01.xhtml#top">返回第一章</a></p>\n'
                '</body></html>\n',
                encoding="utf-8",
            )
            ncx = work / "_translated" / "OEBPS" / "toc.ncx"
            ncx.write_text(
                (work / "OEBPS" / "toc.ncx")
                .read_text(encoding="utf-8")
                .replace("Chapter 1: Executable Rules", "第一章：可执行规则")
                .replace("Chapter 2: Empirical Ablation", "第二章：实证消融")
                .replace("Sample Book", "测试书名"),
                encoding="utf-8",
            )
            nav = work / "_translated" / "OEBPS" / "toc.xhtml"
            nav.write_text(
                (work / "OEBPS" / "toc.xhtml")
                .read_text(encoding="utf-8")
                .replace('lang="en"', 'lang="zh-CN"')
                .replace('xml:lang="en"', 'xml:lang="zh-CN"')
                .replace("Table of Contents", "目录")
                .replace("Chapter 1: Executable Rules", "第一章：可执行规则")
                .replace("Chapter 2: Empirical Ablation", "第二章：实证消融"),
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="测试书名",
                translated_description="中文简介。",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--repo-root",
                        str(root),
                        "package",
                        str(src),
                        "--work-dir",
                        str(work),
                        "--lang",
                        "zh-CN",
                        "--mode",
                        "both",
                    ]
                )

            payload = json.loads(buf.getvalue())
            self.assertEqual(rc, 0, payload)
            self.assertTrue(payload["ok"], payload)
            self.assertEqual([o["mode"] for o in payload["outputs"]], ["bilingual", "pure"])

            bi_path = Path(payload["outputs"][0]["output_path"])
            pure_path = Path(payload["outputs"][1]["output_path"])
            self.assertTrue(bi_path.is_file())
            self.assertTrue(pure_path.is_file())

            with zipfile.ZipFile(pure_path, "r") as zf:
                pure_ch1 = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
                pure_opf = zf.read("OEBPS/content.opf").decode("utf-8")
                pure_css = zf.read("OEBPS/Styles/main.css").decode("utf-8")

            self.assertNotIn("modern engineers", pure_ch1)
            self.assertIn("这是现代工程师在", pure_ch1)
            self.assertNotIn('class="translated"', pure_ch1)
            self.assertIn('id="top"', pure_ch1)
            self.assertIn('id="p1"', pure_ch1)
            self.assertIn('class="noindent"', pure_ch1)
            self.assertIn('id="page1"', pure_ch1)
            self.assertIn("测试书名（中译版）", pure_opf)
            self.assertNotIn("-zh-bilingual", pure_opf)
            self.assertIn("body { line-height: 1.6;", pure_css)
            self.assertIn(CJK_TYPOGRAPHY_MARKER, pure_css)

    def test_optimize_layout_preserves_block_wrapper_divs_and_skips_bare_p_indent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "WrapperDiv.epub", with_layout_issues=False)
            with zipfile.ZipFile(src, "r") as zin:
                files = {n: zin.read(n).decode("utf-8") for n in zin.namelist() if n != "mimetype"}
            files["OEBPS/Styles/main.css"] = "p { margin: 0 }\n.para-ct { text-align: center; }\n"
            files["OEBPS/Text/ch01.xhtml"] = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" lang="zh-CN"><body>\n'
                '<div class="calibre1"><h1>章标题</h1><p>正文段落</p></div>\n'
                '<div class="calibre1">独立段落文本</div>\n'
                "</body></html>\n"
            )
            src = _write_epub(root / "input" / "WrapperDiv.epub", files)
            work = root / "_work" / "WrapperDiv_work"
            inspect_epub(src, work)
            out = package_epub(
                work, src, "zh-CN", OutputMode.BILINGUAL, root / "output", optimize_layout=True
            )
            with zipfile.ZipFile(out, "r") as zf:
                ch1 = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
                css = zf.read("OEBPS/Styles/main.css").decode("utf-8")
            self.assertIn('<div class="calibre1"><h1>章标题</h1><p>正文段落</p></div>', ch1)
            self.assertIn('<p class="calibre1">独立段落文本</p>', ch1)
            self.assertIn("margin: 6pt 0 0", css)
            self.assertNotIn("text-indent: 2em", css)

    def test_derive_pure_strips_nested_translated_classes_in_paired_containers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = create_sample_epub(root / "input" / "NestedTrans.epub", with_layout_issues=False)
            work = root / "_work" / "NestedTrans_work"
            inspect_epub(src, work)
            trans_ch1 = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            trans_ch1.parent.mkdir(parents=True, exist_ok=True)
            trans_ch1.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" lang="zh-CN" xml:lang="zh-CN">'
                '<head><title>一</title><link rel="stylesheet" type="text/css" href="../Styles/main.css"/></head>'
                '<body><h1>第一章</h1>'
                '<blockquote><p>Original quote text here.</p></blockquote>'
                '<blockquote class="translated"><p class="translated">这是嵌套引用译文段落内容。</p></blockquote>'
                "</body></html>\n",
                encoding="utf-8",
            )
            update_opf_metadata(
                opf_src=work / "OEBPS" / "content.opf",
                opf_dst=work / "_translated" / "OEBPS" / "content.opf",
                target_lang="zh-CN",
                mode=OutputMode.BILINGUAL,
                translated_title="嵌套测试",
                translated_description="测试描述。",
            )
            out = package_epub(
                work,
                src,
                "zh-CN",
                OutputMode.PURE,
                root / "output",
                derive_from_bilingual=True,
            )
            with zipfile.ZipFile(out, "r") as zf:
                pure_ch1 = zf.read("OEBPS/Text/ch01.xhtml").decode("utf-8")
            self.assertIn("这是嵌套引用译文段落内容。", pure_ch1)
            self.assertNotIn("Original quote text here.", pure_ch1)
            self.assertNotIn('class="translated"', pure_ch1)

    def test_zh_tw_cjk_linting_short_cjk_backmatter_and_tech_term_toc(self) -> None:
        from epub_translator.linter import _is_bilingual_concat, lint_xhtml_pair
        from epub_translator.naming import normalize_language
        from epub_translator.review import analyze_cross_file_consistency
        from epub_translator.types import SpineRole

        zh_tw = normalize_language("zh-TW")
        self.assertTrue(_is_bilingual_concat("System Architecture", "System Architecture 系統架構圖", zh_tw))
        self.assertFalse(_is_bilingual_concat("Kubernetes", "Kubernetes 實戰", zh_tw))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "dedication.xhtml"
            trans = root / "dedication_zh.xhtml"
            orig.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" lang="en"><body>'
                '<h1>Chapter One</h1>'
                '<p>To my beloved parents, John and Mary.</p>'
                "</body></html>\n",
                encoding="utf-8",
            )
            trans.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" lang="zh-Hant" xml:lang="zh-Hant"><body>'
                '<h1>Chapter One</h1>'
                '<p>To my beloved parents, John and Mary.</p>'
                '<p class="translated">獻給摯愛的父母。</p>'
                "</body></html>\n",
                encoding="utf-8",
            )
            errs, _ = lint_xhtml_pair(orig, trans, "dedication.xhtml", zh_tw, OutputMode.BILINGUAL)
            self.assertEqual([e.code for e in errs], [])

            bib_trans = root / "bib_zh.xhtml"
            bib_trans.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" lang="zh-TW"><body>'
                '<h1>參考文獻</h1>'
                '<p>Smith, John. An Extensive Academic Study of Modern Distributed Systems in Practice. Oxford Press, 2020.</p>'
                "</body></html>\n",
                encoding="utf-8",
            )
            bib_errs, bib_warns = lint_xhtml_pair(
                orig, bib_trans, "bib.xhtml", zh_tw, OutputMode.PURE, is_backmatter=True
            )
            self.assertEqual(bib_errs, [])
            self.assertIn("PARTIAL_UNTRANSLATED_PARAGRAPHS", [w.code for w in bib_warns])

            orig_dir = root / "o"
            trans_dir = root / "t"
            orig_dir.mkdir()
            trans_dir.mkdir()
            (orig_dir / "ch01.xhtml").write_text(orig.read_text(encoding="utf-8"), encoding="utf-8")
            (trans_dir / "ch01.xhtml").write_text(trans.read_text(encoding="utf-8"), encoding="utf-8")
            cross_issues, _, _ = analyze_cross_file_consistency(
                orig_dir=orig_dir,
                trans_dir=trans_dir,
                spine_roles=[("ch01.xhtml", SpineRole.BODY)],
                toc_ncx=None,
                toc_xhtml=None,
                check_untranslated_headings=True,
                bilingual=False,
                target_lang=zh_tw.short_code,
            )
            self.assertIn("UNTRANSLATED_HEADING", [i.code for i in cross_issues])

    def test_join_epub_path_and_chapter_with_footnotes_role_and_margin_cascade(self) -> None:
        from epub_translator.epub_io import classify_spine_role, join_epub_path
        from epub_translator.types import SpineRole
        from epub_translator.typography import analyze_css

        self.assertEqual(join_epub_path("OEBPS", "/Text/ch01.xhtml?v=1#top"), "OEBPS/Text/ch01.xhtml")

        with tempfile.TemporaryDirectory() as tmp:
            ch = Path(tmp) / "ch01.xhtml"
            ch.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                '<body epub:type="bodymatter"><section epub:type="chapter"><h1>Ch 1</h1></section>'
                '<section epub:type="footnotes"><p>Note 1</p></section></body></html>\n',
                encoding="utf-8",
            )
            role = classify_spine_role("Text/ch01.xhtml", ch, 0, 1, None, {})
            self.assertEqual(role, SpineRole.BODY)

        p1 = analyze_css("p.TX { margin-bottom: 1em; }\np.TX { margin: 0; }\n")
        self.assertIn("p.TX", p1.zero_margin_body_selectors)
        p2 = analyze_css("p.TX { margin-bottom: 0; }\np.TX { margin: 0.8em 0; }\n")
        self.assertNotIn("p.TX", p2.zero_margin_body_selectors)


if __name__ == "__main__":
    unittest.main()
