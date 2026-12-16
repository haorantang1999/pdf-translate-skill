# pdf-translate-skill

让 AI agent 帮你把英文 PDF 翻译成中文，**保留公式、图表与双栏排版**，输出纯中文版和中英对照版两个 PDF。

引擎是 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.8.2（Apache-2.0），本仓库只做一层薄壳：装环境、配端点、挂术语表、验收产物。

## 安装

直接对 agent 说：

> 帮我装一下这个 skill：https://github.com/haorantang1999/pdf-translate-skill

手动安装：

```bash
git clone https://github.com/haorantang1999/pdf-translate-skill.git
cd pdf-translate-skill
python install.py                    # 默认装给 Claude Code
# python install.py --agent workbuddy
# python install.py --agent opencode
```

向导做三件事：uv 建 venv 装 babeldoc → 部署 skill 到 agent 目录 → 配置 OpenAI 兼容端点（base_url / 模型 / key，写入本地 `.env`）。

## 使用

```bash
./run.sh paper.pdf -o out/           # 翻译一篇
./run.sh --qa 原.pdf out/paper.zh.mono.pdf          # 交付前验收
./run.sh paper.pdf -o out/ -p 1-5    # 只翻前 5 页
```

产出 `paper.zh.mono.pdf`（纯中文）和 `paper.zh.dual.pdf`（左右对照）。

日常用法其实是让 agent 代劳：

```
你：把这篇 PDF 翻译成中文
Agent：调用 babeldoc（MiniMax 端点 + 术语表约束）…
      → out/paper.zh.mono.pdf
      → out/paper.zh.dual.pdf
      → 自检 8 项通过
```

## 术语表

术语表是 CSV（表头 `source,target`），匹配大小写不敏感。仓库自带三套：

| 文件 | 方向 | 条数 |
|---|---|---|
| `assets/glossary.csv` | 通用 | 42 |
| `assets/glossary_llm.csv` | 大语言模型 / 多模态 / 扩散语言模型 | 151 |
| `assets/glossary_3d.csv` | 3D 视觉 / 新视角合成 / 3DGS | 70 |

在 `.env` 里用 `PDFT_GLOSSARY` 指定。**换术语表必须同时加 `--ignore-cache`**，否则会命中旧缓存、译文纹丝不动。

> ⚠️ 不要同时用 `--custom-system-prompt` 和术语表 —— custom prompt 会压过术语表。

## 常见问题

**能翻扫描件吗？** 能，babeldoc 有 OCR 模式（`--ocr-mode auto`）。

**必须联网吗？** 引擎和模型下载要联网；翻译本身走你配的端点，用 Ollama 可以全本地。

**会改坏原 PDF 吗？** 不会，原文件只读，输出是新的 `.zh.mono` / `.zh.dual`。

**为什么不用 pdf2zh？** 上游 pdf2zh 自 2025-07 停更在 1.9.11，并把 babeldoc 锁在 `<0.3.0`。
直连 babeldoc 0.8.2 能用上原生术语表、去掉 4 个上游补丁，venv 也从 839M 降到 563M。

**装完占多大？** venv 约 563 MB（65 个包）。大头是 onnxruntime 和版面分析模型，
这是版面保真的必要代价，无法跳过。

## License

本仓库（skill 指令、安装器、脚本）采用 **MIT**。
引擎 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 为 Apache-2.0。
