#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
audit_cache.py —— 翻译缓存审计与修复
=====================================

为什么需要它
------------
pdf2zh 把每个文本块的译文存进 SQLite 缓存（`~/.cache/pdf2zh/cache.v1.db`），
下次翻译同内容直接命中、不再调用模型。这带来两个坑：

**坑 1：缓存键不含 prompt（上游 bug，已由 patches/repair_env.py 修补）**
    没打补丁时，缓存键用的是**默认** prompt —— 换了术语表重跑，输出纹丝不动，
    静默复用旧译文。修复后，缓存键才真正区分不同术语表。

**坑 2：LLM 偶发把整块内容吞掉**
    babeldoc 会把整个参考文献列表合并成一个带 {{vN}} 占位符的**大段落**送进模型，
    模型偶尔会吞掉其中一条（少一个条目、或整段返回空）。
    这种损坏会**静默进入缓存**，之后每次重跑都复用这份坏译文。
    推理型模型（如 MiniMax-M3.1-Flash）还可能返回 `reasoning_content` 而
    `content` 为空，或字面量返回 "(empty)"。

本脚本做两件事
--------------
  * **审计**（默认）：扫描全部缓存条目，标出退化输出 / 丢失 token /
    占位符序列错位的行；
  * **修复**（--repair ROW_ID）：把该行按 {{vN}} 拆成单条分别翻译，
    逐条校验 arXiv ID / [n] 标签 / 小数 token，按
    「术语 prompt → 简化 prompt → 原文回退」三级降级，
    最后重组并**写回缓存**，供 pdf2zh 重跑时命中。

用法
----
    python assets/audit_cache.py                        # 审计全部
    python assets/audit_cache.py --repair 990            # 修复第 990 行
    python assets/audit_cache.py --db D:/x/cache.v1.db   # 指定缓存库

安全：API key 只从本 skill 目录的 .env 读取，**永不打印、永不写入任何输出文件**。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ARXIV = re.compile(r"arXiv[:\s]*(\d{4}\.\d{4,5})")
LABEL = re.compile(r"\[(\d{1,3})\]")
NUM = re.compile(r"\d+\.\d{2,5}")
MARK = re.compile(r"(\{\{v\d+\}\})")
CJK = re.compile(r"[\u4e00-\u9fff]")

DEGENERATE = {"", "(empty)", "empty", "none", "null", "无", "空", "（空）", "n/a"}

PLAIN_PROMPT = (
    "You are a professional machine-translation engine. Only Output the translated text, "
    "do not include any other text.\n\n"
    "Translate the following markdown source text to zh. Keep the formula notation {v*} "
    "unchanged. Output translation directly without any additional text.\n\n"
    "Source Text: \n\n$text"
)

DEFAULT_DB = Path.home() / ".cache" / "pdf2zh" / "cache.v1.db"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def tokens(s: str) -> set[str]:
    """需要原样保留的关键 token：arXiv ID、[n] 引用标记、小数。"""
    out = set(ARXIV.findall(s))
    out |= set(LABEL.findall(s))
    out |= set(NUM.findall(s))
    return out


def placeholder_seq(s: str) -> list[str]:
    return re.findall(r"\{\{v\d+\}\}", s)


def read_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def call_llm(base_url: str, api_key: str, model: str, prompt: str) -> tuple[str, str]:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
    }).encode()
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + api_key,
        },
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read())
    ch = d["choices"][0]
    # 推理型模型会把正文放在 content，部分把内容放在 reasoning_content
    content = (ch["message"].get("content") or "").strip()
    if not content:
        content = (ch["message"].get("reasoning_content") or "").strip()
    return content, str(ch.get("finish_reason"))


# ---------------------------------------------------------------------------
# 审计
# ---------------------------------------------------------------------------

