"""
Trade setups engine
===================
The rules behind the TRADE SETUPS section of the dashboard, with no screen code in it, so the same
logic runs in the dashboard (cot_dashboard.py) and in the background paper-account worker (alert_worker.py).

Needs: pip install yfinance pandas requests
Not financial advice. Setups are screening signals, not predictions.
"""
import csv
import datetime as dt
import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

import pandas as pd
import requests

try:
    import yfinance as yf
except ImportError:  # the dashboard shows its own message when yfinance is missing
    yf = None

COMMODITIES = [
    ("Gold", "088691", "Metals", "GC=F"), ("Silver", "084691", "Metals", "SI=F"),
    ("Copper", "085692", "Metals", "HG=F"), ("Platinum", "076651", "Metals", "PL=F"),
    ("Palladium", "075651", "Metals", "PA=F"), ("WTI Crude", "067651", "Energy", "CL=F"),
    ("Natural Gas", "023651", "Energy", "NG=F"), ("Heating Oil (ULSD)", "022651", "Energy", "HO=F"),
    ("Gasoline (RBOB)", "111659", "Energy", "RB=F"), ("Corn", "002602", "Agriculture", "ZC=F"),
    ("Soybeans", "005602", "Agriculture", "ZS=F"), ("Soybean Oil", "007601", "Agriculture", "ZL=F"),
    ("Soybean Meal", "026603", "Agriculture", "ZM=F"), ("Wheat (SRW)", "001602", "Agriculture", "ZW=F"),
    ("Wheat (HRW)", "001612", "Agriculture", "KE=F"), ("Sugar", "080732", "Agriculture", "SB=F"),
    ("Cotton", "033661", "Agriculture", "CT=F"), ("Coffee", "083731", "Agriculture", "KC=F"),
    ("Cocoa", "073732", "Agriculture", "CC=F"), ("Live Cattle", "057642", "Agriculture", "LE=F"),
    ("Lean Hogs", "054642", "Agriculture", "HE=F"),
]
FX_CCY = ["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD"]
FX_PAIRS = [("EUR", "USD"), ("GBP", "USD"), ("AUD", "USD"), ("NZD", "USD"), ("USD", "JPY"), ("USD", "CHF"),
            ("USD", "CAD"), ("EUR", "GBP"), ("EUR", "JPY"), ("EUR", "CHF"), ("EUR", "AUD"), ("EUR", "CAD"),
            ("EUR", "NZD"), ("GBP", "JPY"), ("GBP", "CHF"), ("GBP", "AUD"), ("GBP", "CAD"), ("GBP", "NZD"),
            ("AUD", "JPY"), ("AUD", "CHF"), ("AUD", "CAD"), ("AUD", "NZD"), ("CAD", "JPY"), ("CAD", "CHF"),
            ("NZD", "JPY"), ("NZD", "CHF"), ("NZD", "CAD"), ("CHF", "JPY")]
UNIVERSE = (
    [dict(name=n, code=c, sector=s, ticker=t) for n, c, s, t in COMMODITIES]
    + [dict(name=f"{b}/{q}", code=None, sector="FX", ticker=f"{b}{q}=X", base=b, quote=q) for b, q in FX_PAIRS]
    + [dict(name="US Dollar Index (DXY)", code=None, sector="FX", ticker="DX-Y.NYB")]
    + [dict(name=n, code=None, sector="Stocks & bonds", ticker=t) for n, t in
       [("S&P 500", "^GSPC"), ("Nasdaq Composite", "^IXIC"), ("Dow Jones", "^DJI"),
        ("Small caps (IWM)", "IWM"), ("US long Treasuries (TLT)", "TLT")]]
    + [dict(name=n, code=None, sector="Crypto", ticker=t) for n, t in [("Bitcoin", "BTC-USD"), ("Ethereum", "ETH-USD")]]
)
SECTORS = ["Metals", "Energy", "Agriculture", "FX", "Stocks & bonds", "Crypto"]
DEFAULT_PARAMS = dict(need=4, trend=True, reversal=True, completed_only=True, crowd_t=90, cap_t=10,
                      sectors=tuple(SECTORS))

