#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
qa_check.py —— 译文 PDF 一站式验收
==================================

babeldoc **不会 100% 翻译成功**，交付前必须验一遍。这里把它做成一个能直接跑的
完整检查器，一次覆盖 8 类已知坑：

  1. 页数        源 vs 译文必须一致（整段重排时容易掉页）
  2. 页面尺寸    mono 必须与源逐页一致；dual 应为宽度的 2 倍
  3. 图像数      用 get_image_info()（get_images(full=True) 会漏计内联图 xref=0）
  4. CJK 占比    逐页统计，全图页 / 参考文献页会拉低占比
  5. 数值保真    源文最长的 N 个数值逐个在译文里查（只对译文侧去空白）
  6. 专名保真    模型名 / 机构名不能被吃掉
  7. 漏译块      整块英文残留（摘要漏译是高频坑）
  8. 竖排工件    被重排成"逐字竖排"的图内标签

用法
----
    run.sh --qa <source.pdf> <translated.pdf>
    run.sh --qa <source.pdf> <translated.pdf> --dual
    run.sh --qa source.pdf out.pdf --proper "dLLM,SEDD,LLaDA"
    run.sh --qa source.pdf out.pdf --pages 1-3      # 翻译时用了 -p 1-3

退出码：0 = 通过（可能有需人工确认的项），1 = 有硬性失败项。

