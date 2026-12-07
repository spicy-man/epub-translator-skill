# EPUB 翻译工作区规则（技能补丁）

本文件用于覆盖和补充 [awesome-epub-translator](.agents/skills/awesome-epub-translator/SKILL.md) 技能的默认行为。执行 EPUB 翻译任务时，**以下规则优先级高于原技能中的冲突条款**。

---

## 1. 目录与输出文件名规则（覆盖 Step 2 & Step 9.5）

### 工作区目录约定
* **原文档目录**：`input/`
  * 待翻译的原版 `.epub` 文件默认放入 `input/`。当用户只提供书名/文件名而未提供完整路径时，默认从 `input/` 中查找；若用户显式指定了其他路径，则以用户路径为准。
* **输出目录**：`output/`
  * 除非用户显式指定了输出路径，否则翻译完成后的 `.epub` 统一保存到 `output/` 目录（确保打包前目录已存在：`mkdir -p output`）。
* **临时工作目录**：`_work/<原文件名>_translation_work/`
  * 解压、分章翻译与断点续传缓存统一放在 `_work/` 下，保持 `input/` 和 `output/` 目录整洁。

### 输出文件名规则（中文直观风格）

* **先清洗源文件名**：生成输出文件名时，自动去掉原文件名中常见的下载站点/来源后缀标签（例如 `(z-library.sk, 1lib.sk, z-lib.sk)`、`(Z-Library)`、`(z-lib.org)` 等括号标注）以及多余的首尾空格。
* **纯译文模式（`pure`）**：`output/<清洗后原文件名>_<目标语言中文名>.epub`
  * 示例：`output/book_中文.epub`、`output/book_日文.epub`、`output/book_英文.epub`
* **双语模式（`bilingual`）**：`output/<清洗后原文件名>_<目标语言中文名>双语.epub`
  * 示例：`output/book_中文双语.epub`、`output/book_日文双语.epub`

### 打包安全兜底
* 执行 `zip` 或 Python 打包前，必须先将 `output_path` 解析为**绝对路径**（避免 `cd "$staging_dir"` 后把成品打进临时目录）。
* 打包前先检查目标路径：若文件已存在且用户确认覆盖，先 `rm -f "$output_path"` 再创建新包，禁止在旧压缩包上增量追加。

---

## 2. 导航目录（TOC）规则（覆盖 Step 7）

* **不保留原文**：无论是纯译文模式还是双语模式，`toc.ncx`（`<navLabel><text>`）以及 `toc.xhtml`（`<nav epub:type="toc">` 和 `<nav epub:type="landmarks">`）**一律只保留译文**，不要拼接原文。
* 严禁修改任何 `src`、`href`、`id` 属性，不要翻译 `<nav epub:type="page-list">` 中的页码项。

---

## 3. 元数据（`content.opf`）处理规则（覆盖 Step 8）

更新 `content.opf` 中的 `<metadata>` 时严格遵循以下规范：

1. **书名 `<dc:title>`**：使用 **`译名（<模式标注>）`** 格式（中文全角括号）：
   * 纯译文模式（中文为例）：**`译名（中译版）`**（其他目标语言对应标注，如 `（日译版）`、`（英译版）`）
   * 双语对照模式：**`译名（双语对照版）`**
   * 若存在多个 `<dc:title>`（如副标题 `subtitle`），主标题使用 `译名（中译版/双语对照版）` 格式，副标题直接保留译文。
2. **书籍简介 / 说明信息 `<dc:description>`**：**保留外语原文与译文**（建议格式：译文在前，空一行后附原外语内容；若原文包含 XML 特殊字符如 `&`、`<`、`>`，必须正确转义，保持合法 XML）。
3. **作者信息 `<dc:creator>`**：**不要翻译**，完整保留原作者名及相关属性（如 `opf:file-as`、`opf:role` 等）。
4. **语言代码 `<dc:language>`**：修改为标准 BCP-47 / ISO 语言代码（例如简体中文用 `zh-CN`，繁体中文用 `zh-TW`，英文用 `en`，日文用 `ja`），不要填写 `Chinese` 等自然语言名称。
5. **书籍唯一标识 `<dc:identifier>`**：在原标识值末尾**加上语言后缀**（不改动该标签的 `id` 属性本身，以免破坏 `<package unique-identifier="...">` 的引用关系）：
   * 纯译文模式：`<原identifier>-<lang>`（如 `-zh`、`-ja`）
   * 双语模式：`<原identifier>-<lang>-bilingual`（如 `-zh-bilingual`）
