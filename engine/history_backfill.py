"""研究用歷史資料：每次跑一小段，慢慢補齊，存到 research 分支（不放進網站）。

用途：讓「相對強勢股」等選股規則能用兩年以上的資料重新驗證。
- 三大法人（依日期）：上市先抓 T86，被限流就改抓外資 TWT38U＋投信 TWT44U＋自營商 TWT43U 加總；上櫃抓 dailyTrade。
- 全部上市櫃普通股的日 K：Yahoo 5 年，一次一批。
被限流或時間用完就停，下次排程再接著抓。已抓過的日期不會重抓。

輸出（RESEARCH_DIR，預設 research/）：
  inst/tw/YYYY-MM-DD.json、inst/tp/YYYY-MM-DD.json：{代號: [三大法人合計, 投信, 外資]}（股）
  bars/代號.json：[[日期, 開, 高, 低, 收, 量(股)], ...]
  progress.json：進度摘要
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

import requests

from .sources import yahoo_chart
from .net import FetchError

OUT = Path(os.environ.get("RESEARCH_DIR", "research"))
FROM = os.environ.get("HIST_FROM", "2024-06-01")
BUDGET = int(os.environ.get("HIST_SECONDS", "1200"))
BAR_BATCH = int(os.environ.get("HIST_BAR_BATCH", "400"))
UA = {"User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW"}
T0 = time.time()
S = requests.Session()
CODE = re.compile(r"[0-9A-Z]{4,6}")


def left() -> float:
    return BUDGET - (time.time() - T0)


def num(x) -> float:
    s = str(x).replace(",", "").strip()
    try:
        return float(s) if s not in ("", "--", "-") else 0.0
    except ValueError:
        return 0.0


class Throttled(Exception):
    pass


def fetch(url: str) -> dict:
    r = S.get(url, headers=UA, timeout=40, allow_redirects=False)
    if r.status_code in (301, 302, 307, 308, 403, 429, 503):
        raise Throttled(f"HTTP {r.status_code}")
    r.raise_for_status()
    return r.json()


def code_of(row: list) -> str | None:
    for x in row[:2]:
        x = str(x).strip()
        if CODE.fullmatch(x):
            return x
    return None


def twse_day(d: dt.date) -> dict | None:
    """上市三大法人。回傳 None＝當天沒資料（休市）；限流丟 Throttled。"""
    ymd = d.strftime("%Y%m%d")
    try:
        j = fetch(f"https://www.twse.com.tw/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999")
        if j.get("stat") != "OK":
            return None
        f = j["fields"]
        i_tot = next((k for k, x in enumerate(f) if "三大法人買賣超" in x), 18)   # 找不到欄名就用已知位置
        i_tr = next((k for k, x in enumerate(f) if "投信買賣超" in x), 10)
        i_fx = next((k for k, x in enumerate(f) if "外陸資買賣超" in x and "不含" in x), 4)
        return {r[0].strip(): [num(r[i_tot]), num(r[i_tr]), num(r[i_fx])] for r in j["data"]}
    except Throttled:
        pass
    # T86 被限流：改抓三份分項報表（各自有額度），加總＝三大法人合計
    parts = []
    for ep in ("TWT38U", "TWT44U", "TWT43U"):
        time.sleep(3)
        j = fetch(f"https://www.twse.com.tw/fund/{ep}?response=json&date={ymd}")
        if j.get("stat") != "OK":
            return None
        parts.append({c: num(r[-1]) for r in j["data"] if (c := code_of(r))})
    fx, tr, dl = parts
    return {c: [fx.get(c, 0) + tr.get(c, 0) + dl.get(c, 0), tr.get(c, 0), fx.get(c, 0)] for c in set(fx) | set(tr) | set(dl)}


def tpex_day(d: dt.date) -> dict | None:
    j = fetch("https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date="
              + quote(d.strftime("%Y/%m/%d")) + "&response=json")
    t = (j.get("tables") or [{}])[0].get("data") or []
    if not t:
        return None
    # 欄位：外資合計 10、投信 13、三大合計 23
    return {r[0].strip(): [num(r[23]), num(r[13]), num(r[10])] for r in t if len(r) >= 24}


def save(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def trading_days() -> list[dt.date]:
    bars = yahoo_chart("^TWII", "5y", cache=False)["bars"]
    today = dt.date.today()
    return sorted({b["date"] for b in bars if b["date"].isoformat() >= FROM and b["date"] < today}, reverse=True)


def backfill_inst(src: str, days: list[dt.date], fn, gap: float, share: float) -> tuple[int, str]:
    """依日期由新到舊補；限流就停。share＝這一段最多用掉剩餘時間的比例。"""
    stop_at = time.time() + left() * share
    n, why = 0, "完成"
    for d in days:
        p = OUT / "inst" / src / f"{d.isoformat()}.json"
        nodata = OUT / "inst" / src / "_nodata.json"
        skip = set(json.loads(nodata.read_text())) if nodata.exists() else set()
        if p.exists() or d.isoformat() in skip:
            continue
        if time.time() > stop_at:
            why = "本次時間用完"
            break
        try:
            out = fn(d)
        except Throttled as e:
            why = f"被限流（{e}），下次再抓"
            break
        except Exception as e:  # noqa: BLE001
            why = f"{d} 失敗：{e}"
            break
        if out is None:
            skip.add(d.isoformat())
            save(nodata, sorted(skip))
        else:
            save(p, out)
            n += 1
        time.sleep(gap)
    return n, why


def backfill_bars() -> tuple[int, int]:
    table = json.loads(Path("site/data/stocks.json").read_text(encoding="utf-8"))
    codes = [(r["c"], r["m"]) for r in table if r.get("m") in ("市", "櫃") and re.fullmatch(r"[1-9]\d{3}", r["c"])]
    start = (dt.date.fromisoformat(FROM) - dt.timedelta(days=400)).isoformat()   # 多留一年算一年高點、均線
    todo = [(c, m) for c, m in codes if not (OUT / "bars" / f"{c}.json").exists()]
    n = 0
    for c, m in todo[:BAR_BATCH]:
        if left() < 30:
            break
        try:
            bars = yahoo_chart(f"{c}.TWO" if m == "櫃" else f"{c}.TW", "5y", cache=False)["bars"]
        except FetchError:
            save(OUT / "bars" / f"{c}.json", [])
            continue
        save(OUT / "bars" / f"{c}.json", [[b["date"].isoformat(), b["open"], b["high"], b["low"], b["close"], b["volume"]]
                                           for b in bars if b["date"].isoformat() >= start])
        n += 1
    return n, len(todo) - n


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    days = trading_days()
    nb, rest = backfill_bars()
    ntp, wtp = backfill_inst("tp", days, tpex_day, 1.5, 0.35)
    ntw, wtw = backfill_inst("tw", days, twse_day, 6, 0.95)
    have = {s: len(list((OUT / "inst" / s).glob("2*.json"))) for s in ("tw", "tp")}
    prog = {"updated": dt.datetime.now().isoformat(timespec="minutes"), "from": FROM, "trading_days": len(days),
            "inst_tw": have["tw"], "inst_tp": have["tp"], "bars": len(list((OUT / "bars").glob("*.json"))), "bars_left": rest,
            "last_run": {"bars": nb, "tp": [ntp, wtp], "tw": [ntw, wtw]}}
    save(OUT / "progress.json", prog)
    print(json.dumps(prog, ensure_ascii=False))


if __name__ == "__main__":
    main()