CFTC_URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"
CACHE_DIR = Path("cot_cache")
MM_COLS = ["M_Money_Positions_Long_All", "M_Money_Positions_Short_All"]
DATE_COLS = ["Report_Date_as_YYYY-MM-DD", "As_of_Date_Form_YYYY-MM-DD"]


def _load_year(year: int) -> pd.DataFrame:
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / f"fut_disagg_{year}.zip"
    if year == dt.date.today().year or not path.exists():
        try:
            r = requests.get(CFTC_URL.format(year=year), timeout=60, headers={"User-Agent": "cot-monitor/1.0"})
            r.raise_for_status()
            path.write_bytes(r.content)
        except Exception:
            if not path.exists():
                raise
    with zipfile.ZipFile(path) as z:
        with z.open(z.namelist()[0]) as f:
            df = pd.read_csv(io.TextIOWrapper(f, encoding="latin-1"),
                             dtype={"CFTC_Contract_Market_Code": str}, low_memory=False)
    df.columns = [re.sub(r"_+", "_", c.strip()) for c in df.columns]
    date_col = next((c for c in DATE_COLS if c in df.columns), None)
    if date_col is None:
        raise ValueError("No date column found in CFTC file")
    df = df.rename(columns={date_col: "report_date"})
    return df[["CFTC_Contract_Market_Code", "report_date", "Open_Interest_All"] + MM_COLS]


_COT_CACHE = {"t": 0.0, "v": None}


def get_cot() -> dict:
    """Funds' (managed money) positioning rank over 2 years, and its change over about 2 weeks.
    Used by the background checker; the dashboard passes in its own copy of the same numbers."""
    if _COT_CACHE["v"] is not None and time.time() - _COT_CACHE["t"] < 3600:
        return _COT_CACHE["v"]
    frames = []
    for y in range(dt.date.today().year - 2, dt.date.today().year + 1):
        try:
            frames.append(_load_year(y))
        except Exception:
            continue
    out = {}
    if frames:
        raw = pd.concat(frames, ignore_index=True)
        raw["code"] = raw["CFTC_Contract_Market_Code"].astype(str).str.strip()
        raw["date"] = pd.to_datetime(raw["report_date"])
        for m in UNIVERSE:
            if not m["code"]:
                continue
            s = raw[raw["code"] == m["code"]].drop_duplicates("date").sort_values("date").set_index("date")
            if len(s) < 30:
                continue
            w = pd.DataFrame({"net": s[MM_COLS[0]].astype(float) - s[MM_COLS[1]].astype(float),
                              "oi": s["Open_Interest_All"].astype(float)})
            w["pct"] = 100 * w["net"] / w["oi"].where(w["oi"] > 0)
            w = w.dropna()
            w = w[w.index >= w.index[-1] - pd.Timedelta(days=730)]
            lo, hi = w["pct"].min(), w["pct"].max()
            if len(w) < 20 or hi <= lo:
                continue
            w["rank"] = 100 * (w["pct"] - lo) / (hi - lo)
            i2 = w.index.get_indexer([w.index[-1] - pd.Timedelta(days=14)], method="nearest")[0]
            out[m["name"]] = dict(rank=float(w["rank"].iloc[-1]),
                                  d_rank_2w=float(w["rank"].iloc[-1] - w["rank"].iloc[i2]), date=w.index[-1])
    _COT_CACHE.update(t=time.time(), v=out)
    return out


SIDE = {"long": "BUY", "short": "SELL"}