6. **修改时间（仅 ePub 3）**：如果存在 `<meta property="dcterms:modified">`，更新为当前 UTC 时间（`YYYY-MM-DDTHH:MM:SSZ`）。

---

## 4. Antigravity 运行时工具映射

原技能文档面向 Claude Code 编写，在本环境中执行时按以下方式映射工具：

* `Read tool` → `read_file`
* `Write tool` → `write_file`（保持“整文件一次性重写”，不要逐段 `edit_file`）
* `Agent subagents` → `invoke_subagent`（`TypeName` 使用 `"self"`，并行翻译最多 3 个子代理）
* 打包前必须确认 `_staging/` 中不含 `_translation_work`、`_translated`、`.md`、`.py`、`.log` 等工作区临时文件。

---

## 5. 排版兼容性检查与可选修复（Step 5 & Step 9）

* **自动检测（只检查，不擅自修改）**：在 Step 5 检查原书结构与 CSS 时，顺带检查是否存在影响现代阅读器（如 Liseur、Apple Books、微信读书等）调节体验的问题：
  1. 正文段落未使用 `<p>` 标签（例如使用 `<div class="item">` / `<div class="calibre...">`），导致阅读器的“段距”调节无法生效；
  2. CSS 中对正文段落写死了 `margin: 0` 或过小的基准字号（如 `font-size: 0.8rem`）。
* **由用户自主选择**：若检测到上述情况，在 Step 5.5 确认翻译参数时一并提示用户选择：
  * **保留原书排版**：100% 保持原书 HTML 标签与 CSS 不变；
  * **开启阅读器排版优化**：打包前将正文段落 `<div>` 规范化为标准 `<p>` 标签，将写死的 `margin: 0` 改为适中默认段距（如 `6pt 0 0`），并将过小的 `0.8rem` 正文字号还原为 `1em`（首行缩进可按中文习惯使用 `2em`），以兼容阅读器段距与字号滑块调节。

---

## 6. 主代理质量校验与全书一致性规则（Step 6.2 & Step 7 扩展）

1. **每轮标题语境强制核验（不再只查 XML 与首尾行）**：
   * 每轮子代理完成后，主代理**必须亲自提取本轮所有译文文件中的所有章节与小节标题**（包括 `<h1>`–`<h6>` 及带标题样式类的段落，如 `<p class="h2title">`、`.chapter-title` 等），对照英文原文及其所在章节的上下文段落（特别是典故、引语、双关或隐喻型标题），逐条核验标题译文是否贴合语境、有无望文生义或字面硬译。
   * 发现问题须立即修正，并在本轮进度汇报中向用户说明核验与修正情况。
2. **延后翻译内部 HTML 目录页**：
   * 书内正文中的内部 HTML 目录页（如 `cont.html`、`TOC.xhtml`、`contents.xhtml`、`bundle_content.xhtml` 等）**一律延后至全书所有正文章节译完后再翻译（或统一校对覆盖）**，在 Step 7 与 `toc.ncx` / `toc.xhtml` 同步对齐，确保目录页与正文最终敲定的中文标题 100% 一致。
3. **注释、参考文献与索引回引标题全量对齐**：
   * 若书中存在独立的注释、参考文献、资料来源或索引文件（如 `sources*`、`notes*`、`bibliography*`、`index*` 等），应尽量安排在正文章节全部译完后再翻译；若部分注释/书目文件已先行译出，全书正文译完后主代理必须统一扫描核对其中引述的各章、各节标题及斜体书名/篇名，确保与正文最终译文完全一致。