def audit(db: Path) -> int:
    """审计全部缓存条目。

    判据（阈值用真实缓存数据校准过：中文译文长度约为英文的 0.17~0.44，
    所以**长度比不能当主判据**，主判据是"关键 token 是否丢失"）：

      1. 退化输出      —— 空 / "(empty)" / "none" 等
      2. 丢失关键 token —— arXiv ID、[n] 引用标记、小数（最强信号）
      3. 占位符序列错位 —— {{vN}} 数量或顺序与原文不一致
      4. 未翻译        —— 长块译文的 CJK 字符占比 < 5%（说明根本没翻）
      5. 疑似截断      —— 长块译文长度 < 原文的 15%（弱信号，仅告警）
    """
    con = sqlite3.connect(db)
    cur = con.cursor()
    cur.execute("SELECT id, original_text, translation FROM _translationcache")
    rows = cur.fetchall()
    bad = []
    for rid, orig, trans in rows:
        orig = orig or ""
        trans = trans or ""
        reasons = []
        if trans.strip().lower() in DEGENERATE:
            reasons.append("degenerate-output")
        else:
            lost = sorted(t for t in tokens(orig) if t not in trans)
            if lost:
                reasons.append(f"lost-token:{lost[:4]}")
            po, pt = placeholder_seq(orig), placeholder_seq(trans)
            if po and po != pt:
                reasons.append(f"placeholder-mismatch({len(po)}->{len(pt)})")
            if len(orig.strip()) >= 80:
                cn = len(CJK.findall(trans))
                if trans.strip() and cn / len(trans.strip()) < 0.05:
                    reasons.append("not-translated(无中文)")
                elif trans.strip() and len(trans.strip()) < 0.15 * len(orig.strip()):
                    reasons.append("possibly-truncated(疑似截断)")
        if reasons:
            bad.append((rid, reasons, orig[:70], trans[:70]))

    print(f"cache rows = {len(rows)}   suspicious = {len(bad)}")
    for rid, reasons, o, t in bad:
        print(f"\n--- row {rid}  {'; '.join(reasons)}")
        print(f"    orig: {o!r}")
        print(f"    trans: {t!r}")
    if bad:
        print("\n提示：修复请用  --repair <row_id>")
    return len(bad)


# ---------------------------------------------------------------------------
# 修复
# ---------------------------------------------------------------------------

def valid(chunk: str, out: str) -> bool:
    s = (out or "").strip()
    if s.lower() in DEGENERATE:
        return False
    if len(s) < 0.35 * len(chunk.strip()):
        return False
    return all(t in s for t in tokens(chunk))


def translate_chunk(chunk: str, prompt_tpl: str, cfg: dict) -> tuple[str, bool]:
    """三级降级翻译单条：术语 prompt -> 简化 prompt -> 原文回退。绝不丢内容。"""
    from string import Template

    missing: list[str] = []
    for tpl in (prompt_tpl, PLAIN_PROMPT):
        for attempt in range(3):
            prompt = Template(tpl).safe_substitute(
                {"lang_in": "en", "lang_out": "zh", "text": chunk}
            )
            try:
                out, reason = call_llm(cfg["base_url"], cfg["api_key"], cfg["model"], prompt)
            except Exception as e:  # noqa: BLE001
                print(f"      API error {type(e).__name__}, retrying")
                time.sleep(1.5 * (attempt + 1))
                continue
            if not out:
                print(f"      empty completion (finish_reason={reason}), retrying")
                time.sleep(1.0 * (attempt + 1))
                continue
            out = re.sub(r"^\s*(译文|翻译结果)\s*[:：]\s*", "", out).strip()
            if valid(chunk, out):
                return out, True
            missing = [t for t in tokens(chunk) if t not in out] or ["degenerate/short"]
            print(f"      invalid output ({missing[:4]}), retrying")
            time.sleep(1.0 * (attempt + 1))
    print(f"      FAILED, missing={missing[:4]} -> fallback to source text")
    return chunk, False


