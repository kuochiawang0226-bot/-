"""綜合評分的因子回測：過去一年，每 5 個交易日在全市場（上市櫃普通股、20 日均成交額 ≥ 3 億）
算一次各技術因子，看之後 20 個交易日的報酬（扣同日全市場平均＝超額報酬）。

python -m engine.factor_study   → data/factor_study.json、site/data/factor_study.json
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from statistics import mean

from . import sources as src
from .net import FetchError
from .strategy import is_stock

ROOT = Path(__file__).resolve().parent.parent
H = 20   # 持有天數


def rsi(c, n=14):
    g = [max(c[i] - c[i - 1], 0) for i in range(len(c) - n, len(c))]
    l = [max(c[i - 1] - c[i], 0) for i in range(len(c) - n, len(c))]
    ag, al = sum(g) / n, sum(l) / n
    return 100 if al == 0 else 100 - 100 / (1 + ag / al)


def spearman(xs, ys):
    def rank(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0] * len(v)
        for k, i in enumerate(o):
            r[i] = k
        return r
    rx, ry = rank(xs), rank(ys)
    n = len(xs)
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else 0


def tech_score_new(x: dict, atr_pct_rank: float) -> float:
    """與 strategy.composite_scores 新版技術部分一致（趨勢 20＋RS 10＋近高點 10＋低波動與不追高 20）。"""
    trend = 4 * x["above20"] + 4 * x["above60"] + 4 * x["ma20_gt_60"] + 4 * x["ma60_up"] + 4 * x["above120"]
    rs = 10 * x["rs_pct"]
    nh = 10 if x["near_hi"] >= 0.95 else 6 if x["near_hi"] >= 0.85 else 3 if x["near_hi"] >= 0.75 else 0
    vol = 12 * (1 - atr_pct_rank)
    b = x["bias20"]
    ext = (8 if -0.05 <= b <= 0.10 else 3 if b <= 0.15 else -8) - (4 if x["rsi"] > 80 else 0)
    return trend + rs + nh + vol + ext


def main():
    table = json.loads((ROOT / "site/data/stocks.json").read_text(encoding="utf-8"))
    uni = [(r["c"], r["m"]) for r in table if r["m"] in ("市", "櫃") and not r.get("e") and is_stock(r["c"])]
    series = {}
    for code, m in uni:
        try:
            b = src.yahoo_chart(f"{code}.TW" if m == "市" else f"{code}.TWO", "1y")["bars"]
        except FetchError:
            continue
        b = [x for x in b if x["close"] and x["high"] and x["low"] and x["volume"] is not None]
        if len(b) >= 150:
            series[code] = b
    dates = sorted({x["date"] for b in series.values() for x in b})
    eval_dates = dates[130:len(dates) - H:5]
    rows = []
    for d in eval_dates:
        day = []
        for code, b in series.items():
            idx = next((i for i in range(len(b) - 1, -1, -1) if b[i]["date"] <= d), None)
            if idx is None or idx < 130 or idx + H >= len(b) or b[idx]["date"] != d:
                continue
            c = [x["close"] for x in b[:idx + 1]]
            amt20 = mean(x["close"] * x["volume"] for x in b[idx - 19:idx + 1])
            if amt20 < 3e8:
                continue
            ma = lambda n, off=0: mean(c[len(c) - n - off:len(c) - off])
            close = c[-1]
            ma5, ma20, ma60, ma120 = ma(5), ma(20), ma(60), ma(120)
            tr = [max(b[i]["high"], b[i - 1]["close"]) - min(b[i]["low"], b[i - 1]["close"]) for i in range(idx - 13, idx + 1)]
            hi120 = max(x["high"] for x in b[idx - 119:idx + 1])
            vol20 = mean(x["volume"] for x in b[idx - 19:idx + 1])
            day.append({
                "code": code, "fwd": (b[idx + H]["close"] / close - 1) * 100,
                "above20": close > ma20, "above60": close > ma60, "ma20_gt_60": ma20 > ma60,
                "ma60_up": ma60 > ma(60, 10), "above120": close > ma120,
                "ret60": close / c[-61] - 1, "ret20": close / c[-21] - 1, "ret5": close / c[-6] - 1,
                "rsi": rsi(c), "atr_pct": mean(tr) / close, "bias20": close / ma20 - 1,
                "near_hi": close / hi120, "vol_ratio": b[idx]["volume"] / vol20 if vol20 else 1,
                "breakout20": close >= max(x["close"] for x in b[idx - 20:idx]),
            })
        if len(day) < 100:
            continue
        avg = mean(x["fwd"] for x in day)
        for x in day:
            x["ex"] = x["fwd"] - avg
            x["date"] = d
        # 現行綜合評分的技術部分（趨勢 30＋RS 20＋風險 10）
        r60 = sorted(x["ret60"] for x in day)
        for x in day:
            pr = sum(1 for v in r60 if v < x["ret60"]) / len(r60)
            x["rs_pct"] = pr
            trend = 6 * x["above20"] + 6 * x["above60"] + 6 * x["ma20_gt_60"] + 6 * x["ma60_up"] + 6 * x["above120"]
            rs = 20 * pr - (5 if x["rsi"] > 80 else 0)
            risk = (5 if x["atr_pct"] < 0.03 else 3 if x["atr_pct"] < 0.05 else 0) + \
                   (5 if -0.03 <= x["bias20"] <= 0.10 else 2 if x["bias20"] <= 0.15 else 0)
            x["score_now"] = trend + rs + risk
        atrs = sorted(x["atr_pct"] for x in day)
        for x in day:
            x["score_new"] = tech_score_new(x, sum(1 for v in atrs if v < x["atr_pct"]) / len(atrs))
        rows += day
        print(d, len(day), flush=True)

    def binary(name, fn):
        on = [x["ex"] for x in rows if fn(x)]
        off = [x["ex"] for x in rows if not fn(x)]
        return {"name": name, "n_on": len(on), "on": round(mean(on), 2) if on else None, "off": round(mean(off), 2) if off else None,
                "win_on": round(sum(1 for v in on if v > 0) / len(on) * 100, 1) if on else None}

    def quint(name, key):
        by_d = {}
        for x in rows:
            by_d.setdefault(x["date"], []).append(x)
        qs = [[] for _ in range(5)]
        ics = []
        for d, xs in by_d.items():
            xs = sorted(xs, key=lambda x: x[key])
            for i, x in enumerate(xs):
                qs[min(4, i * 5 // len(xs))].append(x["ex"])
            ics.append(spearman([x[key] for x in xs], [x["ex"] for x in xs]))
        return {"name": name, "q": [round(mean(q), 2) for q in qs], "ic": round(mean(ics), 3)}

    res = {"generated": dt.date.today().isoformat(), "hold_days": H, "n": len(rows), "dates": len({x["date"] for x in rows}),
           "period": [str(min(x["date"] for x in rows)), str(max(x["date"] for x in rows))],
           "binary": [binary("站上月線", lambda x: x["above20"]), binary("站上季線", lambda x: x["above60"]),
                      binary("月線在季線上", lambda x: x["ma20_gt_60"]), binary("季線上彎", lambda x: x["ma60_up"]),
                      binary("站上半年線", lambda x: x["above120"]), binary("RSI > 80", lambda x: x["rsi"] > 80),
                      binary("RSI < 30", lambda x: x["rsi"] < 30), binary("帶量突破 20 日高", lambda x: x["breakout20"] and x["vol_ratio"] >= 1.5),
                      binary("乖離月線 > 15%", lambda x: x["bias20"] > 0.15), binary("距半年高點 5% 內", lambda x: x["near_hi"] >= 0.95),
                      binary("ATR 波動 < 3%", lambda x: x["atr_pct"] < 0.03)],
           "quintile": [quint("60 日報酬（RS）", "ret60"), quint("20 日報酬", "ret20"), quint("5 日報酬", "ret5"),
                        quint("RSI", "rsi"), quint("ATR 波動", "atr_pct"), quint("乖離月線", "bias20"),
                        quint("離半年高點距離", "near_hi"), quint("現行評分（技術部分）", "score_now"), quint("新版評分（技術部分）", "score_new")]}
    for p in (ROOT / "data/factor_study.json", ROOT / "site/data/factor_study.json"):
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k in ("n", "dates", "period")}, ensure_ascii=False))
    for b in res["binary"]:
        print(f"{b['name']:<14} 成立 {b['n_on']:>6} 筆 超額 {b['on']:+.2f}%（勝率 {b['win_on']}%）｜不成立 {b['off']:+.2f}%")
    for q in res["quintile"]:
        print(f"{q['name']:<16} 五分位（低→高）{q['q']}  IC {q['ic']}")


if __name__ == "__main__":
    main()