注：babeldoc 0.8.2 不再注入可见推广页脚（只在 PDF metadata 的 producer 字段留痕），
因此不再检查水印。
"""

from __future__ import annotations

import argparse
import re
import sys

try:
    import pymupdf as fitz
except ImportError:
    sys.exit("需要 PyMuPDF：uv pip install pymupdf")

CJK = re.compile(r"[\u4e00-\u9fff]")
EN_WORD = re.compile(r"[A-Za-z][A-Za-z\-']{2,}")
NUM = re.compile(r"\d+(?:[.,]\d+)*%?")

DEFAULT_PROPER = [
    "OpenAI", "Google", "BERT", "Mamba",
]


def page_sizes(doc):
    return sorted({(round(p.rect.width, 1), round(p.rect.height, 1)) for p in doc})


def image_count(doc):
    # get_images(full=True) 会漏掉内联图（xref=0），导致误报"图像丢失"
    return sum(len(p.get_image_info()) for p in doc)


def translated_clip(page, dual):
    """dual 页是左右拼版（默认左原文 / 右译文），返回译文那半的裁剪矩形。

    不硬编码左右：`--dual-translate-first` 会把译文放左边，所以按哪半边
    CJK 更多来判断。mono 返回 None。
    """
    if not dual:
        return None
    r = page.rect
    mid = r.x0 + r.width / 2
    left = fitz.Rect(r.x0, r.y0, mid, r.y1)
    right = fitz.Rect(mid, r.y0, r.x1, r.y1)
    cl = len(CJK.findall(page.get_text("text", clip=left)))
    cr = len(CJK.findall(page.get_text("text", clip=right)))
    return right if cr >= cl else left


def _blocks(page, dual):
    clip = translated_clip(page, dual)
    return page.get_text("blocks", clip=clip) if clip is not None else page.get_text("blocks")


def scan_untranslated(doc, threshold=0.35, min_words=12, dual=False):
    """整块英文残留。返回 [(页码, 比例, 文本)]"""
    hits = []
    for pno in range(doc.page_count):
        for b in _blocks(doc[pno], dual):
            t = b[4].strip()
            if len(t) < 40:
                continue
            en = len(EN_WORD.findall(t))
            cn = sum(1 for c in t if CJK.match(c))
            if en >= min_words and cn / (cn + en) < threshold:
                hits.append((pno + 1, cn / (cn + en), t))
    return hits


def scan_vertical(doc, dual=False):
    """逐字竖排工件：块被拆成 >=4 行且多数行只有 1-2 个 CJK 字符。

    只统计含 CJK 的短行 —— 表格里的 ✓/× 勾选列、公式下方 {z} 花括号标签
    每行也只有一两个字符，但都不是中文，否则整张表都会被报成竖排工件。
    """
    hits = []
    for pno in range(doc.page_count):
        for b in _blocks(doc[pno], dual):
            t = b[4].strip()
            if not t:
                continue
            lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
            if len(lines) < 4:
                continue
            short = sum(
                1
                for ln in lines
                if len(ln) <= 2 and any(CJK.match(c) for c in ln)
            )
            if short >= 3 and short / len(lines) >= 0.6:
                hits.append((pno + 1, len(lines), short / len(lines), b[:4]))
    return hits


def parse_pages(spec: str, total: int) -> list[int]:
    """把 "1-3,7" 解析成 0-based 页索引列表，语义与 babeldoc --pages 一致。"""
    idx: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            start = int(a) if a else 1
            end = int(b) if b else total
            idx.extend(range(start - 1, min(end, total)))
        else:
            idx.append(int(part) - 1)
    return [i for i in idx if 0 <= i < total]


def main() -> int:
    ap = argparse.ArgumentParser(description="译文 PDF 一站式验收")
    ap.add_argument("source")
    ap.add_argument("translated")
    ap.add_argument("--dual", action="store_true", help="译文是左右对照版")
    ap.add_argument("--pages", default="", help="翻译时用的 -p 范围，如 1-3,7；只拿这些页和译文比对")
    ap.add_argument("--proper", default="", help="逗号分隔的专名白名单（模型名/机构名）")
    ap.add_argument("--numbers", type=int, default=40, help="抽检多少个最长数值")
    ap.add_argument("--cjk-threshold", type=float, default=0.25, help="逐页 CJK 占比下限")
    args = ap.parse_args()

    src = fitz.open(args.source)
    out = fitz.open(args.translated)

    if args.pages:
        keep = parse_pages(args.pages, src.page_count)
        if not keep:
            sys.exit(f"--pages {args.pages} 在源文件 {src.page_count} 页内没有匹配到任何页")
        src.select(keep)
        print(f"注意：按 --pages {args.pages} 只比对源文件 {len(keep)} 页")

    print("=" * 72)
    print("source     :", args.source)
    print("translated :", args.translated)
    print("=" * 72)

    hard_fail = False
    warn = []

    # 1. 页数
    print(f"[1 pages]      source={src.page_count}  translated={out.page_count}")
    if src.page_count != out.page_count:
        hard_fail = True
        print("             !! MISMATCH")

    # 2. 页面尺寸
    s_sz, o_sz = page_sizes(src), page_sizes(out)
    print(f"[2 page size]  source={s_sz}  translated={o_sz}")
    if args.dual:
        expect = sorted({(round(w * 2, 1), h) for (w, h) in s_sz})
        # 用容差比较代替直接相等：round(w*2,1) 与 round(w,1)*2 之间可能差 0.1pt
        # （如 413.858 -> 827.716 vs round(413.9,1)*2=827.8），会让完全正确的
        # dual 产物被误判成 MISMATCH。改用 0.5pt 容差。
        ok = (len(o_sz) == len(expect)
              and all(abs(a[0] - b[0]) <= 0.5 and abs(a[1] - b[1]) <= 0.5
                      for a in o_sz for b in expect))
        if not ok:
            hard_fail = True
            print(f"             !! dual 应为 {expect} (实际 {o_sz})")
    else:
        if o_sz != s_sz:
            hard_fail = True
            print("             !! MISMATCH")

    # 3. 图像数
    s_img, o_img = image_count(src), image_count(out)
    base_img = s_img * 2 if args.dual else s_img   # dual 两侧各放一份图
    print(f"[3 images]     source={s_img}  translated={o_img}  (delta={o_img - base_img:+d})")
    if o_img < base_img:
        hard_fail = True
        print("             !! 图像减少，图表可能丢失")
    elif o_img > base_img:
        warn.append(f"图像 +{o_img - base_img}（通常是回填图内标签的位图，确认即可）")

    # 4. CJK 占比（逐页；dual 只看译文那半）
    ratios = []
    for p in out:
        clip = translated_clip(p, args.dual)
        t = p.get_text("text", clip=clip) if clip is not None else p.get_text("text")
        cn = len(CJK.findall(t))
        en = len(EN_WORD.findall(t))
        ratios.append(cn / max(1, cn + en))
    low = [(i + 1, round(r, 3)) for i, r in enumerate(ratios) if r < args.cjk_threshold]
    print(f"[4 language]   全文 CJK ratio={sum(ratios)/max(1,len(ratios)):.3f}  "
          f"低于 {args.cjk_threshold} 的页: {low or 'none'}")
    if low:
        warn.append(f"{len(low)} 页 CJK 占比偏低（多为全图页 / 参考文献页，人工确认）")

    # 5. 数值保真
    src_text = "".join(src[p].get_text() for p in range(src.page_count))
    out_text = "".join(
        (
            out[p].get_text("text", clip=translated_clip(out[p], args.dual))
            if args.dual
            else out[p].get_text()
        )
        for p in range(out.page_count)
    )
    out_flat = re.sub(r"\s+", "", out_text)   # 只对译文侧去空白：源侧去空白会把相邻年份并成一个数
    nums = sorted({n for n in NUM.findall(src_text) if len(n) > 1}, key=len, reverse=True)
    top = nums[: args.numbers]
    missing = [n for n in top if n not in out_flat]
    print(f"[5 numbers]    {len(top)-len(missing)}/{len(top)} 最长源数值原样保留")
    if missing:
        print(f"              missing: {missing[:12]}")

    # 6. 专名保真
    proper = [p.strip() for p in args.proper.split(",") if p.strip()] or DEFAULT_PROPER
    src_flat = re.sub(r"\s+", "", src_text)
    bad = [p for p in proper if p in src_flat and p not in out_flat]
    print(f"[6 proper]     checked={len(proper)}  missing={bad or 'none'}")
    if bad:
        hard_fail = True

    # 7. 漏译块
    untr = scan_untranslated(out, dual=args.dual)
    print(f"[7 untranslated] suspicious blocks={len(untr)}")
    for pno, ratio, t in untr:
        print(f"              p{pno} ratio={ratio:.2f} {t[:88]!r}")
    if untr:
        warn.append(f"{len(untr)} 个疑似漏译块（图内文本 / 参考文献 / 作者机构属正常保留）")

    # 8. 竖排工件
    vert = scan_vertical(out, dual=args.dual)
    print(f"[8 vertical]    逐字竖排工件={len(vert)}")
    for pno, nl, r, bbox in vert:
        print(f"              p{pno} lines={nl} short_ratio={r:.2f} bbox={tuple(round(v) for v in bbox)}")

    print("=" * 72)
    for w in warn:
        print("WARN :", w)
    if hard_fail:
        print("RESULT: FAILED（存在硬性问题，不要交付）")
        return 1
    print("RESULT: PASS（请逐条确认上面的 WARN）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
