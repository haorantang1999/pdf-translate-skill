---
name: pdf-translate-skill
description: |
  把英文 PDF 翻译成中文，保留公式、图表与双栏排版，输出纯中文版和中英对照版两个 PDF。
  当用户提到 PDF 翻译、英文论文转中文、论文翻译、pdf2zh、babeldoc 时触发。
version: 2.0.0
license: MIT
---

# PDF 英译中

引擎 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.8.2（Apache-2.0）。输出两个文件：

- `<名>.zh.mono.pdf` — 纯中文版
- `<名>.zh.dual.pdf` — 中英左右对照，页宽是源文件的 2 倍

## 运行

```bash
"$SKILL_DIR/run.sh" paper.pdf -o out/
```

`run.sh` 会自动加载 `.env`（端点 / 模型 / key / 术语表）。没装过先跑 `python install.py`。

常用参数（透传给 babeldoc）：

| 参数 | 作用 |
|---|---|
| `-o DIR` | 输出目录 |
| `-p 1-5` | 只翻指定页 |
| `-q 4` | 翻译并发 QPS |
| `--ignore-cache` | 忽略缓存全量重译 |

> `-p` 只控制**翻译哪些页**，产物仍保留原文全部页（未翻的页是英文原样）。
> 想要只留翻译过的页，加 `--only-include-translated-page`。

## 术语表

术语表是 CSV（表头 `source,target`），由 `.env` 的 `PDFT_GLOSSARY` 指定。仓库自带三套：

| 文件 | 方向 |
|---|---|
| `assets/glossary.csv` | 通用（默认） |
| `assets/glossary_llm.csv` | 大语言模型 / 多模态 / 扩散语言模型 |
| `assets/glossary_3d.csv` | 3D 视觉 / 新视角合成 / 3DGS |

术语匹配**大小写不敏感**，同一个词不必写两遍。CSV 里的逗号和引号按标准 CSV 转义。

换术语表**必须同时加 `--ignore-cache`**，否则会命中旧缓存、译文纹丝不动。

> ⚠️ **不要同时用 `--custom-system-prompt` 和术语表**。custom prompt 会压过术语表 ——
> 实测术语表写 `transformer→Transformer` 时，custom prompt 要求译「变形金刚」就会输出变形金刚。
> 需要术语约束就用术语表，别写 prompt。

## 交付前必须自检

babeldoc 不会 100% 翻译成功，不验一遍会把半成品交出去：

```bash
"$SKILL_DIR/run.sh" --qa 原.pdf out/paper.zh.mono.pdf
"$SKILL_DIR/run.sh" --qa 原.pdf out/paper.zh.dual.pdf --dual
```

翻译时用了 `-p` 就必须把同样的范围告诉验收脚本，否则它会拿裁剪过的译文去比整份源文件、
误报 FAILED：

```bash
"$SKILL_DIR/run.sh" --qa 原.pdf out/paper.zh.mono.pdf --pages 1-5
```

检查页数 / 页面尺寸 / 图像数 / 逐页 CJK 占比 / 数值保真 / 专名保真 / 漏译块 / 竖排工件。
退出码 0 = 通过（可能仍有 WARN 要人工确认）。

图内对话气泡、表格数字、参考文献、作者名与机构保留英文是正常的，**只补真正的正文漏译**。

## 已知限制

- **不要用裸 `python`**：Windows 上 PATH 里的 `python` 常是 Microsoft Store 存根，
  必须走 `run.sh` / `run.cmd`，它们会显式指定 venv 解释器。
- **onnxruntime 是硬依赖**：版面分析靠 DocLayout-YOLO，无法跳过；首次运行会下载模型。
- **推理模型**：babeldoc 把 `max_tokens` 写死 2048，reasoning 会把它吃光，
  导致整段译文为空并被写进缓存；推理型模型还会把自述（"Wait… Need continue"）
  写进译文、截断 JSON 数组。`launch.py` 已默认抬到 `PDFT_MAX_TOKENS=8192`、
  校验返回内容（空 / 泄漏 / 非 JSON 数组都会重试）、启动时清掉这些坏缓存。
  端点不接受大 `max_tokens` 就调低，或换非推理模型。
- 升级引擎后要重建 venv（babeldoc 0.8.2 要求 Python ≥3.11、pymupdf ≥1.26.7）。