def enforce_placeholder_sequence(trans: str, orig: str) -> str:
    """保证译文里的占位符序列与原文完全一致。

    模型有时会回显 {{vN}}，多出来的占位符会让 babeldoc 把文本错配到别的条目。
    """
    expected = placeholder_seq(orig)
    out, idx = [], 0
    for piece in MARK.split(trans):
        if MARK.fullmatch(piece):
            if idx < len(expected) and piece == expected[idx]:
                out.append(piece)
                idx += 1
            # 多余占位符 -> 丢弃
        else:
            out.append(piece)
    if idx < len(expected):
        raise ValueError(f"placeholder sequence broken: matched {idx}/{len(expected)}")
    return "".join(out)


def repair(db: Path, row_id: int, env_path: Path, apply: bool) -> int:
    env = read_env(env_path)
    base_url = env.get("OPENAILIKED_BASE_URL", "")
    api_key = env.get("OPENAILIKED_API_KEY", "")
    model = env.get("OPENAILIKED_MODEL", "")
    if not (base_url and api_key and model):
        print(f"需要在 {env_path} 里配置 OPENAILIKED_BASE_URL / OPENAILIKED_API_KEY / "
              f"OPENAILIKED_MODEL（或用 --env 指定）")
        return 2

    con = sqlite3.connect(db)
    cur = con.cursor()
    cur.execute(
        "SELECT id, original_text, translation, translate_engine_params"
        " FROM _translationcache WHERE id=?",
        (row_id,),
    )
    row = cur.fetchone()
    if not row:
        print(f"cache row {row_id} 不存在")
        return 2
    rid, orig, trans, params = row
    try:
        prompt_tpl = json.loads(params)["prompt"][0]["content"]
    except Exception:  # noqa: BLE001
        prompt_tpl = PLAIN_PROMPT
    cfg = {"base_url": base_url, "api_key": api_key, "model": model}

    parts = MARK.split(orig)
    entries = []
    i = 1
    while i < len(parts):
        entries.append((parts[i], parts[i + 1] if i + 1 < len(parts) else ""))
        i += 2
    print(f"row {rid}: {len(entries)} entries")

    from concurrent.futures import ThreadPoolExecutor

    def job(e):
        marker, body = e
        if not body.strip():
            return marker, body, True
        out, ok = translate_chunk(body, prompt_tpl, cfg)
        return marker, out, ok

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(job, entries))

    new_parts, failed = [], []
    for idx, (marker, body, ok) in enumerate(results, 1):
        new_parts += [marker, body]
        if not ok:
            failed.append(idx)
    new_trans = "".join(new_parts)

    try:
        new_trans = enforce_placeholder_sequence(new_trans, orig)
    except ValueError as e:
        print("ERROR:", e)
        return 1

    lost = [t for t in tokens(orig) if t not in new_trans]
    print(f"rebuilt len={len(new_trans)} (was {len(trans)})")
    print(f"placeholders: orig={len(placeholder_seq(orig))} new={len(placeholder_seq(new_trans))}")
    print(f"entries falling back to English source: {failed or 'none'}")
    if lost:
        print("STILL MISSING:", lost)
        return 1
    print("all tokens preserved OK")

    if apply:
        cur.execute("UPDATE _translationcache SET translation=? WHERE id=?", (new_trans, rid))
        con.commit()
        print(f"cache row {rid} updated")
    else:
        print("DRY RUN -- use --apply to write")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="翻译缓存审计与修复")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="缓存库路径")
    ap.add_argument("--repair", type=int, default=None, metavar="ROW_ID", help="修复指定行")
    ap.add_argument("--apply", action="store_true", help="真的写回缓存（默认 dry run）")
    ap.add_argument("--env", default=None, help="存放服务配置与 key 的 .env 路径")
    args = ap.parse_args()

    db = Path(args.db).expanduser()
    if not db.exists():
        print(f"缓存库不存在: {db}")
        return 2

    if args.repair is not None:
        env_path = Path(args.env) if args.env else (Path(__file__).resolve().parent.parent / ".env")
        return repair(db, args.repair, env_path, args.apply)

    n = audit(db)
    return 0 if n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
