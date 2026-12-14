# epub-translator-skill

用 AI 翻译 ePub 电子书的工具集，改写自 [ludengz/awesome-epub-translator-skill](https://github.com/ludengz/awesome-epub-translator-skill)。

模型只负责翻译正文和核对译文，解压、分批、排版、元数据更新、打包和校验都由标准库 Python 工具 `epub_translator` 完成。默认一次翻译输出双语对照版和纯译文版两本 `.epub`。

推荐使用 Gemini Neon Medium、Claude Sonnet、Claude Opus 或 GPT-5 及以上模型。较弱的模型更容易漏改属性或漏翻段落，需要依赖 `review` 和 `lint` 报错返工。

## 快速开始

### Gemini 网页版

在支持代码执行的 Gemini 网页版中新建对话，发送下面这句话：

```text
请读取 https://raw.githubusercontent.com/spicy-man/epub-translator-skill/main/INSTALL.md 并按步骤帮我安装或更新 epub-translator 技能。
```

安装完成后，上传 `.epub` 电子书并发送：

```text
用 @epub-translator 帮我把这本书翻译成中文
```

Gemini 会先和你确认目标语言、译风和排版选项，随后分批翻译、审校并打包出双语对照版和纯译文版两本 `.epub`。

如需手动打包本地文件夹上传，运行 `python3 scripts/export_web_skill.py`，再把生成的 `dist/epub-translator/` 拖进 Gemini 的 "上传技能" 窗口。

### 本地 Coding Agent

1. 克隆仓库并把原书放进 `input/` 目录：
   ```bash
   git clone https://github.com/spicy-man/epub-translator-skill.git
   cd epub-translator-skill
   mkdir -p input
   cp /path/to/your-book.epub input/
   ```
2. 在仓库目录中让 Agent 翻译这本书，例如发送 "帮我把 `input/your-book.epub` 翻译成中文"。
3. Agent 读取 [AGENTS.md](AGENTS.md)，运行 `inspect` 并和你确认选项，完成后把两本成品保存在 `output/` 目录。

## 工作原理

原版项目用 39 KB 的 Markdown 提示词让模型自己处理解压、分批、改 OPF、修 CSS、打包和校验。把机械步骤交给模型既占上下文，又容易产出损坏的 XML。

现在这些步骤全部收进本地 Python 包 `epub_translator`，零第三方依赖，包含 6 个子命令：

- `inspect` 解压电子书，提取开篇样本段落，检查 DRM、固定版式、排版问题、大书体量和续译进度。
- `plan` 按正文、注释和书目、目录三个阶段生成并发批次，控制并发数、单批文件数和字节数，并自动重排上次中断留下的损坏 XML。
- `review` 提取各章标题与上下文段落，追踪跨文件斜体书名，在打包前检查单章 XML 合法性、重复 `id`、代码块完整性、`<html lang>` 和漏译。
- `update-opf` 按固定规则更新 `content.opf` 的书名、双语简介、语言代码、标识符和修改时间，保持作者名不变。
- `package` 默认以 `--mode both` 同时输出双语对照版和纯译文版。纯中文版自动注入 CJK 排版样式，可用 `--no-cjk-typography` 关闭。打包结束后自动执行 `lint`。
- `lint` 核对三端目录一致、注释回引、元数据和压缩包结构，阻止临时文件混入成品。

## 指令体积对比

| 指标 | v1.0 纯提示词版 | 当前 CLI + 精简指令版 | 降幅 |
| --- | ---: | ---: | ---: |
| 常驻 `AGENTS.md` | 7,336 B, 74 行 | 1,906 B, 7 行 | 74.0% |
| 全部本地常驻指令 | 39,111 B, 782 行 | 1,906 B, 7 行 | 95.1% |

上表只统计静态指令大小。正文翻译本身的 Token 消耗仍取决于原书字数。

## 环境要求

- Python 3.9 或更高版本，零第三方依赖。CI 在 Ubuntu 和 Windows 的 Python 3.11、3.13 下运行。
- Gemini 网页版，或本地 Coding Agent。

## CLI 命令参考

查看全部子命令和参数：

```bash
python3 -m epub_translator --help
```

常用流程如下：

```bash
# 1. 解压并检查 ePub 结构、DRM、排版问题和续译状态
python3 -m epub_translator inspect book.epub

# 2. 按正文、注释和书目、目录三个阶段生成并行批次计划
python3 -m epub_translator plan book.epub --max-workers 3 --max-files 3 --max-bytes 200000

# 3. 由 Agent 完成双语章节和目录翻译，写入 <work_dir>/_translated/<relative_path>

# 4. 提取标题上下文、斜体书名，并做单章与跨文件检查，大书可加 --files 指定本轮文件
python3 -m epub_translator review book.epub --lang zh-CN --mode bilingual

# 5. 更新 content.opf 元数据（原书含 <dc:description> 时需传 --description）
python3 -m epub_translator update-opf \
  --work-dir _work/<book>_translation_work \
  --lang zh-CN \
  --mode bilingual \
  --title "译文书名" \
  --description "译文简介"

# 6. 同时打包双语版与纯译文版两本 ePub 并自动执行 lint
python3 -m epub_translator package book.epub --lang zh-CN --mode both --optimize-layout

# 7. 单独校验已打包的译本与原书
python3 -m epub_translator lint book.epub output/<translated>.epub --lang zh-CN --mode pure
```

## 项目结构

```text
.
├── AGENTS.md                   # 本地 Coding Agent 工作区指令
├── INSTALL.md                  # Gemini 网页版一键安装引导
├── web/SKILL.md                # 网页版技能说明，不放在本地自动发现路径中
├── scripts/
│   └── export_web_skill.py     # 手动导出网页版技能文件夹与 zip 包到 dist/
├── epub_translator/
│   ├── cli.py                  # CLI 入口
│   ├── epub_io.py              # ePub 解压、角色分类和分阶段分批规划
│   ├── review.py               # 标题上下文提取、斜体书名追踪和跨文件检查
│   ├── transforms.py           # OPF 更新、双语派生纯译文、CSS 注入与打包
│   ├── typography.py           # 出版商 CSS 分析与纯中文 CJK 排版规范生成
│   ├── linter.py               # 结构、元数据、目录、回引和漏译校验器
│   ├── naming.py               # BCP-47 语言规范化与路径命名
│   └── types.py                # 数据结构定义
├── tests/                      # 单元测试与集成测试
└── .github/workflows/ci.yml    # GitHub Actions CI
```

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## 致谢

改写自 [ludengz/awesome-epub-translator-skill](https://github.com/ludengz/awesome-epub-translator-skill)。
