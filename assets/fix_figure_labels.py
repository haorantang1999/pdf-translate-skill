#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_figure_labels.py —— 修复图内旋转标签被重排成"逐字竖排"的缺陷
================================================================

现象
----
论文图里常见的竖排边注（Model Architecture / Attention Mask / Query / Inference /
Training / Classifier …）在翻译后会变成一条条**单字竖着排**的字符条——
因为版面重排把旋转文字当成普通横排文本处理了。

修法
----
图内元素本身没有被移动，所以最稳的修法不是"重新排版"，而是
**从源 PDF 把这块区域原样栅格化贴回译文页**（300dpi 位图）：

  1. 在源 PDF 里找出所有**旋转文字**（写入方向不是水平的 span）；
  2. 在译文页的同一位置找出被拆散的乱码块（其字符集合是该标签字符集合的子集）；
  3. **先 redact 真正擦除**乱码字形（只叠图不擦字的话，底下的原 glyph 依然
     可复制、可被 get_text() 提取出来）；
  4. 再把源 PDF 对应区域贴回。

注意：redact 与写新内容必须分两阶段 —— apply_redactions 会把落在擦除矩形内的
内容一并删掉，同一趟循环里先贴图再 apply 会把新贴的内容也删没。

用法
----
    python assets/fix_figure_labels.py <source.pdf> <target.pdf> <out.pdf> [--dual] [--apply]

    --list   只列出源文件里的旋转标签，不动文件（默认行为）
    --apply  真正修补
    --dual   译文是左右对照版（目标页需要 +一个页宽的横向偏移）
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter

try:
    import fitz
except ImportError:
    sys.exit("需要 PyMuPDF：python -m pip install pymupdf")

PAD = 4.0
# 只处理"像标签"的旋转文字：纯字母/空格、长度 >= 3。
# 这样可以排除公式里的旋转符号（t / wt / > / Δ / ...）和页边的 arXiv 印章
# （含数字与标点），避免误贴。
LABEL_LIKE = re.compile(r"^[A-Za-z][A-Za-z \-]*$")
MIN_LABEL_LEN = 3
# 同一标签可能由多行旋转文字组成（"Model" + "Architecture"），按 y 连续性合并
MERGE_Y_GAP = 8.0
MERGE_X_TOL = 3.0


def norm(s: str) -> str:
    return "".join(s.split())


def rotated_spans(doc):
    """找出源文件里所有旋转（非水平）书写的**标签**。

    返回 [(页码, bbox, 标签文本)]，相邻多行已合并成一个标签。
    """
    per_page: dict[int, list] = {}
    for pno in range(doc.page_count):
        page = doc[pno]
        for blk in page.get_text("dict")["blocks"]:
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                d = ln.get("dir", (1.0, 0.0))
                if abs(d[0] - 1.0) <= 0.01 and abs(d[1]) <= 0.01:
                    continue  # 水平文字，不管
                txt = "".join(sp["text"] for sp in ln.get("spans", [])).strip()
                if not txt:
                    continue
                # 先按行过滤掉"不像标签"的旋转文字（公式符号 t / wt / > / Δ / ...、
                # 含数字的 arXiv 印章）。必须在**分组之前**过滤，否则这些杂行会
                # 混进标签组，把整组一起丢掉。
                if len(txt) < MIN_LABEL_LEN or not LABEL_LIKE.match(txt):
                    continue
                per_page.setdefault(pno + 1, []).append((fitz.Rect(ln["bbox"]), txt))

    out = []
    for pno, items in per_page.items():
        items.sort(key=lambda it: it[0].y0)
        group: list = []
        for rect, txt in items:
            if group and _mergeable(group, rect):
                group.append((rect, txt))
                continue
            if group:
                out.append(_emit(pno, group))
            group = [(rect, txt)]
        if group:
            out.append(_emit(pno, group))
    return out


def _union(group) -> fitz.Rect:
    r = fitz.Rect(group[0][0])
    for x, _ in group[1:]:
        r |= x
    return r


def _mergeable(group, rect) -> bool:
    """判断新的旋转行是否属于同一个标签。

    一个标签可能由多行旋转文字组成（"Reward" / "Model" 是两列斜邻的框，
    "Model" / "Architecture" 也是），这些框未必在任一轴上完全对齐。
    所以用"外扩 MERGE_Y_GAP 后相交"来判定，比按轴对齐猜方向稳健得多。
    """
    u = _union(group)
    pad = fitz.Rect(
        u.x0 - MERGE_Y_GAP, u.y0 - MERGE_Y_GAP, u.x1 + MERGE_Y_GAP, u.y1 + MERGE_Y_GAP
    )
    return pad.intersects(rect)


def _emit(pno, group):
    rect = fitz.Rect(group[0][0])
    for r, _ in group[1:]:
        rect |= r
    # 阅读顺序：竖排（高 > 宽）时第一行在左侧，横排时第一行在上方
    if rect.height > rect.width:
        ordered = sorted(group, key=lambda it: it[0].x0)
    else:
        ordered = sorted(group, key=lambda it: it[0].y0)
    text = " ".join(t for _, t in ordered)
    return (pno, rect, text)


