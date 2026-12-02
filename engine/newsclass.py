"""新聞判讀（不用 AI）：官方重大訊息依公告用語分類；媒體新聞用嚴格關鍵字，且一律要價格確認才算數。
同一套規則也寫在 site/index.html（NEWS_RULES），兩邊要一起改。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

RULES = json.loads((Path(__file__).resolve().parent.parent / "site/data/news_rules.json").read_text(encoding="utf-8"))
R = {k: re.compile(v) for k, v in RULES.items()}


def classify(title: str, cat: str) -> dict:
    """回傳 {src: official|media, dir: neg|pos|watch|none}。"""
    t = title or ""
    if cat == "重大訊息":
        if R["off_neg"].search(t):
            return {"src": "official", "dir": "neg"}
        if R["off_pos"].search(t) and not R["off_pos_veto"].search(t):
            return {"src": "official", "dir": "pos"}
        if R["off_watch"].search(t) and not R["off_watch_veto"].search(t):
            return {"src": "official", "dir": "watch"}
        return {"src": "official", "dir": "none"}
    if R["skip"].search(t):
        return {"src": "media", "dir": "none"}
    if R["stk_neg"].search(t):
        return {"src": "media", "dir": "neg"}
    if R["stk_pos"].search(t):
        return {"src": "media", "dir": "pos"}
    return {"src": "media", "dir": "none"}