KIND = {"Trend": "Trend continuation", "Reversal": "Trend reversal"}


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    c = d["Close"]
    d["sma10"], d["sma50"], d["sma200"] = c.rolling(10).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi"] = 100 - 100 / (1 + gain / loss)
    d["hi20"] = d["High"].rolling(20).max().shift(1)     # prior 20 days, excluding today
    d["lo20"] = d["Low"].rolling(20).min().shift(1)
    d["hi3"] = d["High"].rolling(3).max().shift(1)
    d["lo3"] = d["Low"].rolling(3).min().shift(1)
    rng = (d["High"] - d["Low"]).where(d["High"] != d["Low"])
    mfv = (((c - d["Low"]) - (d["High"] - c)) / rng).fillna(0) * d["Volume"]
    vol20 = d["Volume"].rolling(20).sum()
    d["cmf20"] = mfv.rolling(20).sum() / vol20.where(vol20 > 0)
    tr = pd.concat([d["High"] - d["Low"], (d["High"] - c.shift(1)).abs(), (d["Low"] - c.shift(1)).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.rolling(14).mean()
    d["volratio"] = d["Volume"] / d["Volume"].rolling(20).mean().where(d["Volume"].rolling(20).mean() > 0)
    return d


def clean(raw, ticker: str):
    d = raw[ticker][["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
    d.index = pd.DatetimeIndex(d.index).tz_localize(None)
    d["Volume"] = d["Volume"].fillna(0)
    return d


def get_prices(tickers: tuple) -> dict:
    out = {}
    for k in range(0, len(tickers), 30):      # batches keep each request small
        chunk = list(tickers[k:k + 30])
        try:
            raw = yf.download(chunk, period="2y", interval="1d", group_by="ticker", progress=False, auto_adjust=True)
        except Exception:
            continue
        for t in chunk:
            try:
                d = clean(raw, t)
                if len(d) >= 220:
                    out[t] = d
            except Exception:
                continue
    return out


def get_history(ticker: str) -> pd.DataFrame:
    raw = yf.download([ticker], period="5y", interval="1d", group_by="ticker", progress=False, auto_adjust=True)
    return add_indicators(clean(raw, ticker))


def currency_flow(prices: dict) -> dict:
    """5-day currency strength from the 28 pairs: average move of each currency against all the others."""
    moves = {c: [] for c in FX_CCY}
    for b, q in FX_PAIRS:
        d = prices.get(f"{b}{q}=X")
        if d is None or len(d) < 7:
            continue
        ch = float(d["Close"].iloc[-1] / d["Close"].iloc[-6] - 1) * 100
        moves[b].append(ch)
        moves[q].append(-ch)
    return {c: sum(v) / len(v) for c, v in moves.items() if v}


def trend_factors(d: pd.DataFrame, side: str, cot, flow, crowd_t: int, cap_t: int) -> list:
    """List of (text, met True/False/None, required). None = not available for this market."""
    L = side == "long"
    r = d.iloc[-1]
    c = r["Close"]
    span = r["hi20"] - r["lo20"]
    pos = (c - r["lo20"]) / span if span > 0 else None
    has_vol = d["Volume"].tail(20).sum() > 0
    f = [("Trend: price, 50-day and 200-day averages lined up",
          bool((c > r["sma50"] > r["sma200"]) if L else (c < r["sma50"] < r["sma200"])), True),
         ("Price strong in its 20-day range" if L else "Price weak in its 20-day range",
          None if pos is None else bool(pos >= 0.75 if L else pos <= 0.25), False),
         ("Momentum healthy (RSI 50 to 70)" if L else "Momentum healthy (RSI 30 to 50)",
          bool(50 <= r["rsi"] <= 70 if L else 30 <= r["rsi"] <= 50), False)]
    if flow is not None:
        f.append(("Money flowing in (currency strength)" if L else "Money flowing out (currency strength)",
                  bool(flow >= 0.25 if L else flow <= -0.25), False))
    elif has_vol and pd.notna(r["cmf20"]):
        f.append(("Money flowing in (Chaikin Money Flow 20 at or above +0.10)" if L
                  else "Money flowing out (Chaikin Money Flow 20 at or below -0.10)",
                  bool(r["cmf20"] >= 0.10 if L else r["cmf20"] <= -0.10), False))
    else:
        f.append(("Money flow", None, False))
    if cot is not None:
        f.append(("Funds adding longs and not crowded (positioning rank up 3+ pts in 2 weeks, under the crowded line)" if L
                  else "Funds adding shorts and not in capitulation (rank down 3+ pts in 2 weeks, above the capitulation line)",
                  bool(cot["d_rank_2w"] >= 3 and cot["rank"] < crowd_t) if L
                  else bool(cot["d_rank_2w"] <= -3 and cot["rank"] > cap_t), False))
    else:
        f.append(("Big players (no CFTC data for this market)", None, False))
    return f


def reversal_factors(d: pd.DataFrame, side: str, cot, flow, crowd_t: int, cap_t: int) -> list:
    L = side == "long"
    r = d.iloc[-1]
    c = r["Close"]
    rsi = d["rsi"]
    has_vol = d["Volume"].tail(20).sum() > 0
    if cot is not None:
        extreme = bool(cot["rank"] <= cap_t) if L else bool(cot["rank"] >= crowd_t)
        t1 = ("Funds at an extreme: capitulation (positioning rank at or below the capitulation line)" if L
              else "Funds at an extreme: crowded long (positioning rank at or above the crowded line)")
    else:
        extreme = bool(rsi.tail(5).min() <= 30) if L else bool(rsi.tail(5).max() >= 70)
        t1 = "Extreme: RSI at or below 30 in the last 5 days" if L else "Extreme: RSI at or above 70 in the last 5 days"
    turn = bool(c > r["hi3"] and c > r["sma10"]) if L else bool(c < r["lo3"] and c < r["sma10"])
    f = [(t1, extreme, True),
         ("Price turning up: close above the last 3 days' highs and the 10-day average" if L
          else "Price turning down: close below the last 3 days' lows and the 10-day average", turn, True),
         ("Momentum turning up: RSI rising after dipping under 40" if L
          else "Momentum turning down: RSI falling after rising over 60",
          bool(rsi.iloc[-1] > rsi.iloc[-3] and rsi.iloc[-6:-1].min() < 40) if L
          else bool(rsi.iloc[-1] < rsi.iloc[-3] and rsi.iloc[-6:-1].max() > 60), False)]
    if flow is not None:
        f.append(("Currency strength turning in favour" if L else "Currency strength turning against",
                  bool(flow >= 0.10 if L else flow <= -0.10), False))
    elif has_vol and pd.notna(r["cmf20"]) and pd.notna(d["cmf20"].iloc[-6]):
        dc = r["cmf20"] - d["cmf20"].iloc[-6]
        f.append(("Money flow improving (Chaikin Money Flow up 0.05+ in 5 days)" if L
                  else "Money flow worsening (Chaikin Money Flow down 0.05+ in 5 days)",
                  bool(dc >= 0.05 if L else dc <= -0.05), False))
    else:
        f.append(("Money flow", None, False))
    if cot is not None:
        f.append(("Big players starting to buy (funds' rank up 3+ pts in 2 weeks)" if L
                  else "Big players starting to sell (funds' rank down 3+ pts in 2 weeks)",
                  bool(cot["d_rank_2w"] >= 3 if L else cot["d_rank_2w"] <= -3), False))
    else:
        f.append(("Big players (no CFTC data for this market)", None, False))
    return f


def judge(factors: list, need: int):
    """Returns (fires, met, avail, required_ok). Needs 4+ measurable conditions, so thin evidence never qualifies."""
    avail = sum(1 for _, m, _ in factors if m is not None)
    met = sum(1 for _, m, _ in factors if m is True)
    req_ok = all(m is True for _, m, req in factors if req)
    fires = avail >= 4 and req_ok and met >= min(need, avail)
    return fires, met, avail, req_ok


def scan(prices: dict, cot: dict, p: dict) -> tuple:
    """Returns (setups, near_misses). Each is a list of dicts."""
    fx = currency_flow(prices)
    setups, near = [], []
    for m in UNIVERSE:
        raw = prices.get(m["ticker"])
        if raw is None or m["sector"] not in p["sectors"]:
            continue
        if p["completed_only"] and raw.index[-1].date() >= dt.date.today():
            raw = raw.iloc[:-1]
        if len(raw) < 220:
            continue
        d = add_indicators(raw)
        r = d.iloc[-1]
        if pd.isna(r["sma200"]) or pd.isna(r["atr14"]) or pd.isna(r["rsi"]):
            continue
        flow = None
        if m.get("base") and m["base"] in fx and m["quote"] in fx:
            flow = fx[m["base"]] - fx[m["quote"]]
        elif m["name"].startswith("US Dollar Index") and "USD" in fx:
            flow = fx["USD"]
        c_ = cot.get(m["name"])
        for kind, fn, on in (("Trend", trend_factors, p["trend"]), ("Reversal", reversal_factors, p["reversal"])):
            if not on:
                continue
            res = {}
            for side in ("long", "short"):
                fac = fn(d, side, c_, flow, p["crowd_t"], p["cap_t"])
                res[side] = (fac,) + judge(fac, p["need"])
            fl, fs = res["long"][1], res["short"][1]
            for side in ("long", "short"):
                fac, fires, met, avail, req_ok = res[side]
                if fires and not (res["short" if side == "long" else "long"][1]):
                    atr, price = float(r["atr14"]), float(r["Close"])
                    sgn = 1 if side == "long" else -1
                    setups.append(dict(market=m["name"], sector=m["sector"], kind=kind, side=side,
                                       grade="A" if met == avail else "B", met=met, avail=avail,
                                       score=round(100 * met / avail), rr=1.5,
                                       bar=d.index[-1], price=price, stop=price - sgn * 2 * atr,
                                       target=price + sgn * 3 * atr, factors=fac,
                                       key=f"{m['name']}|{kind}|{side}|{d.index[-1]:%Y-%m-%d}"))
                elif req_ok and avail >= 4 and met == min(p["need"], avail) - 1 and not fires:
                    near.append(dict(market=m["name"], sector=m["sector"], kind=kind, side=side, met=met,
                                     avail=avail, missing=[t for t, v, _ in fac if v is False]))
    setups.sort(key=lambda s: (s["grade"], -s["met"] / s["avail"], s["sector"], s["market"]))
    return setups, near


def px(x: float) -> str:
    """Price with sensible decimals and no scientific notation (45,510 / 186.10 / 1.6510 / 0.07120)."""
    a = abs(x)
    return f"{x:,.0f}" if a >= 1000 else f"{x:,.1f}" if a >= 100 else f"{x:,.2f}" if a >= 10 else \
        f"{x:,.4f}" if a >= 0.1 else f"{x:,.5f}"


def fx_themes(setups: list) -> str:
    """FX pairs share currencies, so several setups can be one idea. Names currencies that appear 3+ times."""
    strong, weak = {}, {}
    for s in setups:
        if s["sector"] != "FX" or "/" not in s["market"]:
            continue
        b, q = s["market"].split("/")
        up, down = (b, q) if s["side"] == "long" else (q, b)
        strong.setdefault(up, []).append(s["market"])
        weak.setdefault(down, []).append(s["market"])
    parts = [f"{c} is the weak side in {len(v)} setups ({', '.join(v)})" for c, v in weak.items() if len(v) >= 3]
    parts += [f"{c} is the strong side in {len(v)} setups ({', '.join(v)})" for c, v in strong.items() if len(v) >= 3]
    return "; ".join(parts)


def history_states(d: pd.DataFrame, kind: str):
    c = d["Close"]
    has_vol = d["Volume"].sum() > 0
    if kind == "Trend":
        span = (d["hi20"] - d["lo20"]).where(d["hi20"] > d["lo20"])
        pos = (c - d["lo20"]) / span
        fl = (d["cmf20"] >= 0.10) if has_vol else True
        fs = (d["cmf20"] <= -0.10) if has_vol else True
        lg = (c > d["sma50"]) & (d["sma50"] > d["sma200"]) & (pos >= 0.75) & d["rsi"].between(50, 70) & fl
        sh = (c < d["sma50"]) & (d["sma50"] < d["sma200"]) & (pos <= 0.25) & d["rsi"].between(30, 50) & fs
    else:
        lg = (d["rsi"].rolling(5).min() <= 30) & (c > d["hi3"]) & (c > d["sma10"]) & (d["rsi"] > d["rsi"].shift(2))
        sh = (d["rsi"].rolling(5).max() >= 70) & (c < d["lo3"]) & (c < d["sma10"]) & (d["rsi"] < d["rsi"].shift(2))
    return lg.fillna(False), sh.fillna(False)


def fmt(v, spec: str, unit: str = "") -> str:
    return "n/a" if v is None else format(v, spec) + unit


def backtest(close: pd.Series, state: pd.Series, horizon: int, short: bool) -> dict:
    """Return after each NEW signal (the day the state turns on), held `horizon` days. No costs."""
    entries = state & ~state.shift(1, fill_value=True)
    fwd = (close.shift(-horizon) / close - 1) * (-1 if short else 1)
    r, base = fwd[entries].dropna(), fwd.dropna()
    return dict(n=len(r), mean=float(r.mean() * 100) if len(r) else None,
                hit=float((r > 0).mean() * 100) if len(r) else None,
                base=float(base.mean() * 100) if len(base) else None)


KEY_OUTLOOK = ["S&P 500", "US Dollar Index (DXY)", "Gold", "WTI Crude", "Bitcoin"]


def outlook(d: pd.DataFrame, cot=None, flow=None) -> dict:
    """How many of up to 9 simple indicators lean bullish or bearish for one market (d has indicators added).
    Returns label, counts, and net (-1 all bearish ... +1 all bullish). A reading of conditions, not a prediction."""
    r = d.iloc[-1]
    c = r["Close"]
    close = d["Close"]
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_sig = macd.ewm(span=9, adjust=False).mean()
    span = r["hi20"] - r["lo20"]
    votes, items = [], []

    def add(text, v):
        votes.append(v)
        items.append((text, v))

    add("Price above its 50-day average" if c > r["sma50"] else "Price below its 50-day average", 1 if c > r["sma50"] else -1)
    add("Price above its 200-day average (long-term trend up)" if c > r["sma200"] else "Price below its 200-day average (long-term trend down)",
        1 if c > r["sma200"] else -1)
    add("50-day average above the 200-day" if r["sma50"] > r["sma200"] else "50-day average below the 200-day",
        1 if r["sma50"] > r["sma200"] else -1)
    add("Price above its 10-day average (short-term up)" if c > r["sma10"] else "Price below its 10-day average (short-term down)",
        1 if c > r["sma10"] else -1)
    v = 1 if r["rsi"] > 55 else -1 if r["rsi"] < 45 else 0
    add(f"Momentum (RSI {r['rsi']:.0f}): " + ("strong" if v > 0 else "weak" if v < 0 else "neutral, between 45 and 55"), v)
    v = 1 if macd.iloc[-1] > macd_sig.iloc[-1] else -1
    add("MACD above its signal line (momentum rising)" if v > 0 else "MACD below its signal line (momentum falling)", v)
    if span > 0:
        pos = (c - r["lo20"]) / span
        v = 1 if pos >= 0.6 else -1 if pos <= 0.4 else 0
        add(f"Price in the {'upper' if v > 0 else 'lower' if v < 0 else 'middle'} part of its 20-day range ({pos * 100:.0f}%)", v)
    if flow is not None:
        v = 1 if flow >= 0.25 else -1 if flow <= -0.25 else 0
        add("Currency money flow " + ("positive" if v > 0 else "negative" if v < 0 else "neutral"), v)
    elif d["Volume"].tail(20).sum() > 0 and pd.notna(r["cmf20"]):
        v = 1 if r["cmf20"] >= 0.05 else -1 if r["cmf20"] <= -0.05 else 0
        add("Money flow (volume-weighted) " + ("coming in" if v > 0 else "going out" if v < 0 else "neutral"), v)
    if cot is not None:
        v = 1 if cot["d_rank_2w"] >= 3 else -1 if cot["d_rank_2w"] <= -3 else 0
        add("Big funds " + ("adding to long positions" if v > 0 else "cutting long positions / adding shorts" if v < 0 else "little changed") + " (last 2 weeks)", v)
    bull, bear, total = sum(v > 0 for v in votes), sum(v < 0 for v in votes), len(votes)
    net = (bull - bear) / total
    label = ("Bullish" if net >= 0.5 else "Leaning bullish" if net >= 0.2 else
             "Bearish" if net <= -0.5 else "Leaning bearish" if net <= -0.2 else "Neutral")
    return dict(label=label, bull=bull, bear=bear, total=total, net=net, items=items)


def outlooks(prices: dict, cot: dict, completed_only: bool = True) -> dict:
    """Outlook, last price and 1-day change for every market with enough data. Keyed by market name."""
    fx = currency_flow(prices)
    out = {}
    for m in UNIVERSE:
        raw = prices.get(m["ticker"])
        if raw is None:
            continue
        if completed_only and raw.index[-1].date() >= dt.date.today():
            raw = raw.iloc[:-1]
        if len(raw) < 220:
            continue
        d = add_indicators(raw)
        r = d.iloc[-1]
        if pd.isna(r["sma200"]) or pd.isna(r["rsi"]):
            continue
        flow = None
        if m.get("base") and m["base"] in fx and m["quote"] in fx:
            flow = fx[m["base"]] - fx[m["quote"]]
        elif m["name"].startswith("US Dollar Index") and "USD" in fx:
            flow = fx["USD"]
        o = outlook(d, cot.get(m["name"]), flow)
        o.update(price=float(r["Close"]), chg=float(r["Close"] / d["Close"].iloc[-2] - 1) * 100,
                 sector=m["sector"], name=m["name"])
        out[m["name"]] = o
    return out


# --------------------------------------------------------------------------
# Paper account / live track record.
# Every live setup the background worker sees becomes one simulated trade in track_record.csv.
# Entry = the OPEN of the bar after the signal bar (no peeking). Stop and target are the setup's levels.
# Exit at stop, target, or after MAX_HOLD_BARS bars (at the close). If one bar touches both stop and
# target, the stop is assumed to have hit first. Each trade risks RISK_PER_TRADE of a virtual account.
# No costs, no slippage. A simulation, not real trading.
# --------------------------------------------------------------------------
LEDGER_FILE = Path(os.environ.get("TRACK_RECORD_FILE", "track_record.csv"))
LEDGER_COLS = ["key", "signal_bar", "market", "sector", "kind", "side", "grade", "score", "ref_price", "stop",
               "target", "status", "entry_date", "entry", "exit_date", "exit", "r", "bars"]
START_EQUITY, RISK_PER_TRADE, MAX_HOLD_BARS = 100000.0, 1000.0, 20
ACTIVE, CLOSED = ("pending", "open"), ("stop", "target", "expired")
_TICKER = {m["name"]: m["ticker"] for m in UNIVERSE}


def ledger_load(path=None) -> list:
    try:
        with open(path or LEDGER_FILE, newline="", encoding="utf-8") as f:
            return [{c: (row.get(c) or "") for c in LEDGER_COLS} for row in csv.DictReader(f)]
    except Exception:
        return []


def ledger_save(rows: list, path=None) -> None:
    with open(path or LEDGER_FILE, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_COLS)
        w.writeheader()
        w.writerows(rows)


def _simulate(row: dict, d: pd.DataFrame) -> dict:
    """Plays one trade forward over the daily bars after its signal bar. Stateless: same data, same result."""
    sgn = 1 if row["side"] == "long" else -1
    stop, target, ref = float(row["stop"]), float(row["target"]), float(row["ref_price"])
    risk = abs(ref - stop)
    out = dict(status="pending", entry_date="", entry="", exit_date="", exit="", r="", bars="")
    idx = d.index.tz_localize(None) if getattr(d.index, "tz", None) is not None else d.index
    after = d[idx > pd.Timestamp(row["signal_bar"])]
    if after.empty or risk <= 0:
        return out
    entry, n = None, 0
    for ts, b in after.iterrows():
        o, h, l, c = float(b["Open"]), float(b["High"]), float(b["Low"]), float(b["Close"])
        if pd.isna(o) or pd.isna(h) or pd.isna(l) or pd.isna(c):
            continue
        day = f"{ts:%Y-%m-%d}"
        if entry is None:
            if (o - stop) * sgn <= 0 or (o - target) * sgn >= 0:     # already past a level at the open: no trade
                out.update(status="skipped", entry_date=day)
                return out
            entry = o
            out.update(status="open", entry_date=day, entry=round(o, 6))
        n += 1
        stop_hit = l <= stop if sgn > 0 else h >= stop
        tgt_hit = h >= target if sgn > 0 else l <= target
        if stop_hit:
            ex, st = (o if (o - stop) * sgn <= 0 else stop), "stop"
        elif tgt_hit:
            ex, st = (o if (o - target) * sgn >= 0 else target), "target"
        elif n >= MAX_HOLD_BARS:
            ex, st = c, "expired"
        else:
            continue
        out.update(status=st, exit_date=day, exit=round(ex, 6), r=round((ex - entry) * sgn / risk, 3), bars=n)
        return out
    out["bars"] = n
    return out


def _completed(raw: pd.DataFrame) -> pd.DataFrame:
    return raw.iloc[:-1] if raw.index[-1].date() >= dt.date.today() else raw


def ledger_update(prices: dict, setups: list, rows: list = None) -> tuple:
    """Adds new setups as pending trades, plays every unfinished trade forward.
    Returns (rows, newly_added, newly_closed)."""
    rows = ledger_load() if rows is None else rows
    have = {r["key"] for r in rows}
    active = {(r["market"], r["side"]) for r in rows if r["status"] in ACTIVE}
    added = []
    for s in setups:
        if s["key"] in have or (s["market"], s["side"]) in active:
            continue
        rows.append(dict(key=s["key"], signal_bar=f"{s['bar']:%Y-%m-%d}", market=s["market"], sector=s["sector"],
                         kind=s["kind"], side=s["side"], grade=s["grade"], score=s["score"],
                         ref_price=round(s["price"], 6), stop=round(s["stop"], 6), target=round(s["target"], 6),
                         status="pending", entry_date="", entry="", exit_date="", exit="", r="", bars=""))
        active.add((s["market"], s["side"]))
        added.append(s)
    closed = []
    for r in rows:
        if r["status"] not in ACTIVE:
            continue
        raw = prices.get(_TICKER.get(r["market"]))
        if raw is None or len(raw) < 3:
            continue
        r.update(_simulate(r, _completed(raw)))
        if r["status"] in CLOSED:
            closed.append(r)
    return rows, added, closed


def ledger_frame(rows: list) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=LEDGER_COLS)
    for c in ("score", "ref_price", "stop", "target", "entry", "exit", "r", "bars"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["pnl"] = df["r"] * RISK_PER_TRADE
    return df
