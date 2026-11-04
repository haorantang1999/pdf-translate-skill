#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_watermark.py —— 去掉 BabelDOC 注入的推广页脚，并把被连带擦除的标题原样写回
=============================================================================

问题
----
babeldoc 会在第 1 页注入一行自己的推广文字（例如「本文由 BabelDOC 翻译」）。
这是**第三方宣传语，不属于论文内容**，交付前应当清除。

难点
----
这行页脚的行框与论文标题的行框在**纵向重叠**。直接用 redact 矩形擦页脚时，
PyMuPDF 是按**字体框**（而非墨迹框）判定相交的，会把标题前半段一起擦掉。

解法
----
  1. 页脚 + 标题一起擦除；
  2. 用**原字体、原字号、原基线**把标题重新写回去（文本仍可选中 / 可提取）。

写 CJK 文字必须用 TextWriter + fitz.Font：
`page.insert_textbox(fontfile=...)` 会**静默丢掉全部 CJK 字形**，渲染成一串 `?`。

用法
----
    python assets/fix_watermark.py <in.pdf> <out.pdf>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    import fitz
except ImportError:
    sys.exit("需要 PyMuPDF：python -m pip install pymupdf")

# babeldoc 缓存的中文字体（运行翻译时会自动下载）
FONT_CANDIDATES = [
    Path.home() / ".cache" / "babeldoc" / "fonts" / "SourceHanSerifCN-Regular.ttf",
    Path("/usr/share/fonts/opentype/source-han-serif/SourceHanSerifCN-Regular.otf"),
]
TITLE_MIN_SIZE = 15.0
CJK_FONT_HINT = "SourceHanSerif"


def find_font() -> str:
    for p in FONT_CANDIDATES:
        if p.exists():
            return str(p)
    raise SystemExit(
        "找不到中文字体 SourceHanSerifCN-Regular.ttf。\n"
        "先跑一次翻译让 babeldoc 下载它，或把字体放到 %s" % FONT_CANDIDATES[0]
    )


def find_title(page):
    """找出被翻译过的中文标题 span，返回 (text, x0, baseline_y, size)。"""
    best = None
    for blk in page.get_text("dict")["blocks"]:
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                if sp["size"] < TITLE_MIN_SIZE:
                    continue
                if CJK_FONT_HINT not in sp["font"]:
                    continue
                if not any("\u4e00" <= c <= "\u9fff" for c in sp["text"]):
                    continue
                if best is None or sp["bbox"][1] < best[1][1]:
                    best = (sp["text"], sp["bbox"], sp["size"])
    if best is None:
        return None

    text, bbox, size = best
    # 基线：从 texttrace 里取该标题首个字形的 origin
    baseline = None
    for sp in page.get_texttrace():
        if abs(sp.get("size", 0) - size) > 0.01:
            continue
        chars = sp.get("chars", "")
        if not chars:
            continue
        origin = chars[0][2]
        if abs(origin[0] - bbox[0]) < 1.0:
            baseline = origin[1]
            break
    if baseline is None:
        baseline = bbox[1] + size * 0.88
    return text, bbox[0], baseline, size


def main() -> int:
    ap = argparse.ArgumentParser(description="去 BabelDOC 推广页脚并写回标题")
    ap.add_argument("src")
    ap.add_argument("out")
    args = ap.parse_args()

    doc = fitz.open(args.src)
    page = doc[0]

    footer_rect = None
    for b in page.get_text("blocks"):
        if "BabelDOC" in b[4] and ("翻译" in b[4] or "PDFMathTranslate" in b[4]):
            footer_rect = fitz.Rect(b[:4])
            break
    if footer_rect is None:
        print("no BabelDOC footer found -> nothing to do")
        doc.save(args.out, garbage=4, deflate=True)
        return 0

    title = find_title(page)
    if title is None:
        print("ERROR: 找不到被翻译过的中文标题 span，无法安全写回；请人工处理。")
        return 1
    text, tx0, baseline, size = title
    print("footer rect : %s" % (tuple(round(v, 1) for v in footer_rect),))
    print("title       : %r" % text[:60])
    print("title origin: x=%.3f baseline=%.3f size=%.2f" % (tx0, baseline, size))

    erase = fitz.Rect(footer_rect)
    for blk in page.get_text("dict")["blocks"]:
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                if sp["size"] >= TITLE_MIN_SIZE and CJK_FONT_HINT in sp["font"]:
                    erase |= fitz.Rect(sp["bbox"])
    print("erase rect  : %s" % (tuple(round(v, 1) for v in erase),))

    page.add_redact_annot(erase)
    page.apply_redactions(
        images=fitz.PDF_REDACT_IMAGE_NONE,
        graphics=fitz.PDF_REDACT_LINE_ART_NONE,
        text=fitz.PDF_REDACT_TEXT_REMOVE,
    )

    font = fitz.Font(fontfile=find_font())
    tw = fitz.TextWriter(page.rect)
    tw.append(fitz.Point(tx0, baseline), text, font=font, fontsize=size)
    tw.write_text(page, color=(0, 0, 0))

    doc.save(args.out, garbage=4, deflate=True)
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
