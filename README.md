# epub-translator-skill

面向 Coding Agent（如 Claude Code、Codex、Antigravity 等）的 ePub 电子书翻译工具包与工作流。

本项目起源并重构自 [ludengz/awesome-epub-translator-skill](https://github.com/ludengz/awesome-epub-translator-skill)。

## 为什么重构

原项目采用纯 Markdown 提示词（约 37.5KB）驱动 Agent 完成 ePub 解包、排版检测、分批、OPF 修改、打包与校验。在实际使用中，将大量确定性的工程操作交给 LLM 容易出现遗漏、格式损坏或上下文臃肿。

本项目将所有确定性步骤下沉为**零第三方依赖的强类型 Python CLI（`epub_translator`）+ 自动化 Linter**，并通过盲测消融实验将 Agent 指令（`AGENTS.md`）精简到最小不可约集合，让 Agent 专注于翻译质量与译风一致性：

- **确定性工程逻辑全部代码化**：解包检查、DRM 检测、按角色（正文 → 注释/书目 → 内部目录及 `toc.ncx`/`toc.xhtml` 导航）与字节/文件数分批规划、OPF 元数据更新、CSS/排版修复、打包以及全量结构校验。
- **Agent 专注翻译**：翻译前确认目标语言、输出模式（纯译文 / 双语对照）、排版优化与译风档案（`style_profile.md`），其余交给 CLI。
- **内置审校与严格 Linter**：`review` 提取各章标题（含 `.h2title`/`.chapter-title` 等样式类段落）及上下文段落与斜体书名对照，并支持在每轮翻译后直接对单章执行 XML 合法性、重复 `id`、代码块、`<html lang>` 与漏译校验；打包时执行全量结构、OPF 元数据、跨三端目录（`toc.ncx`/`toc.xhtml`/内部目录页）一致性、注释/参考文献回引对齐、斜体书名一致性与临时文件校验。
- **支持可靠的断点续译**：已翻译章节存放在 `<work_dir>/_translated/<relative_path>`，`inspect` 与 `plan` 会校验已译文件是否为合法完整的 XML，自动跳过已完成章节并把中断截断的半截文件重新排入待译队列，同时复用 `style_profile.md`。

## Token 与上下文开销对比

| 指标 | 重构前（纯提示词版） | 重构后（CLI + 消融验证后 `AGENTS.md`） | 降幅 |
| --- | ---: | ---: | ---: |
| 常驻 `AGENTS.md` | 7,336 B（74 行） | 1,369 B（7 行） | **~81.3%** |
| 全部指令与参考文档（含 `SKILL.md`、`references/`、`rules/`） | 39,111 B（782 行） | 1,369 B（7 行） | **~96.5%** |

> 注：以上为指令文本本身的静态开销估算（按常见 LLM Tokenizer 换算）。实际翻译整本书时，由于主 Agent 与并行子 Agent 每轮都会携带上下文，且解包、分批、OPF 修改、CSS 修复、打包与校验全部由本地 Python CLI 一次完成，不再消耗 LLM 推理和试错轮次，**工程流程相关的额外 Token 消耗也会大幅降低**（正文翻译本身的输入/输出 Token 仍取决于原书字数）。

## 环境要求

- Python 3.9+（仅使用标准库，无需安装额外依赖；CI 在 Python 3.11 下验证）

## 快速开始

### 1. 配合 Coding Agent 使用（推荐）

1. 克隆仓库并将待翻译的 `.epub` 文件放入 `input/` 目录：
   ```bash
   git clone https://github.com/spicy-man/epub-translator-skill.git
   cd epub-translator-skill
   mkdir -p input
   cp /path/to/your-book.epub input/
   ```
2. 在该工作区中向你的 Coding Agent 发出指令（例如：“帮我把 `input/your-book.epub` 翻译成中文”）。
3. Agent 会自动读取 [AGENTS.md](AGENTS.md)，先执行 `inspect` 与你确认目标语言、模式（`pure` / `bilingual`）、是否开启 `--optimize-layout` 以及译风设定，随后分批翻译、更新元数据并打包校验，最终成品输出到 `output/` 目录。

### 2. CLI 命令参考

查看所有子命令与参数：

```bash
python3 -m epub_translator --help
```

常用工作流命令：

```bash
# 1. 解包并检查 ePub（manifest、spine、DRM、排版问题、续译状态）
python3 -m epub_translator inspect book.epub

# 2. 按阶段（body -> backmatter -> toc）为未翻译章节生成并行批次计划
python3 -m epub_translator plan book.epub --max-workers 3 --max-files 3 --max-bytes 200000

# 3. （由 Agent 完成章节与目录翻译，写入 <work_dir>/_translated/<relative_path>）

# 4. 提取章节标题与上下文、斜体书名、单章结构与跨文件一致性问题供审校（大书可加 --files 指定本轮文件）
python3 -m epub_translator review book.epub --lang zh-CN --mode pure

# 5. 确定性更新 content.opf 元数据
python3 -m epub_translator update-opf \
  --work-dir _work/<book>_translation_work \
  --lang zh-CN \
  --mode pure \
  --title "译文书名"

# 6. 注入样式/排版优化、打包成品 ePub 并自动执行 lint
python3 -m epub_translator package book.epub --lang zh-CN --mode pure --optimize-layout

# 7. 单独校验已打包的译本与原书
python3 -m epub_translator lint book.epub output/<translated>.epub --lang zh-CN --mode pure
```

## 项目结构

```text
.
├── AGENTS.md                   # 精简后的 Agent 工作区指令
├── epub_translator/
│   ├── cli.py                  # CLI 入口（inspect / plan / review / update-opf / package / lint）
│   ├── epub_io.py              # ePub 解包、OPF/manifest/spine 角色分类与分阶段分批规划
│   ├── review.py               # 标题与上下文提取、斜体书名追踪及跨文件一致性检查
│   ├── transforms.py           # OPF 元数据更新、双语/排版 CSS 注入与打包
│   ├── linter.py               # 结构、元数据、TOC、回引与译文完整性校验器
│   ├── naming.py               # 语言规范化（BCP 47）与路径命名工具
│   └── types.py                # 强类型数据结构定义
├── tests/                      # 单元测试与集成测试
└── .github/workflows/ci.yml    # GitHub Actions CI
```

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## 致谢

- 灵感与原始工作流来自 [ludengz/awesome-epub-translator-skill](https://github.com/ludengz/awesome-epub-translator-skill)。
