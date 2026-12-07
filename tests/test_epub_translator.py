"""Unit and integration tests for epub_translator."""

from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from epub_translator.epub_io import DC_NS, inspect_epub, plan_batches
from epub_translator.linter import lint_epub
from epub_translator.naming import (
    build_output_path,
    is_valid_bcp47,
    normalize_language,
    resolve_input_path,
    sanitize_stem,
)
from epub_translator.transforms import package_epub, update_opf_metadata
from epub_translator.types import EpubError, OutputMode
from tests.fixtures import create_sample_epub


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
            self.assertEqual(plan.remaining_count, 2)
            self.assertEqual(len(plan.round_assignments), 2)

            # Mark ch01 translated -> only 1 remaining -> direct mode
            cp = work / "_translated" / "OEBPS" / "Text" / "ch01.xhtml"
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text("<html/>", encoding="utf-8")
            info2 = inspect_epub(epub, work)
            plan2 = plan_batches(info2)
            self.assertEqual(plan2.mode, "direct")
            self.assertEqual(plan2.remaining_count, 1)
            self.assertEqual(plan2.skipped_files, ["OEBPS/Text/ch01.xhtml"])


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


if __name__ == "__main__":
    unittest.main()
