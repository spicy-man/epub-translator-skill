# epub-translator-skill

用 Coding Agent 翻译 ePub 电子书的工具集，改写自 [ludengz/awesome-epub-translator-skill](https://github.com/ludengz/awesome-epub-translator-skill)。

默认推荐使用 Gemini Neon Medium 或同级别及以上的模型，例如 Claude Sonnet、Claude Opus 或 GPT-5。这套工具把常驻指令压缩到了 7 行，不再手把手教模型怎么保留 HTML 标签或拼接上下文。较弱的模型更容易漏改属性或漏翻段落，需要靠 `review` 和 `lint` 报错再返工一轮。

## 为什么重构

原版项目用 39 KB 的 Markdown 提示词让模型自己解压、分批、改 OPF、修 CSS、打包和检查。把这些机械步骤交给模型做，既占上下文又容易出错。

现在这些机械步骤都写成了本地 Python 命令 `epub_translator`，只用标准库，不装第三方依赖。Agent 只需要负责翻译正文和核对译文，其余工作交给 CLI：

- `inspect` 解压电子书，检查 DRM、固定版式、排版问题、大书体量和续译进度。
- `plan` 按正文、注释和书目、目录三个阶段拆分并发批次，控制并发数、单批文件数和字节数。上次中断留下的损坏或半截 XML 会被自动重新排进队列。
- `review` 提取各章标题和上下文段落，方便核对典故、隐喻和双关语有没有译偏。它还会追踪跨文件的斜体书名，并在打包前检查单章 XML 合法性、重复 `id`、代码块是否被误改、`<html lang>` 和漏译问题。
- `update-opf` 按固定规则更新 `content.opf` 的书名、双语简介、语言代码、标识符和修改时间，不改动作者名。
- `package` 注入双语样式或纯中文 CJK 排版规范（可用 `--no-cjk-typography` 关闭）、按需修复阅读器排版、打包 `.epub`，然后自动运行 `lint`。`lint` 会核对三端目录一致、注释回引、元数据和压缩包结构，防止临时文件混进成品。

## 指令体积对比

| 指标 | v1.0 纯提示词版 | v2.0 CLI + 精简指令版 | 降幅 |
| --- | ---: | ---: | ---: |
| 常驻 `AGENTS.md` | 7,336 B, 74 行 | 1,369 B, 7 行 | 81.3% |
| 全部指令与参考文档 | 39,111 B, 782 行 | 1,369 B, 7 行 | 96.5% |

上表只统计静态指令文件大小。翻译整本书时，解压、分批、改元数据和打包都在本地 Python 里一次跑完，也会省掉大量工具试错轮次。正文翻译本身的 Token 消耗仍取决于原书字数。

## 环境要求

- Python 3.9 或更高版本，不需要安装第三方依赖。CI 在 Python 3.11 下运行。
- Coding Agent，推荐搭配 Gemini Neon Medium 或同级别及以上模型。

## 快速开始

### 配合 Coding Agent 使用

1. 克隆仓库，把原版 `.epub` 放进 `input/` 目录：
   ```bash
   git clone https://github.com/spicy-man/epub-translator-skill.git
   cd epub-translator-skill
   mkdir -p input
   cp /path/to/your-book.epub input/
   ```
2. 在这个目录里对 Agent 说："帮我把 `input/your-book.epub` 翻译成中文"。
3. Agent 会读取 [AGENTS.md](AGENTS.md)，先运行 `inspect` 并和你确认目标语言、纯译文或双语模式、是否开启 `--optimize-layout` 以及译风设定。确认后，Agent 会分批翻译、审校、更新元数据并打包，成品保存在 `output/` 目录。

### CLI 命令参考

查看所有子命令和参数：

```bash
python3 -m epub_translator --help
```

常用流程如下：

```bash
# 1. 解压并检查 ePub 结构、DRM、排版问题和续译状态
python3 -m epub_translator inspect book.epub

# 2. 按正文、注释和书目、目录三个阶段生成并行批次计划
python3 -m epub_translator plan book.epub --max-workers 3 --max-files 3 --max-bytes 200000

# 3. 由 Agent 完成章节和目录翻译，写入 <work_dir>/_translated/<relative_path>

# 4. 提取标题上下文、斜体书名，并做单章与跨文件检查，大书可加 --files 指定本轮文件
python3 -m epub_translator review book.epub --lang zh-CN --mode pure

# 5. 更新 content.opf 元数据
python3 -m epub_translator update-opf \
  --work-dir _work/<book>_translation_work \
  --lang zh-CN \
  --mode pure \
  --title "译文书名"

# 6. 注入样式与排版修复、打包成品 ePub 并自动执行 lint
python3 -m epub_translator package book.epub --lang zh-CN --mode pure --optimize-layout

# 7. 单独校验已打包的译本与原书
python3 -m epub_translator lint book.epub output/<translated>.epub --lang zh-CN --mode pure
```

## 项目结构

```text
.
├── AGENTS.md                   # Agent 工作区指令
├── epub_translator/
│   ├── cli.py                  # CLI 入口，包含 inspect、plan、review、update-opf、package、lint
│   ├── epub_io.py              # ePub 解压、角色分类和分阶段分批规划
│   ├── review.py               # 标题上下文提取、斜体书名追踪和跨文件一致性检查
│   ├── transforms.py           # OPF 元数据更新、双语/CJK 排版 CSS 注入与打包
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
