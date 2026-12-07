"""Synthetic realistic ePub fixture builders for tests and ablation evals."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Dict


def _write_epub(path: Path, files: Dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return path


def create_sample_epub(
    path: Path,
    *,
    with_layout_issues: bool = False,
    with_drm: bool = False,
    fixed_layout: bool = False,
    include_css: bool = True,
) -> Path:
    css_content = (
        "body { font-family: serif; font-size: 0.8rem; }\n"
        "p, div.calibre1 { margin: 0; line-height: 1.5; }\n"
        if with_layout_issues
        else "body { font-family: serif; font-size: 1em; }\np { margin: 0.5em 0; }\n"
    )

    ch1_body = (
        '<div class="calibre1">This is a <em>very important</em> concept in <strong>Python</strong> programming for modern engineers.</div>\n'
        '<div class="calibre1">Good systems turn fragile prose into <em>verified code</em> and automated checks.</div>\n'
        '<pre><code>def verify_epub(path: str) -> bool:\n    return path.endswith(".epub")</code></pre>\n'
        '<p><img src="../Images/fig1.png" alt="Architecture diagram of the pipeline"/></p>'
        if with_layout_issues
        else '<p>This is a <em>very important</em> concept in <strong>Python</strong> programming for modern engineers.</p>\n'
        '<p>Good systems turn fragile prose into <em>verified code</em> and automated checks.</p>\n'
        '<pre><code>def verify_epub(path: str) -> bool:\n    return path.endswith(".epub")</code></pre>\n'
        '<p><img src="../Images/fig1.png" alt="Architecture diagram of the pipeline"/></p>'
    )

    ch2_body = (
        '<div class="calibre1">In the second chapter, we measure whether extra instructions actually improve outcomes.</div>\n'
        '<div class="calibre1">When a rule can be checked by a compiler or linter, prose only wastes context tokens.</div>\n'
        '<p><a href="ch01.xhtml#top">Return to Chapter 1</a></p>'
        if with_layout_issues
        else '<p>In the second chapter, we measure whether extra instructions actually improve outcomes.</p>\n'
        '<p>When a rule can be checked by a compiler or linter, prose only wastes context tokens.</p>\n'
        '<p><a href="ch01.xhtml#top">Return to Chapter 1</a></p>'
    )

    css_manifest = (
        '    <item id="css" href="Styles/main.css" media-type="text/css"/>\n'
        if include_css
        else ""
    )
    css_link = (
        '  <link rel="stylesheet" type="text/css" href="../Styles/main.css"/>\n'
        if include_css
        else ""
    )
    fixed_meta = (
        '    <meta property="rendition:layout">pre-paginated</meta>\n'
        if fixed_layout
        else ""
    )

    files: Dict[str, str] = {
        "META-INF/container.xml": """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
""",
        "OEBPS/content.opf": f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="bookid">urn:uuid:12345678-1234-1234-1234-123456789abc</dc:identifier>
    <dc:title>Systems of Verification</dc:title>
    <dc:title>A Practical Guide to Executable Rules</dc:title>
    <dc:creator opf:file-as="Doe, Jane" opf:role="aut">Jane Doe</dc:creator>
    <dc:language>en</dc:language>
    <dc:description>A concise guide to types, lints &amp; tests for &lt;reliable&gt; workflows.</dc:description>
    <dc:subject>Software Engineering</dc:subject>
    <meta property="dcterms:modified">2024-01-15T10:00:00Z</meta>
{fixed_meta}  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="nav" href="toc.xhtml" media-type="application/xhtml+xml" properties="nav"/>
{css_manifest}    <item id="ch01" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch02" href="Text/ch02.xhtml" media-type="application/xhtml+xml"/>
    <item id="fig1" href="Images/fig1.png" media-type="image/png"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="ch01"/>
    <itemref idref="ch02"/>
  </spine>
</package>
""",
        "OEBPS/toc.ncx": """<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="urn:uuid:12345678-1234-1234-1234-123456789abc"/></head>
  <docTitle><text>Systems of Verification</text></docTitle>
  <navMap>
    <navPoint id="np-1" playOrder="1">
      <navLabel><text>Chapter 1: Executable Rules</text></navLabel>
      <content src="Text/ch01.xhtml"/>
    </navPoint>
    <navPoint id="np-2" playOrder="2">
      <navLabel><text>Chapter 2: Empirical Ablation</text></navLabel>
      <content src="Text/ch02.xhtml"/>
    </navPoint>
  </navMap>
</ncx>
""",
        "OEBPS/toc.xhtml": """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">
<head><title>Table of Contents</title></head>
<body>
  <nav epub:type="toc">
    <h1>Table of Contents</h1>
    <ol>
      <li><a href="Text/ch01.xhtml">Chapter 1: Executable Rules</a></li>
      <li><a href="Text/ch02.xhtml">Chapter 2: Empirical Ablation</a></li>
    </ol>
  </nav>
  <nav epub:type="landmarks">
    <ol>
      <li><a epub:type="bodymatter" href="Text/ch01.xhtml">Start Reading</a></li>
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
        "OEBPS/Text/ch01.xhtml": f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
  <title>Chapter 1</title>
{css_link}</head>
<body>
  <h1 id="top">Chapter 1: Executable Rules</h1>
  {ch1_body}
</body>
</html>
""",
        "OEBPS/Text/ch02.xhtml": f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
  <title>Chapter 2</title>
{css_link}</head>
<body>
  <h1>Chapter 2: Empirical Ablation</h1>
  {ch2_body}
</body>
</html>
""",
        "OEBPS/Images/fig1.png": "PNGPLACEHOLDER",
    }

    if include_css:
        files["OEBPS/Styles/main.css"] = css_content

    if with_drm:
        files["META-INF/encryption.xml"] = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">
    <CipherData><CipherReference URI="OEBPS/Text/ch01.xhtml"/></CipherData>
  </EncryptedData>
</encryption>
"""

    return _write_epub(path, files)
