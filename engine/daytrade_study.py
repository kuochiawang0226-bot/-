"""當沖「大盤停做／減量／可做」機制回測：用過去所有當沖紀錄，看每個判斷條件到底有沒有預測力。

python -m engine.daytrade_study   → 結果寫到 data/daytrade_study.json 與 site/data/daytrade_study.json
每一筆當沖用「前一個交易日收盤後」就知道的資料來判斷（不偷看當天）。
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from statistics import mean

from . import sources as src
from .net import FetchError

ROOT = Path(__file__).resolve().parent.parent
COST = 0.2   # 當沖來回成本（%）：證交稅減半＋手續費折扣後約 0.2%


def realized(r: dict) -> float | None:
    o = r.get("outcome")
    if o == "win":
        return 3.0 - COST
    if o == "loss":
        return -2.0 - COST
    if o in ("小勝", "小負", "small_win", "small_loss") and r.get("dayRet") is not None:
        return r["dayRet"] * 100 - COST
    return None


def stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    w = [x for x in xs if x > 0]
    return {"n": len(xs), "win_rate": round(len(w) / len(xs) * 100, 1), "avg": round(mean(xs), 2),
            "total": round(sum(xs), 1)}


def main():
    recs = json.loads((ROOT / "data/scorecard/daytrade.json").read_text(encoding="utf-8-sig"))
    trades = [(dt.date.fromisoformat(r["basis"]), realized(r)) for r in recs]
    trades = [(d, x) for d, x in trades if x is not None]
    first = min(d for d, _ in trades)
    # 加權指數（官方 FMTQIK，往前多抓 4 個月算均線）
    days = []
    m = dt.date(first.year, first.month, 1) - dt.timedelta(days=125)
    m = dt.date(m.year, m.month, 1)
    while m <= dt.date.today():
        days += src.twse_fmtqik(m)
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    days = sorted({d["date"]: d for d in days if d.get("index")}.values(), key=lambda d: d["date"])
    idx = {d["date"]: i for i, d in enumerate(days)}
    sox = {b["date"]: b["close"] for b in src.yahoo_chart("^SOX", "1y")["bars"] if b["close"]}
    sox_d = sorted(sox)

    feats = {}
    for d in sorted({d for d, _ in trades}):
        prev_i = max((i for dd, i in idx.items() if dd < d), default=None)
        if prev_i is None or prev_i < 55:
            continue
        P = days[prev_i]["date"]
        cl = [x["index"] for x in days[:prev_i + 1]]
        amt = [x["amount"] for x in days[:prev_i + 1]]
        c, ma5, ma20, ma50 = cl[-1], mean(cl[-5:]), mean(cl[-20:]), mean(cl[-50:])
        ma5_prev = mean(cl[-6:-1])
        f = {"P": P.isoformat(), "close": c, "below50": c < ma50, "below20": c < ma20, "below5": c < ma5,
             "ma5_up": ma5 > ma5_prev, "pct": (cl[-1] / cl[-2] - 1) * 100,
             "panic": (cl[-1] / cl[-2] - 1) * 100 < -3,
             "vol_ratio": amt[-1] / mean(amt[-20:]),
             "range20": (max(cl[-20:]) / min(cl[-20:]) - 1) * 100}
        try:
            oi = src.taifex_foreign_oi(P)["外資"]["oi_net"]
            P5 = days[prev_i - 5]["date"]
            oi5 = src.taifex_foreign_oi(P5)["外資"]["oi_net"]
            f.update(oi=oi, oi_chg5=oi - oi5)
        except (FetchError, KeyError):
            f.update(oi=None, oi_chg5=None)
        f.update(down_up=None, down_gt_up=None)   # 漲跌家數歷史要逐日打證交所、會被限速，回測先不納入
        sd = [x for x in sox_d if x <= P][-4:]
        f["sox_down3"] = len(sd) == 4 and all(sox[sd[i + 1]] < sox[sd[i]] for i in range(3))
        feats[d] = f
        print(d, flush=True, end=" ")
        print({k: (round(v, 2) if isinstance(v, float) else v) for k, v in f.items()})

    def verdict_old(f):
        veto = (f["below50"] or (f["below20"] and (f["down_up"] or 0) >= 2) or (f["oi"] is not None and f["oi"] <= -60000)
                or f["panic"] or f["sox_down3"])
        return "red" if veto else "yellow" if f["down_gt_up"] else "green"

    rows = [(d, x, feats[d]) for d, x in trades if d in feats]
    conds = {
        "加權 < 50MA（季線）": lambda f: f["below50"],
        "加權 < 20MA（月線）": lambda f: f["below20"],
        "加權 < 5MA": lambda f: f["below5"],
        "5MA 下彎": lambda f: not f["ma5_up"],
        "外資期貨淨空 ≥ 6 萬口": lambda f: f["oi"] is not None and f["oi"] <= -60000,
        "外資期貨空單 5 日增加 ≥ 1 萬口": lambda f: f["oi_chg5"] is not None and f["oi_chg5"] <= -10000,
        "前一天跌 ≥ 1.5%": lambda f: f["pct"] <= -1.5,
        "前一天漲 ≥ 1.5%": lambda f: f["pct"] >= 1.5,
        "恐慌日次日（前一天跌 ≥ 3%）": lambda f: f["panic"],
        "前一天量 < 20 日均量 0.8 倍": lambda f: f["vol_ratio"] < 0.8,
        "費半連 3 日跌": lambda f: f["sox_down3"],
    }
    out_c = []
    for name, fn in conds.items():
        on = [x for d, x, f in rows if fn(f)]
        off = [x for d, x, f in rows if not fn(f)]
        out_c.append({"name": name, "on": stats(on), "off": stats(off)})
    by_v = {}
    for d, x, f in rows:
        by_v.setdefault(verdict_old(f), []).append(x)
    res = {"generated": dt.date.today().isoformat(), "cost_pct": COST, "n": len(rows),
           "period": [min(d for d, _, _ in rows).isoformat(), max(d for d, _, _ in rows).isoformat()],
           "all": stats([x for _, x, _ in rows]), "old_verdict": {k: stats(v) for k, v in by_v.items()},
           "conditions": out_c, "days": {d.isoformat(): {k: v for k, v in f.items() if not isinstance(v, float) or True}
                                          for d, f in feats.items()}}
    for p in (ROOT / "data/daytrade_study.json", ROOT / "site/data/daytrade_study.json"):
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("全部：", res["all"])
    print("舊判斷：", res["old_verdict"])
    for c in out_c:
        print(f"{c['name']:<22} 成立 {c['on']}  不成立 {c['off']}")


if __name__ == "__main__":
    main()