def find_garbage(page, rect, label):
    """找出被拆散的竖排块。

    竖排工件的特征是：块的每个字符都来自该标签的字符集合（重排过程还会丢字，
    所以是子集而非等集）。用字符集做判据比"字符数相等"更稳。

    还要排除**完好的旋转标签本身**：它在译文里仍然是旋转的（dir != 水平），
    而被重排坏的工件会被压平成水平的一列单字（dir == 水平）。
    """
    want = Counter(norm(label))
    window = fitz.Rect(rect.x0 - PAD, rect.y0 - PAD, rect.x1 + PAD, rect.y1 + PAD)
    chosen = []
    for blk in page.get_text("dict")["blocks"]:
        if blk.get("type") != 0:
            continue
        r = fitz.Rect(blk["bbox"])
        if not r.intersects(window):
            continue
        # 注意：get_text("dict") 的 block **没有** "text" 键，必须自己从
        # lines/spans 拼；否则永远取到空串，检测形同虚设。
        t = "".join(
            sp.get("text", "")
            for ln in blk.get("lines", [])
            for sp in ln.get("spans", [])
        ).strip()
        if not t:
            continue
        # 完好的旋转标签 = **单行**且方向为旋转。
        # 被重排坏的工件有两种形态，都要抓：
        #   a) 被压平成水平方向、拆成多行单字（p7 的 Model Architecture）
        #   b) 方向仍是旋转，但被拆成多行（p15 的 Classifier / Reward Model）
        lines = blk.get("lines", [])
        rotated = any(
            abs(ln.get("dir", (1.0, 0.0))[0] - 1.0) > 0.01
            or abs(ln.get("dir", (1.0, 0.0))[1]) > 0.01
            for ln in lines
        )
        if len(lines) == 1 and rotated:
            continue  # 完好的单行旋转标签
        c = Counter(norm(t))
        if not c or (c - want):
            continue
        chosen.append((r, t))
    return chosen


def main() -> int:
    ap = argparse.ArgumentParser(description="修复图内旋转标签")
    ap.add_argument("source")
    ap.add_argument("target")
    ap.add_argument("out")
    ap.add_argument("--dual", action="store_true", help="译文是左右对照版")
    ap.add_argument("--list", action="store_true", help="只列出旋转标签与工件（默认行为）")
    ap.add_argument("--apply", action="store_true", help="真正修补")
    args = ap.parse_args()

    src = fitz.open(args.source)
    tgt = fitz.open(args.target)
    x_off = (tgt[0].rect.width / 2) if args.dual else 0.0

    labels = rotated_spans(src)
    print(f"源文件里的旋转文字 span: {len(labels)}")
    if not labels:
        print("没有旋转文字，无需处理。")
        tgt.save(args.out, garbage=4, deflate=True)
        return 0

    plan = []
    for pno, rect, text in labels:
        tpage = tgt[pno - 1]
        shifted = fitz.Rect(rect.x0 + x_off, rect.y0, rect.x1 + x_off, rect.y1)
        found = find_garbage(tpage, shifted, text)
        if not found:
            print(f"p{pno:<3} {text[:28]!r:<32} -> 无竖排工件（本来就是好的）")
            continue
        garbage = fitz.Rect(found[0][0])
        for r, _ in found[1:]:
            garbage |= r
        stamp = garbage | shifted
        plan.append((pno, text, stamp, found))
        print(f"p{pno:<3} {text[:28]!r:<32} -> 竖排工件 {len(found)} 块，"
              f"贴回区域=({stamp.x0:.1f},{stamp.y0:.1f},{stamp.x1:.1f},{stamp.y1:.1f})")

    if not args.apply:
        print("\nDRY RUN -- 加 --apply 才会写文件。")
        return 0

    # 阶段 1：先 redact 真正擦除乱码字形
    by_page: dict[int, list] = {}
    for pno, _text, _stamp, found in plan:
        for r, _ in found:
            by_page.setdefault(pno, []).append(r)
    for pno, rects in by_page.items():
        page = tgt[pno - 1]
        for r in rects:
            page.add_redact_annot(r)
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            text=fitz.PDF_REDACT_TEXT_REMOVE,
        )
        print(f"redacted {len(rects)} blocks on p{pno}")

    # 阶段 2：把源 PDF 对应区域原样贴回（贴完不要再 apply_redactions！）
    for pno, _text, stamp, _found in plan:
        src_rect = fitz.Rect(stamp.x0 - x_off, stamp.y0, stamp.x1 - x_off, stamp.y1)
        spix = src[pno - 1].get_pixmap(dpi=300, clip=src_rect)
        tgt[pno - 1].insert_image(stamp, pixmap=spix)

    # PyMuPDF 1.25+ 的参数是 garbage=
    tgt.save(args.out, garbage=4, deflate=True)
    print("\nwrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
