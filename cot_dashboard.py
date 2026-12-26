"""
Commodity Positioning Monitor
=============================
One card per commodity: positioning rank (0-100), zone bar, longs vs shorts,
open interest, history chart with optional price overlay, live price, and
reference levels (averages of past prices).

Setup (once):   pip install streamlit yfinance plotly pandas requests
Run:            python -m streamlit run cot_dashboard.py
Opens at        http://localhost:8501

This file is self-contained (it does not need cot_tracker.py).
Data: CFTC Commitments of Traders, disaggregated, futures only. Since 16 Dec 2026
the CFTC publishes twice a week at 3:30pm US Eastern: Monday positions on
Wednesday, Wednesday positions on Friday (before that: Tuesday data on Fridays).
Prices: Yahoo Finance via yfinance, refreshed every 60s, typically delayed.
Market indicators: S&P 500, Nasdaq, Dow, US 10-year yield, Dollar Index, VIX (Yahoo), real interest rate, central bank gold buying.
Market outlook: a bullish-to-bearish gauge for every market, with the indicators behind it, plus a watchlist.
Money flow: currency strength from 28 FX pairs, plus volume-based flow (Chaikin Money Flow).
Access: optional Google sign-in with a free 7-day trial and one-person access codes (see ACCESS_SETUP.md).
Daily updates: the author's notes with status tags and chart screenshots.
"""
import datetime as dt
import time
import io
import json
import math
import os
import re
import zipfile
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

try:
    import yfinance as yf
    HAVE_YF = True
except ImportError:
    HAVE_YF = False

import setups_engine as eng   # the indicator and price logic (must sit in the same folder as this file)

# --------------------------------------------------------------------------
# Configuration. Edit MARKETS to add/remove commodities.
# (name, CFTC contract code, sector, Yahoo ticker, price unit)
# Markets whose code is missing from the CFTC file are skipped automatically.
# --------------------------------------------------------------------------
MARKETS = [
    ("Gold", "088691", "Metals", "GC=F", "USD/oz"),
    ("Silver", "084691", "Metals", "SI=F", "USD/oz"),
    ("Copper", "085692", "Metals", "HG=F", "USD/lb"),
    ("Platinum", "076651", "Metals", "PL=F", "USD/oz"),
    ("Palladium", "075651", "Metals", "PA=F", "USD/oz"),
    ("WTI Crude", "067651", "Energy", "CL=F", "USD/barrel"),
    ("Natural Gas", "023651", "Energy", "NG=F", "USD/MMBtu"),
    ("Heating Oil (ULSD)", "022651", "Energy", "HO=F", "USD/gallon"),
    ("Gasoline (RBOB)", "111659", "Energy", "RB=F", "USD/gallon"),
    ("Corn", "002602", "Agriculture", "ZC=F", "US cents/bushel"),
    ("Soybeans", "005602", "Agriculture", "ZS=F", "US cents/bushel"),
    ("Soybean Oil", "007601", "Agriculture", "ZL=F", "US cents/lb"),
    ("Soybean Meal", "026603", "Agriculture", "ZM=F", "USD/short ton"),
    ("Wheat (SRW)", "001602", "Agriculture", "ZW=F", "US cents/bushel"),
    ("Wheat (HRW)", "001612", "Agriculture", "KE=F", "US cents/bushel"),
    ("Sugar", "080732", "Agriculture", "SB=F", "US cents/lb"),
    ("Cotton", "033661", "Agriculture", "CT=F", "US cents/lb"),
    ("Coffee", "083731", "Agriculture", "KC=F", "US cents/lb"),
    ("Cocoa", "073732", "Agriculture", "CC=F", "USD/tonne"),
    ("Live Cattle", "057642", "Agriculture", "LE=F", "US cents/lb"),
    ("Lean Hogs", "054642", "Agriculture", "HE=F", "US cents/lb"),
]
SECTORS = ["Metals", "Energy", "Agriculture"]
TICKERS = {m[0]: m[3] for m in MARKETS}

# Trader group -> column prefix in the CFTC disaggregated file
GROUPS = {
    "Managed Money": "M_Money",
    "Swap Dealers": "Swap",
    "Producers / Merchants": "Prod_Merc",
    "Other Reportables": "Other_Rept",
}
GROUP_NOTE = {
    "Managed Money": "Hedge funds and other speculators. The group most people watch for trend and crowding.",
    "Swap Dealers": "Banks and dealers that hedge client swap books, often positioned opposite to funds.",
    "Producers / Merchants": "Commercial hedgers (producers, processors, merchants). Often positioned against the trend.",
    "Other Reportables": "Large traders that don't fit the other groups.",
}

ZONES = ["Capitulation", "Underweight", "Neutral", "Overweight", "Crowded"]
ZONE_COLORS = {"Capitulation": "#3b6fb6", "Underweight": "#2a9d8f", "Neutral": "#2e8b57",
               "Overweight": "#c98a1b", "Crowded": "#c0392b"}

# Market indicators shown above the overview (Yahoo Finance tickers)
INDICATORS = [  # Yahoo-based, in the order requested (Gold lives in the Metals cards below)
    dict(name="Stock Market (S&P 500)", ticker="^GSPC", kind="pct", unit="", color="#2e8b57"),
    dict(name="Stock Market (Nasdaq Composite)", ticker="^IXIC", kind="pct", unit="", color="#1f9d8f"),
    dict(name="Stock Market (Dow Jones)", ticker="^DJI", kind="pct", unit="", color="#5b8c2a"),
    dict(name="US 10-Year Treasury Yield", ticker="^TNX", kind="bp", unit="%", color="#d98e04"),
    dict(name="US Dollar Index (DXY)", ticker="DX-Y.NYB", kind="pct", unit="", color="#3b6fb6"),
    dict(name="S&P 500 Volatility (VIX)", ticker="^VIX", kind="pts", unit="", color="#c0392b"),
]
# Non-Yahoo indicators, filled from other sources (see get_real_rates / load_cb_net)
EXTRAS = [
    dict(name="US 2-Year Treasury Yield", ticker="US2Y", kind="bp", unit="%", color="#e0a030",
         slow=False, missing="2-year yield could not be loaded from the US Treasury (see the note under the charts)."),
    dict(name="Real interest rate (policy rate minus inflation)", ticker="REAL", kind="bp", unit="%", color="#7b4fa3",
         slow=False, missing="Real-rate data could not be loaded (see the note under the charts)."),
    dict(name="10-year real yield (10-year yield minus inflation)", ticker="REAL10", kind="bp", unit="%",
         color="#8e44ad", slow=False, missing="Needs the 10-year yield and the inflation figure (see the note under the charts)."),
    dict(name="2-year real yield (2-year yield minus inflation)", ticker="REAL2", kind="bp", unit="%",
         color="#a569bd", slow=False, missing="Needs the 2-year yield and the inflation figure (see the note under the charts)."),
    dict(name="Central banks gold buying (net, per month)", ticker="CBGOLD", kind="t", unit=" t", color="#b8860b",
         slow=True, missing="No central bank file found yet (see the note under the charts)."),
]
# US 10-year real yield from TIPS (FRED series DFII10), a market-based measure, unlike the CPI-based cards above
TIPS_CARD = dict(name="US 10-year real yield (TIPS)", ticker="DFII10", kind="bp", unit="%",
                 color="#6c5ce7", slow=False, missing="The 10-year real yield could not be loaded yet (FRED and the US Treasury did not answer).")
# default position: right after the 10-year Treasury yield, next to the US Dollar Index
# Money supply and gold (Fed holdings + M2): a wide layout card, placed right after the central banks card
MS_CARD = dict(name="Money supply and gold (Fed holdings and M2)", ticker="MONEYSUP", kind="x", unit="", color="#3b82f6",
               w=3, after="CBGOLD")
ALL_IND = INDICATORS[:4] + [TIPS_CARD] + INDICATORS[4:] + EXTRAS + [MS_CARD]
# Money flow: the 8 major currencies and every pair between them (28 pairs)
FX_CCY = ["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD"]
FX_PAIRS = [("EUR", "USD"), ("GBP", "USD"), ("AUD", "USD"), ("NZD", "USD"), ("USD", "JPY"), ("USD", "CHF"),
            ("USD", "CAD"), ("EUR", "GBP"), ("EUR", "JPY"), ("EUR", "CHF"), ("EUR", "AUD"), ("EUR", "CAD"),
            ("EUR", "NZD"), ("GBP", "JPY"), ("GBP", "CHF"), ("GBP", "AUD"), ("GBP", "CAD"), ("GBP", "NZD"),
            ("AUD", "JPY"), ("AUD", "CHF"), ("AUD", "CAD"), ("AUD", "NZD"), ("CAD", "JPY"), ("CAD", "CHF"),
            ("NZD", "JPY"), ("NZD", "CHF"), ("NZD", "CAD"), ("CHF", "JPY")]
FLOW_WINDOWS = {"1 hour": 1, "4 hours": 4, "24 hours": 24, "5 days": None}  # number of hourly bars
FLOW_EXTRA = [("S&P 500 (SPY)", "SPY", "Stocks & bonds"), ("Nasdaq 100 (QQQ)", "QQQ", "Stocks & bonds"),
              ("Small caps (IWM)", "IWM", "Stocks & bonds"), ("US long Treasuries (TLT)", "TLT", "Stocks & bonds"),
              ("US Dollar fund (UUP)", "UUP", "Stocks & bonds"),
              ("Bitcoin (BTC-USD)", "BTC-USD", "Crypto"), ("Ethereum (ETH-USD)", "ETH-USD", "Crypto")]
URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"
CACHE = Path("cot_cache")
GROUP_COLS = [f"{p}_Positions_{s}_All" for p in GROUPS.values() for s in ("Long", "Short")]
# The CFTC's variable list and the data files have used different names for the date column
DATE_COLS = ["Report_Date_as_YYYY-MM-DD", "As_of_Date_Form_YYYY-MM-DD"]

CSS = """
<style>
.cot-head{display:flex;justify-content:space-between;align-items:flex-start;gap:1rem}
.cot-name{font-size:1.7rem;font-weight:700;line-height:1.1}
.cot-sub{font-size:.72rem;letter-spacing:.08em;text-transform:uppercase;opacity:.6;margin-top:.3rem}
.cot-rank-label{font-size:.66rem;letter-spacing:.16em;opacity:.6;text-align:right}
.cot-rank{font-size:2.1rem;font-weight:800;font-family:ui-monospace,Consolas,monospace;text-align:right;line-height:1.1}
.cot-delta{font-size:.78rem;text-align:right}
.up{color:#1e8e5a}.down{color:#c0392b}.muted{opacity:.6}
.cot-row{display:flex;align-items:center;gap:.9rem;font-size:.7rem;letter-spacing:.1em;text-transform:uppercase;margin:.8rem 0 .4rem}
.cot-oi{flex:1;height:6px;background:rgba(127,127,127,.2);border-radius:4px;position:relative}
.cot-oi-fill{height:100%;border-radius:4px}
.cot-oi i{position:absolute;top:-3px;width:1px;height:12px;background:rgba(127,127,127,.5)}
.cot-oi-val{font-size:.78rem;letter-spacing:0;text-transform:none;font-family:ui-monospace,Consolas,monospace;white-space:nowrap}
.cot-box{background:rgba(127,127,127,.07);border:1px solid rgba(127,127,127,.2);border-radius:10px;padding:.8rem 1rem;margin:.6rem 0}
.cot-box-title{font-size:.68rem;letter-spacing:.16em;text-transform:uppercase;opacity:.6}
.zwrap{position:relative;margin:38px 0 26px}
.zonebar{display:flex;height:12px;border-radius:3px;overflow:hidden}
.zone{height:100%;opacity:.8}
.zmark{position:absolute;top:-5px;width:4px;border-radius:2px;height:22px;background:currentColor;transform:translateX(-50%)}
.zavg{position:absolute;top:-3px;width:2px;height:18px;background:#d98e04;transform:translateX(-50%)}
.ztag{position:absolute;top:-30px;transform:translateX(-50%);padding:2px 9px;border-radius:5px;color:#fff;font-size:.72rem;font-weight:600;white-space:nowrap;background:var(--zc)}
.ztag.l{transform:translateX(-14px)}
.ztag.r{transform:translateX(calc(-100% + 14px))}
.zaxis span{position:absolute;top:18px;transform:translateX(-50%);font-size:.65rem;opacity:.55}
.zleg{display:flex;flex-wrap:wrap;gap:1.1rem;font-size:.75rem;opacity:.85;margin-top:.3rem}
.zleg b{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px}
.zleg u{display:inline-block;width:2px;height:11px;background:#d98e04;margin-right:5px;vertical-align:middle;text-decoration:none}
.zleg .on{font-weight:700;opacity:1}
.stats{display:grid;grid-template-columns:1.2fr 1fr 1fr 1fr;border:1px solid rgba(127,127,127,.2);border-radius:10px;background:rgba(127,127,127,.07);margin:.6rem 0}
.stat{padding:.8rem 1rem;border-right:1px solid rgba(127,127,127,.2)}
.stat:last-child{border-right:none}
.stat-label{font-size:.76rem;opacity:.7;margin-bottom:.35rem}
.stat-value{font-size:1.4rem;font-weight:700;font-family:ui-monospace,Consolas,monospace}
.ls{display:flex;justify-content:space-between;font-size:.8rem;font-family:ui-monospace,Consolas,monospace;margin-top:.15rem}
.cot-price{font-size:.88rem;margin-top:.4rem;line-height:1.7}
.pill-date{float:right;font-size:.72rem;font-family:ui-monospace,Consolas,monospace;border:1px solid rgba(127,127,127,.35);border-radius:999px;padding:3px 12px;margin-top:1.2rem}
.cot-table{width:100%;border-collapse:collapse;font-size:.85rem}
.cot-table th{text-align:left;font-size:.68rem;letter-spacing:.1em;text-transform:uppercase;opacity:.6;padding:.4rem .5rem;border-bottom:1px solid rgba(127,127,127,.3)}
.cot-table td{padding:.45rem .5rem;border-bottom:1px solid rgba(127,127,127,.15)}
.flow-sel tr[tabindex]{cursor:pointer;outline:none}
.flow-sel tr[tabindex]:focus,.flow-sel tr[tabindex]:focus-within{background:rgba(30,120,255,.16);box-shadow:inset 3px 0 0 #1e78ff}
.pill{display:inline-block;color:#fff;font-size:.7rem;font-weight:600;border-radius:5px;padding:1px 8px}
.mini{width:90px;height:6px;background:rgba(127,127,127,.2);border-radius:3px;display:inline-block;vertical-align:middle;margin-right:6px}
.mini div{height:100%;border-radius:3px}
.ind-name{font-size:.7rem;letter-spacing:.12em;text-transform:uppercase;opacity:.65}
.ind-val{font-size:2rem;font-weight:800;font-family:ui-monospace,Consolas,monospace;line-height:1.15;margin-top:.15rem}
.ind-chg{font-size:.85rem;font-family:ui-monospace,Consolas,monospace}
.ind-sub{font-size:.76rem;opacity:.7;margin-top:.35rem;line-height:1.55}
@media (max-width:800px){.stats{grid-template-columns:1fr 1fr}.cot-name{font-size:1.3rem}}
/* Phones and tablets: wide tables scroll sideways instead of squeezing, smaller headings and margins */
@media (max-width:768px){
  .cot-table,.ts-table{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch}
  .ind-val{font-size:1.5rem}
  .pill-date{float:none;display:inline-block;margin-top:.2rem}
  h1{font-size:1.6rem !important}
  [data-testid="stMainBlockContainer"],.block-container{padding-left:1rem !important;padding-right:1rem !important}
}
</style>
"""


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------
def load_year(year: int) -> pd.DataFrame:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"fut_disagg_{year}.zip"
    if year == dt.date.today().year or not path.exists():
        try:
            r = requests.get(URL.format(year=year), timeout=60,
                             headers={"User-Agent": "cot-monitor/1.0"})
            r.raise_for_status()
            path.write_bytes(r.content)
        except Exception:
            if not path.exists():
                raise  # nothing cached to fall back on
    with zipfile.ZipFile(path) as z:
        with z.open(z.namelist()[0]) as f:
            df = pd.read_csv(io.TextIOWrapper(f, encoding="latin-1"),
                             dtype={"CFTC_Contract_Market_Code": str}, low_memory=False)
    # Some columns have doubled underscores (e.g. Swap__Positions_Long_All)
    df.columns = [re.sub(r"_+", "_", c.strip()) for c in df.columns]
    date_col = next((c for c in DATE_COLS if c in df.columns), None)
    if date_col is None:
        raise ValueError(f"No date column found in CFTC file for {year}")
    df = df.rename(columns={date_col: "report_date"})
    return df[["CFTC_Contract_Market_Code", "report_date", "Open_Interest_All"] + GROUP_COLS]


def sess_cache(ttl=None, show_spinner=True):
    """Like st.cache_data, but a person pressing Refresh gets fresh data on THEIR screen only.
    Everyone normally shares one cache (fast, one download for all). Refresh gives that person a private
    key, so their data is re-downloaded and nobody else's screen or cache is touched."""
    def deco(f):
        import functools
        @st.cache_data(ttl=ttl, show_spinner=show_spinner, max_entries=40)
        def inner(rv, *a, **k):
            return f(*a, **k)
        @functools.wraps(f)
        def wrapper(*a, **k):
            return inner(st.session_state.get("refresh_key", 0), *a, **k)
        wrapper.clear = inner.clear
        return wrapper
    return deco


@sess_cache(ttl=3600, show_spinner="Downloading CFTC data...")
def get_raw(n_years: int):
    this_year = dt.date.today().year
    frames, failed = [], []
    for y in range(this_year - n_years + 1, this_year + 1):
        try:
            frames.append(load_year(y))
        except Exception:
            failed.append(y)
    if not frames:
        return None, failed
    raw = pd.concat(frames, ignore_index=True)
    raw["code"] = raw["CFTC_Contract_Market_Code"].astype(str).str.strip()
    raw["date"] = pd.to_datetime(raw["report_date"])
    return raw, failed


@sess_cache(ttl=3600, show_spinner=False)
def get_group(group: str, years: int):
    """Per-market metrics for one trader group over a lookback window.
    The CFTC now publishes twice a week, so every 'one week ago' style comparison
    uses calendar dates (nearest report to N days earlier), not row counts."""
    raw, failed = get_raw(years + 1)
    out = {}
    if raw is None:
        return out, failed
    p = GROUPS[group]
    for name, code, sector, ticker, unit in MARKETS:
        s = raw[raw["code"] == code].drop_duplicates("date").sort_values("date").set_index("date")
        if len(s) < 30:
            continue
        w = pd.DataFrame({
            "long": s[f"{p}_Positions_Long_All"].astype(float),
            "short": s[f"{p}_Positions_Short_All"].astype(float),
            "oi": s["Open_Interest_All"].astype(float),
        })
        w["net"] = w["long"] - w["short"]
        w["net_pct"] = 100 * w["net"] / w["oi"].where(w["oi"] > 0)
        w = w.dropna()
        if w.empty:
            continue
        w = w[w.index >= w.index[-1] - pd.Timedelta(days=int(years * 365.25))]
        if len(w) < 20:
            continue
        lo, hi = w["net_pct"].min(), w["net_pct"].max()
        span = hi - lo
        # Rank: where net position (as % of open interest) sits in its window range
        w["rank"] = 100 * (w["net_pct"] - lo) / span if span > 0 else 50.0
        flat = 100 * (0 - lo) / span if span > 0 else None
        last_date = w.index[-1]

        def at(days):
            i = w.index.get_indexer([last_date - pd.Timedelta(days=days)], method="nearest")[0]
            return w.iloc[i]

        last, prev = w.iloc[-1], at(7)
        if prev.name == last.name:
            prev = w.iloc[-2]
        # One point per calendar week so the denser recent data doesn't skew the average
        weekly_rank = w["rank"].resample("W").last().dropna()
        vals = [float(at(7 * k)["net_pct"]) for k in range(13)]  # now, 1w ago, ... 12w ago
        oi_lo, oi_hi = w["oi"].min(), w["oi"].max()
        gross = last["long"] + last["short"]
        out[name] = dict(
            sector=sector, ticker=ticker, unit=unit, date=last_date,
            rank=float(last["rank"]), d_rank=float(last["rank"] - prev["rank"]),
            avg=float(weekly_rank.mean()), flat=flat,
            oi_pct=float(100 * (last["oi"] - oi_lo) / (oi_hi - oi_lo)) if oi_hi > oi_lo else 50.0,
            oi_chg_4w=float(100 * (last["oi"] / at(28)["oi"] - 1)),
            long_share=float(100 * last["long"] / gross) if gross > 0 else 50.0,
            short_share=float(100 * last["short"] / gross) if gross > 0 else 50.0,
            long_chg=float(100 * (last["long"] / prev["long"] - 1)) if prev["long"] else 0.0,
            short_chg=float(100 * (last["short"] / prev["short"] - 1)) if prev["short"] else 0.0,
            avg_chg_12w=float((vals[0] - vals[12]) / 12),
            higher_12w=int(sum(v > vals[0] for v in vals[1:])),
            crowd=float(last["net_pct"]), net=int(last["net"]),
            series=w[["rank", "net_pct", "net"]],
        )
    return out, failed


@sess_cache(ttl=60)
def get_quotes() -> pd.DataFrame:
    raw = yf.download(list(TICKERS.values()), period="7d", interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    rows = []
    for name, t in TICKERS.items():
        try:
            c = raw[t]["Close"].dropna()
            if len(c) < 2:     # Yahoo sometimes gives one empty bar for a continuous symbol (Cocoa): use the nearest contract
                fb = eng.fallback_history(t, 2)
                c = fb["Close"].dropna() if fb is not None else c
            last, prev = float(c.iloc[-1]), float(c.iloc[-2])
            rows.append({"market": name, "price": last, "chg": 100 * (last / prev - 1)})
        except Exception:
            continue
    return pd.DataFrame(rows).set_index("market")


@sess_cache(ttl=3600, show_spinner=False)
def get_all_history(start: str) -> dict:
    raw = yf.download(list(TICKERS.values()), start=start, interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    out = {}
    for t in TICKERS.values():
        try:
            s = raw[t]["Close"].dropna()
            s.index = pd.DatetimeIndex(s.index).tz_localize(None)
            if len(s) < 30:      # one-bar result from Yahoo (Cocoa): use the nearest contract's history instead
                fb = eng.fallback_history(t, 30)
                if fb is not None:
                    s = fb["Close"].dropna()
                    s = s[s.index >= pd.Timestamp(start)]
            out[t] = s
        except Exception:
            continue
    return out


def _fix_yield(ticker: str, s: pd.Series) -> pd.Series:
    """Yahoo has at times quoted ^TNX as the yield x10 (42.5 for 4.25%). No 10-year yield is
    anywhere near 20%, so a median above 20 means the x10 quoting is in use."""
    return s / 10 if ticker == "^TNX" and len(s) and float(s.median()) > 20 else s


@st.cache_resource
def _hist_fail_log() -> dict:
    return {}


@sess_cache(ttl=3600, show_spinner=False)
def _ticker_history(ticker: str) -> pd.Series:
    """Two years of daily closes for one ticker. Tries a normal download, then Ticker.history, with a
    pause between tries (Yahoo throttles shared servers). Raises when nothing comes back, so a failure
    is not remembered for an hour."""
    import time as _t
    fails = _hist_fail_log()
    if _t.time() - fails.get(ticker, 0) < 120:
        raise RuntimeError("recent failure, waiting before trying again")
    start = (dt.date.today() - dt.timedelta(days=760)).isoformat()
    last = None
    for attempt in range(2):
        for how in ("download", "history"):
            try:
                if how == "download":
                    raw = yf.download(ticker, start=start, interval="1d", progress=False, auto_adjust=True)
                    c = raw["Close"]
                    ser = (c.iloc[:, 0] if hasattr(c, "columns") else c).dropna()
                else:
                    ser = yf.Ticker(ticker).history(start=start, interval="1d", auto_adjust=True)["Close"].dropna()
                if len(ser) > 30:
                    ser.index = pd.DatetimeIndex(ser.index).tz_localize(None)
                    return _fix_yield(ticker, ser)
            except Exception as e:
                last = e
        _t.sleep(1.0)
    fails[ticker] = _t.time()
    raise RuntimeError(f"no history for {ticker}" + (f" ({type(last).__name__})" if last else ""))


def get_indicator_history() -> dict:
    out, bad = {}, 0
    for i in INDICATORS:
        if bad >= 2:      # Yahoo is refusing us: stop here instead of making the page wait for every ticker
            break
        try:
            out[i["ticker"]] = _ticker_history(i["ticker"])
        except Exception:
            bad += 1
    return out


HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


_ERRS: list = []


def _host(url: str) -> str:
    return url.split("/")[2] if "//" in url else url


def _get(url: str, tries: int = 2, json_body=None):
    for _ in range(tries):
        try:
            if json_body is None:
                r = requests.get(url, headers=HDR, timeout=20)
            else:
                r = requests.post(url, json=json_body, headers=HDR, timeout=20)
            if r.status_code == 200 and r.text.strip():
                return r
            _ERRS.append(f"{_host(url)}: HTTP {r.status_code}")
        except Exception as e:
            _ERRS.append(f"{_host(url)}: {type(e).__name__}")
    return None


def _fred(series_id: str):
    r = _get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}")
    if r is None:
        return None
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["v"] = pd.to_numeric(df["v"], errors="coerce")   # FRED writes "." for missing days
    ser = df.dropna().set_index("date")["v"]
    return ser if len(ser) > 12 else None


def _policy_rate():
    """Effective fed funds rate (daily). Order: NY Fed, FRED, then Yahoo 13-week T-bill as a rough proxy."""
    try:
        start = (dt.date.today() - dt.timedelta(days=800)).isoformat()
        r = _get("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
                 f"?startDate={start}&endDate={dt.date.today().isoformat()}")
        if r is not None:
            rows = r.json().get("refRates", [])
            ser = pd.Series({pd.Timestamp(x["effectiveDate"]): float(x["percentRate"]) for x in rows}).sort_index()
            if len(ser) > 12:
                return ser, "New York Fed effective fed funds rate"
    except Exception:
        pass
    try:
        ser = _fred("DFF")
        if ser is not None:
            return ser, "FRED effective fed funds rate (DFF)"
    except Exception:
        pass
    try:
        raw = yf.download("^IRX", period="2y", interval="1d", progress=False, auto_adjust=True)
        c = raw["Close"]
        c = c.iloc[:, 0] if hasattr(c, "columns") else c
        c = c.dropna()
        c.index = pd.DatetimeIndex(c.index).tz_localize(None)
        if len(c) > 12:
            return c, "Yahoo 13-week T-bill yield (a rough stand-in for the policy rate)"
    except Exception:
        pass
    return None, ""


MAX_CPI_AGE_DAYS = 75


def _fresh(yoy, label: str) -> bool:
    if yoy is None or len(yoy) < 6:
        _ERRS.append(f"{label}: not enough months")
        return False
    if (pd.Timestamp(dt.date.today()) - yoy.index[-1]).days > MAX_CPI_AGE_DAYS:
        _ERRS.append(f"{label}: stale, newest month is {yoy.index[-1]:%b %Y}")
        return False
    return True


def _yoy_from_index(idx, label: str = "CPI"):
    """Year-over-year % by matching each month with the same month a year earlier (robust to missing months).
    Returns None, and logs why, if the newest month is too old to call 'current'."""
    idx = idx.sort_index()
    prior = idx.copy()
    prior.index = prior.index + pd.DateOffset(years=1)
    yoy = ((idx / prior.reindex(idx.index) - 1) * 100).dropna()
    if len(yoy) < 6:
        _ERRS.append(f"{label}: not enough months")
        return None
    return yoy if _fresh(yoy, label) else None


def _cpi_yoy():
    """Headline US CPI inflation, year over year, monthly. Tries BLS (GET, then POST), OECD, DBnomics, then FRED."""
    y = dt.date.today().year
    # 1) BLS public API, no key needed
    for body in (None, {"seriesid": ["CUUR0000SA0"], "startyear": str(y - 3), "endyear": str(y)}):
        try:
            if body is None:
                r = _get("https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0"
                         f"?startyear={y - 3}&endyear={y}")
            else:
                r = _get("https://api.bls.gov/publicAPI/v1/timeseries/data/", json_body=body)
            if r is None:
                continue
            js = r.json()
            if js.get("status") != "REQUEST_SUCCEEDED":
                _ERRS.append("api.bls.gov: " + "; ".join(js.get("message", [])[:1] or [str(js.get("status"))]))
                continue
            data = js["Results"]["series"][0]["data"]
            idx = pd.Series({pd.Timestamp(int(d["year"]), int(d["period"][1:]), 1): float(d["value"])
                             for d in data if d["period"].startswith("M") and d["period"] != "M13"})
            yoy = _yoy_from_index(idx, "api.bls.gov")
            if yoy is not None:
                return yoy, "US Bureau of Labor Statistics CPI-U, all items, year over year"
        except Exception as e:
            _ERRS.append(f"api.bls.gov parse: {type(e).__name__}")
    # 2) OECD: US consumer price inflation, year over year, already calculated by the OECD
    try:
        start = f"{y - 3}-01"
        r = _get("https://sdmx.oecd.org/public/rest/data/OECD.SDD.TPS,DSD_PRICES@DF_PRICES_ALL/"
                 f"USA.M.N.CPI.PA._T.N.GY?startPeriod={start}&format=csvfilewithlabels")
        if r is not None:
            df = pd.read_csv(io.StringIO(r.text))
            cols = {c.upper(): c for c in df.columns}
            per, val = cols.get("TIME_PERIOD"), cols.get("OBS_VALUE")
            if per is None or val is None:
                _ERRS.append("sdmx.oecd.org: unexpected columns")
            else:
                d = pd.DataFrame({"p": pd.to_datetime(df[per].astype(str) + "-01", errors="coerce"),
                                  "v": pd.to_numeric(df[val], errors="coerce")}).dropna()
                yoy = d.drop_duplicates("p", keep="last").set_index("p")["v"].sort_index()
                yoy = yoy if _fresh(yoy, "sdmx.oecd.org") else None
                if yoy is not None:
                    return yoy, "OECD consumer price inflation, United States, year over year"
    except Exception as e:
        _ERRS.append(f"sdmx.oecd.org parse: {type(e).__name__}")
    # 3) DBnomics mirror of the same BLS series
    try:
        r = _get("https://api.db.nomics.world/v22/series/BLS/cu/CUUR0000SA0?observations=1&format=json")
        if r is not None:
            doc = r.json()["series"]["docs"][0]
            idx = pd.Series({pd.Timestamp(per + "-01"): float(v) for per, v in zip(doc["period"], doc["value"])
                             if v not in ("NA", None)})
            yoy = _yoy_from_index(idx, "db.nomics.world")
            if yoy is not None:
                return yoy, "BLS CPI-U, all items, year over year (via DBnomics)"
    except Exception as e:
        _ERRS.append(f"db.nomics.world parse: {type(e).__name__}")
    # 4) FRED
    try:
        idx = _fred("CPIAUCSL")
        if idx is not None:
            yoy = _yoy_from_index(idx, "fred.stlouisfed.org")
            if yoy is not None:
                return yoy, "FRED CPI-U (CPIAUCSL), year over year"
    except Exception as e:
        _ERRS.append(f"fred parse: {type(e).__name__}")
    return None, ""


@sess_cache(ttl=900, show_spinner=False)
def get_real_rates(infl_manual: float = 0.0) -> tuple:
    """Real interest rate = policy rate - inflation. Returns (series or None, detail text, note text)."""
    _ERRS.clear()
    rate, rsrc = _policy_rate()
    yoy, isrc = _cpi_yoy()
    if yoy is None and infl_manual > 0:
        yoy, isrc = pd.Series([infl_manual], index=[pd.Timestamp(dt.date.today().replace(day=1))]), \
            f"the {infl_manual:.1f}% inflation you typed in the sidebar"
    if rate is None or yoy is None:
        miss = []
        if rate is None:
            miss.append("the policy interest rate")
        if yoy is None:
            miss.append("current inflation data (type the latest CPI % into the sidebar box to use your own)")
        why = "; ".join(dict.fromkeys(_ERRS)) or "no detail"
        return None, "", ("Real interest rate: could not load " + " and ".join(miss)
                          + f". What failed on this computer: {why}."), None
    monthly = rate.resample("MS").mean()
    df = pd.concat([monthly.rename("r"), yoy.rename("i")], axis=1, sort=True).dropna()
    if len(yoy) == 1:   # constant manual inflation: use every month of the rate history
        df = pd.DataFrame({"r": monthly, "i": float(yoy.iloc[0])}).dropna()
    if df.empty:
        return None, "", "Real interest rate: the rate and inflation series did not overlap.", None
    real = (df["r"] - df["i"]).copy()
    r_now, i_now = float(rate.iloc[-1]), float(yoy.iloc[-1])
    real.loc[rate.index[-1]] = r_now - i_now   # current point: latest rate minus latest inflation
    real = real[~real.index.duplicated(keep="last")].sort_index()
    detail = (f"Policy rate {r_now:.2f}% minus inflation {i_now:.1f}%"
              + ("" if len(yoy) == 1 else f" (CPI for {yoy.index[-1]:%b %Y})"))
    note = (f"Real interest rate = policy rate minus inflation. Rate: {rsrc}. Inflation: {isrc}. "
            "CPI is published monthly (about two weeks after month end), so the inflation figure is "
            "a month old; the rate updates daily.")
    return real, detail, note, (r_now, i_now, f"{yoy.index[-1]:%b %Y}" if len(yoy) > 1 else "your input")


@sess_cache(ttl=3600, show_spinner=False)
def get_us2y():
    """US 2-year Treasury yield, daily. Source: US Treasury par yield curve file; FRED (DGS2) as the backup.
    Returns (series or None, source text)."""
    _ERRS.clear()
    frames = []
    today = dt.date.today()
    try:
        for y in (today.year - 2, today.year - 1, today.year):
            r = _get("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                     f"daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve"
                     f"&field_tdr_date_value={y}&page&_format=csv")
            if r is None:
                continue
            df = pd.read_csv(io.StringIO(r.text))
            col = next((c for c in df.columns if c.strip().lower() in ("2 yr", "2 year")), None)
            if col is None or "Date" not in df.columns:
                _ERRS.append("home.treasury.gov: unexpected columns")
                continue
            c10 = next((c for c in df.columns if c.strip().lower() in ("10 yr", "10 year")), None)
            frames.append(pd.DataFrame({"d": pd.to_datetime(df["Date"], errors="coerce"),
                                        "v": pd.to_numeric(df[col], errors="coerce"),
                                        "v10": pd.to_numeric(df[c10], errors="coerce") if c10 else float("nan")}))
        if frames:
            d = pd.concat(frames).dropna(subset=["d"]).drop_duplicates("d", keep="last").sort_values("d")
            ser = d.dropna(subset=["v"]).set_index("d")["v"]
            ten = d.dropna(subset=["v10"]).set_index("d")["v10"]
            if len(ser) > 30:
                return ser, "US Treasury daily par yield curve (2-year), end of day", ten
    except Exception as e:
        _ERRS.append(f"home.treasury.gov parse: {type(e).__name__}")
    try:
        ser = _fred("DGS2")
        if ser is not None:
            return ser, "FRED series DGS2 (2-year Treasury, end of day)", None
    except Exception as e:
        _ERRS.append(f"fred: {type(e).__name__}")
    return None, "; ".join(dict.fromkeys(_ERRS)) or "no detail", None


@sess_cache(ttl=900, show_spinner=False)
def get_cpi(infl_manual: float = 0.0) -> tuple:
    """Latest year-over-year inflation series, the same source as the real interest rate card."""
    _ERRS.clear()
    yoy, isrc = _cpi_yoy()
    if yoy is None and infl_manual > 0:
        yoy, isrc = pd.Series([infl_manual], index=[pd.Timestamp(dt.date.today().replace(day=1))]), \
            f"the {infl_manual:.1f}% inflation you typed in the sidebar"
    return yoy, isrc


def real_yield(y: pd.Series, yoy: pd.Series) -> pd.Series:
    """Daily yield minus the most recent inflation figure known for that date (monthly CPI carried forward)."""
    idx = y.index.union(yoy.index)
    infl = yoy.reindex(idx).sort_index().ffill().reindex(y.index)
    return (y - infl).dropna()


def load_cb_net(folder: Path = Path(".")) -> tuple:
    """Reads cb_gold_net.csv (date, net_tonnes; positive = net buying) from the dashboard folder.
    Returns (series or None, message)."""
    f = folder / "cb_gold_net.csv"
    if not f.exists():
        return None, "missing"
    try:
        df = pd.read_csv(f)
        df.columns = [str(c).strip().lower() for c in df.columns]
        dcol = next(c for c in df.columns if "date" in c or "month" in c)
        tcol = next(c for c in df.columns if c != dcol)
        d = pd.DataFrame({"date": pd.to_datetime(df[dcol], errors="coerce"),
                          "v": pd.to_numeric(df[tcol].astype(str).str.replace(",", ""), errors="coerce")}).dropna()
        ser = d.sort_values("date").set_index("date")["v"]
        ser.index = ser.index.to_period("M").to_timestamp()
        return (ser, "ok") if len(ser) >= 2 else (None, "Need at least 2 rows in cb_gold_net.csv.")
    except StopIteration:
        return None, "cb_gold_net.csv needs a date column and a net-tonnes column."
    except Exception as e:
        return None, f"Could not read cb_gold_net.csv ({type(e).__name__})."


def cb_status(ser) -> str:
    """Plain-language read of the monthly net purchases: latest month, 3-month sum, consecutive buying months."""
    last = ser.index[-1]
    window = ser[ser.index > last - pd.DateOffset(months=3)]
    streak, cur = 0, last
    while cur in ser.index and ser[cur] > 0:
        streak += 1
        cur = cur - pd.DateOffset(months=1)
    word = "BUYING" if ser.iloc[-1] > 0 else "SELLING" if ser.iloc[-1] < 0 else "FLAT"
    txt = f"Latest month: net {word} ({ser.iloc[-1]:+,.0f} t)"
    if streak >= 2:
        txt += f", {streak} months in a row"
    txt += f"<br>Last 3 months: {window.sum():+,.0f} t net ({len(window)} of 3 months on file)"
    return txt


@sess_cache(ttl=60)
def get_indicator_quotes() -> dict:
    raw = yf.download([i["ticker"] for i in INDICATORS], period="7d", interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    out = {}
    for i in INDICATORS:
        try:
            c = _fix_yield(i["ticker"], raw[i["ticker"]]["Close"].dropna())
            out[i["ticker"]] = (float(c.iloc[-1]), float(c.iloc[-2]))
        except Exception:
            continue
    return out


def fmt_change(kind: str, v: float, prev: float) -> str:
    if kind == "bp":
        return f"{(v - prev) * 100:+.1f} bp"
    if kind == "t":
        return f"{v - prev:+,.1f} t"
    if kind == "pts":
        return f"{v - prev:+.2f} pts ({100 * (v / prev - 1):+.1f}%)"
    return f"{100 * (v / prev - 1):+.2f}%"


def vix_regime(v: float) -> str:
    # Common rules of thumb, not official thresholds
    if v < 15:
        return "Calm (under 15)"
    if v < 20:
        return "Normal (15-20)"
    if v < 30:
        return "Elevated (20-30)"
    return "High stress (30+)"


def real_rate_verdict(real: float) -> tuple:
    """Plain-language label for the real rate (rule-of-thumb cut-offs, not official thresholds)."""
    if real <= -3:
        return "Deeply negative", "down", "Savers are getting poorer: inflation is eating the interest they earn."
    if real < -0.5:
        return "Negative", "down", "Savers lose purchasing power: inflation is higher than the interest rate."
    if real <= 0.5:
        return "Around zero", "muted", "Interest roughly matches inflation, so savers about break even."
    if real <= 2.5:
        return "Positive", "up", "Savers earn more than inflation, so their money gains purchasing power."
    return "Strongly positive", "up", "Savers earn well above inflation; borrowing is costly in real terms."


def grid(items: list):
    """Yield (column, item) in rows of 3 so six or more cards stay readable."""
    for k in range(0, len(items), 3):
        row = items[k:k + 3]
        for col, it in zip(st.columns(3), row):
            yield col, it


# ---- arrangeable layout for the Market indicators tab -------------------------------------------
IND_WIDTHS = {"Small (1/3)": 1, "Medium (2/3)": 2, "Large (full row)": 3}
IND_HEIGHTS = {"Short": 170, "Normal": 230, "Tall": 360}


def default_layout() -> list:
    return [dict(t=i["ticker"], w=i.get("w", 1), h="Normal", show=True) for i in ALL_IND]


@st.cache_data(ttl=30, show_spinner=False)
def load_saved_layout():
    """The layout the author saved (shared by everyone), or None."""
    try:
        for r in du_store()[0].rows("settings"):
            if r["key"] == "ind_layout":
                return json.loads(r["value"])
    except Exception:
        pass
    return None


def save_layout(layout: list) -> None:
    store = du_store()[0]
    val = json.dumps(layout)
    if any(r["key"] == "ind_layout" for r in store.rows("settings")):
        store.update("settings", "key", "ind_layout", {"value": val})
    else:
        store.append("settings", {"key": "ind_layout", "value": val})
    load_saved_layout.clear()


@st.cache_data(ttl=30, show_spinner=False)
def _all_settings() -> dict:
    try:
        return {r["key"]: r["value"] for r in du_store()[0].rows("settings")}
    except Exception:
        return {}


def get_setting(key: str, default: str = "") -> str:
    return _all_settings().get(key, default)


def set_setting(key: str, val: str) -> None:
    store = du_store()[0]
    if any(r["key"] == key for r in store.rows("settings")):
        store.update("settings", "key", key, {"value": val})
    else:
        store.append("settings", {"key": key, "value": val})
    _all_settings.clear()


def current_layout() -> list:
    """The author's unsaved draft if they are arranging, otherwise the saved layout, otherwise the default.
    Always complete and valid: unknown cards are dropped, new cards are added at the end."""
    raw = st.session_state.get("ind_layout") or load_saved_layout() or []
    known = {i["ticker"] for i in ALL_IND}
    out, seen = [], set()
    for e in raw:
        t = e.get("t") if isinstance(e, dict) else None
        if t in known and t not in seen:
            seen.add(t)
            out.append(dict(t=t, w=e.get("w") if e.get("w") in (1, 2, 3) else 1,
                            h=e.get("h") if e.get("h") in IND_HEIGHTS else "Normal", show=bool(e.get("show", True))))
    for i in ALL_IND:
        if i["ticker"] not in seen:     # a card that is new to this layout goes after its usual neighbour, else at the end
            pos = next((k + 1 for k, x in enumerate(out) if x["t"] == i.get("after")), len(out))
            out.insert(pos, dict(t=i["ticker"], w=i.get("w", 1), h="Normal", show=True))
    return out


def arranged(items: list):
    """Like grid(), but follows the saved layout: order, width (1-3 thirds of a row) and hidden cards.
    Yields (column, item, layout entry)."""
    by = {i["ticker"]: i for i in items}
    seq = [(by[e["t"]], e) for e in current_layout() if e["t"] in by and e["show"]]
    row, used = [], 0
    for it, e in seq + [(None, None)]:
        if it is None or (row and used + e["w"] > 3):
            weights = [x[1]["w"] for x in row] + ([3 - used] if used < 3 else [])
            cols = st.columns(weights)
            for col, (ri, re_) in zip(cols, row):
                yield col, ri, re_
            row, used = [], 0
        if it is not None:
            row.append((it, e))
            used += e["w"]


def _ind_move(k: int, d: int) -> None:
    lay = current_layout()
    if 0 <= k + d < len(lay):
        lay[k], lay[k + d] = lay[k + d], lay[k]
    st.session_state["ind_layout"] = lay


def _ind_reset() -> None:
    st.session_state["ind_layout"] = default_layout()
    for e in default_layout():
        for pre in ("il_w_", "il_h_", "il_s_"):
            st.session_state.pop(pre + e["t"], None)


def _ind_discard() -> None:
    st.session_state.pop("ind_layout", None)
    for i in ALL_IND:
        for pre in ("il_w_", "il_h_", "il_s_"):
            st.session_state.pop(pre + i["ticker"], None)


def arrange_panel() -> None:
    """Author only: move cards up/down, choose widths and heights, hide cards, and save for everyone."""
    role = st.session_state.get("acc_role")
    if not (role == "admin" or (role is None and du_flag("local_admin"))):
        return
    store, _warn = du_store()
    with st.expander("Arrange cards (author only)"):
        st.caption("Move cards with the arrows, pick how wide each card is and how tall its chart is, and hide the ones you "
                   "don't want. You see changes straight away. Followers see the layout you last SAVED.")
        lay = current_layout()
        names = {i["ticker"]: i["name"] for i in ALL_IND}
        w_names = list(IND_WIDTHS)
        for k, e in enumerate(lay):
            t = e["t"]
            c = st.columns([5, 1, 1, 3, 3, 2], vertical_alignment="center")
            c[0].write(names[t])
            c[1].button("▲", key=f"il_up_{t}", on_click=_ind_move, args=(k, -1), disabled=(k == 0))
            c[2].button("▼", key=f"il_dn_{t}", on_click=_ind_move, args=(k, 1), disabled=(k == len(lay) - 1))
            st.session_state.setdefault(f"il_w_{t}", w_names[e["w"] - 1])
            st.session_state.setdefault(f"il_h_{t}", e["h"])
            st.session_state.setdefault(f"il_s_{t}", e["show"])
            c[3].selectbox("Width", w_names, key=f"il_w_{t}", label_visibility="collapsed")
            c[4].selectbox("Chart height", list(IND_HEIGHTS), key=f"il_h_{t}", label_visibility="collapsed")
            c[5].checkbox("Show", key=f"il_s_{t}")
            e["w"] = IND_WIDTHS[st.session_state[f"il_w_{t}"]]
            e["h"] = st.session_state[f"il_h_{t}"]
            e["show"] = bool(st.session_state[f"il_s_{t}"])
        st.session_state["ind_layout"] = lay
        b1, b2, b3 = st.columns(3)
        if b1.button("Save for everyone", type="primary", key="il_save"):
            try:
                save_layout(lay)
                st.success("Saved. Followers will see it within about a minute."
                           + ("" if store.persistent else " (Saved on this computer only: connect the Google Sheet to keep it online.)"))
            except Exception as ex:
                st.error(f"Could not save the layout ({type(ex).__name__}).")
        b2.button("Undo my changes", on_click=_ind_discard, key="il_undo", help="Go back to the last saved layout")
        b3.button("Reset to default", on_click=_ind_reset, key="il_reset")


FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="


def _fred_series(sid: str) -> pd.Series:
    """One FRED series as a clean daily Series. FRED marks holidays and missing days with '.', which are dropped."""
    # No custom User-Agent on purpose: FRED stalls requests that send a browser-style one, and answers in about a second without
    r = requests.get(FRED_CSV + sid, timeout=(5, 12))
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    ser = pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").values,
                    index=pd.to_datetime(df.iloc[:, 0], errors="coerce"))
    return ser[ser.index.notna()].dropna().sort_index()


TREASURY_CSV = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
                "{y}/all?type={kind}&field_tdr_date_value={y}&page&_format=csv")


def _treasury_series(kind: str, col: str) -> pd.Series:
    """A column of the US Treasury daily yield curve file (this year and last). kind: daily_treasury_real_yield_curve
    (TIPS real yields, the source FRED's DFII10 is built from) or daily_treasury_yield_curve (nominal)."""
    frames = []
    today = dt.date.today()
    for y in (today.year - 1, today.year):
        r = requests.get(TREASURY_CSV.format(y=y, kind=kind), timeout=(5, 15),
                         headers={"User-Agent": "Mozilla/5.0 (commodity-positioning-monitor)"})
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text))
        c = next(c for c in df.columns if c.strip().lower() == col)
        frames.append(pd.Series(pd.to_numeric(df[c], errors="coerce").values,
                                index=pd.to_datetime(df["Date"], errors="coerce")))
    ser = pd.concat(frames)
    ser = ser[ser.index.notna()].dropna()
    return ser[~ser.index.duplicated(keep="last")].sort_index()


@st.cache_resource
def _fred_fail_log() -> dict:
    return {"t": 0.0}


@st.cache_data(ttl=4 * 3600, show_spinner=False)
def _tips_fetch() -> dict:
    """Refreshed every 4 hours. FRED first (DFII10 and T10YIE). FRED is often slow or blocked from cloud servers, so if
    it fails, the US Treasury's own real-yield file is used (the same data, usually a day fresher), with expected
    inflation worked out as nominal 10-year minus real 10-year. Raises if neither works, so a failure is never cached."""
    log = _fred_fail_log()
    if time.time() - log["t"] >= 3600:       # after a FRED failure, skip FRED for an hour so the page stays fast
        try:
            ry = _fred_series("DFII10")
            if len(ry) < 30:
                raise ValueError("too few rows")
            try:
                ei = _fred_series("T10YIE")
            except Exception:
                ei = pd.Series(dtype=float)
            return {"ry": ry.tail(520), "ei": ei.tail(5), "src": "FRED", "ei_src": "FRED, T10YIE"}
        except Exception:
            log["t"] = time.time()
    ry = _treasury_series("daily_treasury_real_yield_curve", "10 yr")
    if len(ry) < 30:
        raise ValueError("too few rows")
    try:
        ei = (_treasury_series("daily_treasury_yield_curve", "10 yr") - ry).dropna()
    except Exception:
        ei = pd.Series(dtype=float)
    return {"ry": ry.tail(520), "ei": ei.tail(5), "src": "US Treasury", "ei_src": "US Treasury: nominal minus real 10-year"}


def _tips_remember(d: dict) -> None:
    """Keeps the last good reading in the settings store, so it survives a FRED outage or an app restart."""
    try:
        ry, ei = d["ry"], d["ei"]
        last = ry.index[-1].strftime("%Y-%m-%d")
        old = json.loads(get_setting("tips_last", "{}") or "{}")
        ei_last = ei.index[-1].strftime("%Y-%m-%d") if len(ei) else None
        if old.get("last") == last and old.get("ei_last") == ei_last:
            return
        blob = {"last": last, "ei_last": ei_last, "src": d.get("src", ""), "ei_src": d.get("ei_src", ""),
                "ry": [[i.strftime("%Y-%m-%d"), round(float(v), 4)] for i, v in ry.tail(150).items()],
                "ei": [[i.strftime("%Y-%m-%d"), round(float(v), 4)] for i, v in ei.tail(2).items()]}
        set_setting("tips_last", json.dumps(blob))
    except Exception:
        pass


def _tips_recall():
    try:
        b = json.loads(get_setting("tips_last", "") or "{}")
        if not b.get("ry"):
            return None
        mk = lambda rows: pd.Series([r[1] for r in rows], index=pd.to_datetime([r[0] for r in rows]), dtype=float)
        return {"ry": mk(b["ry"]), "ei": mk(b["ei"]) if b.get("ei") else pd.Series(dtype=float), "stale": True,
                "src": b.get("src", ""), "ei_src": b.get("ei_src", "")}
    except Exception:
        return None


@st.cache_resource
def _tips_fail_log() -> dict:
    return {"t": 0.0}


def get_tips_real10() -> dict:
    """Latest FRED reading, or the last saved one (marked stale) if FRED is unavailable. Raises if neither exists.
    After a failed attempt FRED is not tried again for 2 minutes, so a slow FRED cannot slow the page down."""
    log = _tips_fail_log()
    if time.time() - log["t"] >= 120:
        try:
            d = dict(_tips_fetch(), stale=False)
            _tips_remember(d)
            return d
        except Exception:
            log["t"] = time.time()
    d = _tips_recall()
    if d is None:
        raise RuntimeError("FRED unavailable and nothing saved yet")
    return d


def tips_numbers(ry: pd.Series) -> dict:
    """Latest value and its change over 1 day, 1 week and 4 weeks, in percentage points."""
    last_d, last_v = ry.index[-1], float(ry.iloc[-1])

    def back(days):
        s = ry[ry.index <= last_d - pd.Timedelta(days=days)]
        return None if s.empty else last_v - float(s.iloc[-1])

    return dict(date=last_d, v=last_v,
                c1=last_v - float(ry.iloc[-2]) if len(ry) > 1 else None, c1w=back(7), c4w=back(28))


def tips_label(c4w) -> tuple:
    """(text, css class) from the 4-week change: more than 0.05 up or down, else flat."""
    if c4w is None:
        return "Not enough history yet", "muted"
    c4w = round(c4w, 2)   # readings have 2 decimals; avoids float noise right at the 0.05 line
    if c4w > 0.05:
        return "Rising: headwind for gold", "down"
    if c4w < -0.05:
        return "Falling: supportive for gold", "up"
    return "Flat: neutral for gold", "muted"


def tips_card(hist: dict) -> None:
    ry, info = hist.get("DFII10"), hist.get("_TIPS") or {}
    if ry is None or len(ry) < 2:
        st.markdown(f'<div class="ind-name">{TIPS_CARD["name"]}</div><div class="cot-price muted">'
                    f'{TIPS_CARD["missing"]}</div>', unsafe_allow_html=True)
        return
    n = tips_numbers(ry)
    text, tone = tips_label(n["c4w"])
    pp = lambda x: "n/a" if x is None else f"{x:+.2f} pp"
    ei = info.get("ei")
    ei_html = ""
    if ei is not None and len(ei):
        ei_html = (f'<div class="ind-sub" style="font-size:.7rem">Expected inflation (10-year breakeven): '
                   f'<b>{float(ei.iloc[-1]):.2f}%</b> ({ei.index[-1]:%d %b %Y}'
                   f'{", " + info["ei_src"] if info.get("ei_src") else ""})</div>')
    stale = ""
    if info.get("stale"):
        stale = (f'<div class="ind-sub"><b>FRED could not be reached.</b> Showing the last saved reading, '
                 f'from {n["date"]:%d %b %Y}.</div>')
    st.markdown(
        f'<div class="ind-name">{TIPS_CARD["name"]}</div>'
        f'<div class="ind-val">{n["v"]:.2f}%</div>'
        f'<div class="ind-sub">Reading from {n["date"]:%d %b %Y}{" &middot; " + info["src"] if info.get("src") else ""}</div>'
        f'<div class="ind-sub">1 day <b>{pp(n["c1"])}</b> &middot; 1 week <b>{pp(n["c1w"])}</b> &middot; '
        f'4 weeks <b>{pp(n["c4w"])}</b></div>'
        f'<div class="ind-chg {tone}" style="margin-top:.35rem"><b>{text}</b></div>'
        f'{ei_html}{stale}', unsafe_allow_html=True)
    six = ry[ry.index >= ry.index[-1] - pd.Timedelta(days=183)]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=six.index, y=six.values, mode="lines", line=dict(color=TIPS_CARD["color"], width=1.6),
                             hovertemplate="%{x|%d %b %Y}: %{y:.2f}%<extra></extra>"))
    fig.update_layout(height=110, margin=dict(l=4, r=4, t=4, b=4), showlegend=False,
                      xaxis=dict(showgrid=False, tickfont=dict(size=9)), yaxis=dict(tickfont=dict(size=9)))
    st.plotly_chart(fig, config={"displaylogo": False, "displayModeBar": False}, key="tips_mini")
    st.markdown('<div class="ind-sub" style="margin-top:0">Daily data, not live. Background only, not a trading '
                'signal.</div>', unsafe_allow_html=True)


# ---- Money supply and gold: Fed holdings (WALCL, weekly) and M2 (M2SL, monthly), both from FRED ----

def _fred_since(sid: str, years: float = 7.0) -> pd.Series:
    """One FRED series from about `years` ago (a smaller file than the full history), blanks dropped."""
    since = (dt.date.today() - dt.timedelta(days=int(365 * years))).isoformat()
    r = requests.get(f"{FRED_CSV}{sid}&cosd={since}", timeout=(5, 15))   # no custom User-Agent: FRED stalls browser-style ones
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    ser = pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").values,
                    index=pd.to_datetime(df.iloc[:, 0], errors="coerce"))
    return ser[ser.index.notna()].dropna().sort_index()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _ms_fetch() -> dict:
    """Checked every 6 hours, not on every page load. Raises if FRED fails, so a failure is never cached."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:
        fw, fm = ex.submit(_fred_since, "WALCL"), ex.submit(_fred_since, "M2SL")
        wal, m2 = fw.result(), fm.result()
    if len(wal) < 20 or len(m2) < 20:
        raise ValueError("too few rows")
    return {"wal": wal, "m2": m2}


def _ms_remember(d: dict) -> None:
    """Keeps the last good values in the settings store, so they survive a FRED outage or an app restart."""
    try:
        wal, m2 = d["wal"], d["m2"]
        old = json.loads(get_setting("ms_last", "{}") or "{}")
        key = [wal.index[-1].strftime("%Y-%m-%d"), m2.index[-1].strftime("%Y-%m-%d")]
        if old.get("key") == key:
            return
        blob = {"key": key,
                "wal": [[i.strftime("%Y-%m-%d"), int(round(float(v)))] for i, v in wal.tail(290).items()],
                "m2": [[i.strftime("%Y-%m-%d"), round(float(v), 1)] for i, v in m2.tail(84).items()]}
        set_setting("ms_last", json.dumps(blob))
    except Exception:
        pass


def _ms_recall():
    try:
        b = json.loads(get_setting("ms_last", "") or "{}")
        if not b.get("wal") or not b.get("m2"):
            return None
        mk = lambda rows: pd.Series([r[1] for r in rows], index=pd.to_datetime([r[0] for r in rows]), dtype=float)
        return {"wal": mk(b["wal"]), "m2": mk(b["m2"]), "stale": True}
    except Exception:
        return None


@st.cache_resource
def _ms_fail_log() -> dict:
    return {"t": 0.0}


def get_money_supply() -> dict:
    """Latest FRED values, or the last saved ones (marked stale) if FRED is unavailable. Raises if neither exists.
    After a failed attempt FRED is not tried again for 2 minutes, so a slow FRED cannot slow the page down."""
    log = _ms_fail_log()
    if time.time() - log["t"] >= 120:
        try:
            d = dict(_ms_fetch(), stale=False)
            _ms_remember(d)
            return d
        except Exception:
            log["t"] = time.time()
    d = _ms_recall()
    if d is None:
        raise RuntimeError("FRED unavailable and nothing saved yet")
    return d


def ms_numbers(wal: pd.Series, m2: pd.Series) -> dict:
    """WALCL: % change over the last 13 weekly readings. M2: yearly growth now vs yearly growth 6 months earlier.
    Percentages are rounded to 2 decimals (as shown) before the thresholds are applied."""
    if len(wal) < 14:
        raise ValueError("not enough WALCL history")
    w_pct = round((float(wal.iloc[-1]) / float(wal.iloc[-14]) - 1) * 100, 2)
    g = ((m2 / m2.shift(12) - 1) * 100).dropna()
    if len(g) < 7:
        raise ValueError("not enough M2 history")
    g_now, g_then = round(float(g.iloc[-1]), 2), round(float(g.iloc[-7]), 2)
    diff = round(g_now - g_then, 2)
    w_stat = "Rising fast" if w_pct > 2 else "Falling" if w_pct < -1 else "Flat"
    m_stat = "Speeding up" if diff > 1 else "Slowing" if diff < -1 else "Steady"
    if w_stat == "Rising fast" and m_stat == "Speeding up":
        bg = "Supportive"
    elif w_stat == "Falling" and m_stat == "Slowing":
        bg = "Headwind"
    else:
        bg = "Neutral"
    return dict(w_pct=w_pct, w_stat=w_stat, g_now=g_now, g_then=g_then, diff=diff, m_stat=m_stat, bg=bg,
                w_date=wal.index[-1], w_val=float(wal.iloc[-1]) / 1e6,
                m_date=m2.index[-1], m_val=float(m2.iloc[-1]) / 1e3, g_date=g.index[-1], g6_date=g.index[-7])


def _ms_mini(ser: pd.Series, color: str, key: str, fmt: str) -> None:
    five = ser[ser.index >= ser.index[-1] - pd.Timedelta(days=5 * 365 + 2)]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=five.index, y=five.values, mode="lines", line=dict(color=color, width=1.6),
                             hovertemplate="%{x|%d %b %Y}: " + fmt + "<extra></extra>"))
    fig.update_layout(height=130, margin=dict(l=4, r=4, t=4, b=4), showlegend=False,
                      xaxis=dict(showgrid=False, tickfont=dict(size=9)), yaxis=dict(tickfont=dict(size=9)))
    st.plotly_chart(fig, config={"displaylogo": False, "displayModeBar": False}, key=key)


def money_supply_card() -> None:
    st.markdown('<div class="ind-name" style="font-size:1.05rem">Money supply and gold</div>', unsafe_allow_html=True)
    try:
        d = get_money_supply()
        n = ms_numbers(d["wal"], d["m2"])
    except Exception:
        st.markdown('<div class="cot-price muted">Money supply data could not be loaded yet (FRED did not answer '
                    'and nothing is saved). It will try again shortly.</div>', unsafe_allow_html=True)
        return
    tone = {"Supportive": "up", "Headwind": "down"}.get(n["bg"], "muted")
    st.markdown(
        '<table class="cot-table"><tr><th>WALCL</th><th>M2 growth</th><th>Background for gold</th></tr>'
        f'<tr><td><b>{n["w_stat"]}</b><br><span class="muted">{n["w_pct"]:+.2f}% over the last 13 weeks</span></td>'
        f'<td><b>{n["m_stat"]}</b><br><span class="muted">{n["g_now"]:.2f}% a year now vs {n["g_then"]:.2f}% '
        f'six months earlier ({n["diff"]:+.2f} pp)</span></td>'
        f'<td class="{tone}"><b>{n["bg"]}</b></td></tr></table>', unsafe_allow_html=True)
    # the cut-offs behind each status, with the current one highlighted
    def _cell(text, on):
        return (f'<td style="background:rgba(30,120,255,.16);font-weight:700">{text}</td>' if on else f'<td>{text}</td>')
    st.markdown(
        '<table class="cot-table"><tr><th>Ranges</th><th colspan="3">What each status means</th></tr>'
        '<tr><td>WALCL, change over 13 weeks</td>'
        + _cell("Rising fast: above +2%", n["w_stat"] == "Rising fast")
        + _cell("Flat: -1% to +2%", n["w_stat"] == "Flat")
        + _cell("Falling: below -1%", n["w_stat"] == "Falling") + '</tr>'
        '<tr><td>M2 yearly growth vs 6 months earlier</td>'
        + _cell("Speeding up: more than +1 pp", n["m_stat"] == "Speeding up")
        + _cell("Steady: -1 to +1 pp", n["m_stat"] == "Steady")
        + _cell("Slowing: more than -1 pp", n["m_stat"] == "Slowing") + '</tr>'
        '<tr><td>Background for gold</td>'
        + _cell("Supportive: Rising fast and Speeding up", n["bg"] == "Supportive")
        + _cell("Neutral: any other mix", n["bg"] == "Neutral")
        + _cell("Headwind: Falling and Slowing", n["bg"] == "Headwind") + '</tr></table>', unsafe_allow_html=True)
    if d.get("stale"):
        st.markdown(f'<div class="ind-sub"><b>FRED could not be reached.</b> Showing the last saved values: '
                    f'WALCL from {n["w_date"]:%d %b %Y}, M2 from {n["m_date"]:%b %Y}.</div>', unsafe_allow_html=True)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f'<div class="ind-name">Fed holdings (WALCL)</div><div class="ind-val">${n["w_val"]:.2f} trillion</div>'
                    f'<div class="ind-sub">Reading from {n["w_date"]:%d %b %Y} (weekly)</div>', unsafe_allow_html=True)
        _ms_mini(d["wal"] / 1e6, "#3b82f6", "ms_wal", "$%{y:.2f} trillion")
    with c2:
        st.markdown(f'<div class="ind-name">M2 money supply</div><div class="ind-val">${n["m_val"]:.2f} trillion</div>'
                    f'<div class="ind-sub">Reading for {n["m_date"]:%b %Y} (monthly)</div>', unsafe_allow_html=True)
        _ms_mini(d["m2"] / 1e3, "#f59e0b", "ms_m2", "$%{y:.2f} trillion")
    st.caption("WALCL is weekly and M2 is monthly. Slow background only, not a trading signal.")


def indicator_values(hist: dict) -> None:
    try:
        q = get_indicator_quotes()
    except Exception:
        q = {}
    for col, i, _e in arranged(ALL_IND):
        with col, st.container(border=True):
            if i["ticker"] == "DFII10":
                tips_card(hist)
                continue
            if i["ticker"] == "MONEYSUP":
                money_supply_card()
                continue
            ser = hist.get(i["ticker"])
            pair = q.get(i["ticker"])
            if pair is None and ser is not None and len(ser) >= 2:
                pair = (float(ser.iloc[-1]), float(ser.iloc[-2]))
            if pair is None:
                st.markdown(f'<div class="ind-name">{i["name"]}</div><div class="cot-price muted">'
                            f'{i.get("missing", "Unavailable right now.")}</div>', unsafe_allow_html=True)
                continue
            v, prev = pair
            up = v >= prev
            pk = hist.get("_P_" + i["ticker"]) if i["ticker"] in ("REAL10", "REAL2") else None
            if pk:
                y_now, i_now, cpi_month = pk
                real_now = y_now - i_now
                lab = "10-year" if i["ticker"] == "REAL10" else "2-year"
                cpi_label = "your input" if cpi_month == "your input" else "CPI " + cpi_month
                verdict, tone, meaning = real_rate_verdict(real_now)
                st.markdown(
                    f'<div class="ind-name">{i["name"]}</div>'
                    f'<div class="ind-sub">real yield = {lab} Treasury yield &minus; inflation</div>'
                    f'<div class="ind-val" style="font-size:1.05rem">{y_now:.2f}% &minus; {i_now:.1f}% = '
                    f'<span class="{tone}">{real_now:+.2f}%</span></div>'
                    f'<div class="ind-sub">{lab} yield &minus; inflation ({cpi_label})</div>'
                    f'<div class="ind-chg {tone}"><b>{verdict.upper()}</b></div>'
                    f'<div class="ind-sub">{meaning}<br>{fmt_change("bp", v, prev)} vs previous day</div>',
                    unsafe_allow_html=True)
                continue
            parts = hist.get("_REAL_PARTS") if i["ticker"] == "REAL" else None
            if parts:
                r_now, i_now, cpi_month = parts
                real_now = r_now - i_now
                cpi_label = 'your input' if cpi_month == 'your input' else 'CPI ' + cpi_month
                verdict, tone, meaning = real_rate_verdict(real_now)
                st.markdown(
                    f'<div class="ind-name">{i["name"]}</div>'
                    f'<div class="ind-sub">real rate = interest rate &minus; inflation</div>'
                    f'<div class="ind-val" style="font-size:1.05rem">{r_now:.2f}% &minus; {i_now:.1f}% = '
                    f'<span class="{tone}">{real_now:+.2f}%</span></div>'
                    f'<div class="ind-sub">Fed rate &minus; inflation ({cpi_label}) = real rate</div>'
                    f'<div class="ind-chg {tone}"><b>{verdict.upper()}</b></div>'
                    f'<div class="ind-sub">{meaning}<br>'
                    f'{fmt_change("bp", v, prev)} vs previous month</div>', unsafe_allow_html=True)
                continue
            sub = []
            if i.get("slow") and ser is not None:
                sub.append(cb_status(ser))
                sub.append(f"Month: {ser.index[-1]:%b %Y} (World Gold Council, published monthly with a lag)")
            elif i["ticker"] == "REAL" and ser is not None:
                if hist.get("_REAL_DETAIL"):
                    sub.append(hist["_REAL_DETAIL"])
            elif ser is not None and len(ser) > 40:
                year = ser.iloc[-252:]
                sub.append(f"52-week range {year.min():,.2f}{i['unit']} to {year.max():,.2f}{i['unit']}")
                m = ser.iloc[ser.index.get_indexer([ser.index[-1] - pd.Timedelta(days=30)], method="nearest")[0]]
                sub.append(f"1-month change {fmt_change(i['kind'], float(ser.iloc[-1]), float(m))}")
            if i["kind"] == "pts":
                sub.append(f"Regime: {vix_regime(v)}")
            st.markdown(
                f'<div class="ind-name">{i["name"]}</div>'
                f'<div class="ind-val">{v:,.{1 if i["kind"] == "t" else 2}f}{i["unit"]}</div>'
                f'<div class="ind-chg {"up" if up else "down"}">{"▲" if up else "▼"} '
                f'{fmt_change(i["kind"], v, prev)} <span class="muted">{"vs previous report on file" if i.get("slow") else "vs previous close" if i["ticker"] != "REAL" else "vs previous month"}</span></div>'
                f'<div class="ind-sub">{"<br>".join(sub)}</div>', unsafe_allow_html=True)


def indicator_charts(hist: dict, days: int) -> None:
    for col, i, e in arranged([x for x in ALL_IND if x["ticker"] != "MONEYSUP"]):   # that card has its own charts
        with col:
            ser = hist.get(i["ticker"])
            if ser is None or ser.empty:
                st.info(f"No chart data for {i['name']}.")
                continue
            sub = ser[ser.index >= ser.index[-1] - pd.Timedelta(days=max(days, 730 if i.get("slow") else 0))]
            if len(sub) < 2:
                sub = ser
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=sub.index, y=sub.values, mode="lines", name=i["name"],
                                     line=dict(color=i["color"], width=1.8),
                                     hovertemplate="%{y:,.2f}" + i["unit"] + "<extra></extra>"))
            if i["kind"] == "pts":  # reference lines at the usual 'elevated' and 'high stress' levels
                for lvl in (20, 30):
                    fig.add_trace(go.Scatter(x=[sub.index[0], sub.index[-1]], y=[lvl, lvl], mode="lines",
                                             line=dict(color="rgba(127,127,127,.6)", width=1, dash="dot"),
                                             hoverinfo="skip", showlegend=False))
            fig.update_layout(height=IND_HEIGHTS[e["h"]], margin=dict(l=8, r=8, t=8, b=8), showlegend=False,
                              hovermode="x unified")
            st.plotly_chart(fig, config={"displaylogo": False}, key=f"ind_chart_{i['ticker']}")


ind_fragment = st.fragment(run_every=60)(indicator_values) if hasattr(st, "fragment") else indicator_values


@sess_cache(ttl=60, show_spinner=False)
def get_fx_hourly() -> pd.DataFrame:
    tickers = [f"{b}{q}=X" for b, q in FX_PAIRS]
    raw = yf.download(tickers, period="5d", interval="1h", group_by="ticker",
                      progress=False, auto_adjust=True)
    cols = {}
    for b, q in FX_PAIRS:
        try:
            ser = raw[f"{b}{q}=X"]["Close"].dropna()
            if len(ser) > 5:
                cols[f"{b}{q}"] = ser
        except Exception:
            continue
    return pd.DataFrame(cols)


def fx_changes(prices: pd.DataFrame, bars) -> dict:
    """% change of each pair over the last `bars` hourly bars (None = whole 5-day window)."""
    out = {}
    for b, q in FX_PAIRS:
        col = f"{b}{q}"
        if col not in prices:
            continue
        ser = prices[col].dropna()
        n = len(ser) - 1 if bars is None else bars
        if n < 1 or len(ser) <= n:
            continue
        out[(b, q)] = 100 * (float(ser.iloc[-1]) / float(ser.iloc[-1 - n]) - 1)
    return out


def currency_strength(changes: dict) -> pd.Series:
    """Average move of each currency across all its pairs: +change when it is the base
    currency of a pair, -change when it is the quote currency."""
    score = {c: [] for c in FX_CCY}
    for (b, q), r in changes.items():
        score[b].append(r)
        score[q].append(-r)
    return pd.Series({c: sum(v) / len(v) for c, v in score.items() if v}).sort_values()


def chaikin_money_flow(df: pd.DataFrame, n: int):
    """Chaikin Money Flow: volume-weighted position of each close within its day's range,
    from -1 (closing near lows on volume) to +1 (closing near highs on volume)."""
    d = df.tail(n).copy()
    # One abnormal volume day (a contract rollover or data glitch) must not dominate the reading, so each
    # day's volume is capped at 3x the market's typical (median) daily volume of the last 60 days.
    typical = float(df["Volume"].tail(60).median())
    if typical > 0:
        d["Volume"] = d["Volume"].clip(upper=3.0 * typical)
    rng = (d["High"] - d["Low"]).where(d["High"] != d["Low"])
    mfv = (((d["Close"] - d["Low"]) - (d["High"] - d["Close"])) / rng).fillna(0) * d["Volume"]
    vol = float(d["Volume"].sum())
    return float(mfv.sum()) / vol if vol > 0 else None


def flow_label(cmf: float):
    # +/-0.10 are common rules of thumb, not official thresholds
    if cmf >= 0.10:
        return "Inflow", "#1e8e5a"
    if cmf <= -0.10:
        return "Outflow", "#c0392b"
    return "Balanced", "#7a7a7a"


def bar_is_complete(ts, now=None) -> bool:
    """True if the daily bar dated `ts` has finished trading. A bar dated today in New York time is still in
    progress until 17:00 there (after the CME futures close); older bars are complete."""
    try:
        from zoneinfo import ZoneInfo
        now = now or dt.datetime.now(ZoneInfo("America/New_York"))
        day = pd.Timestamp(ts).date()
        return day < now.date() or now.hour >= 17
    except Exception:
        return True


@sess_cache(ttl=300, show_spinner=False)
def get_flow_table() -> pd.DataFrame:
    assets = [(m[0], m[3], "Commodities") for m in MARKETS] + FLOW_EXTRA
    raw = yf.download([a[1] for a in assets], period="3mo", interval="1d", group_by="ticker",
                      progress=False, auto_adjust=True)
    rows = []
    for name, t, grp in assets:
        try:
            d = raw[t][["High", "Low", "Close", "Volume"]].dropna()
            if len(d) < 25:
                continue
            c, v = d["Close"], d["Volume"]
            cmf20, cmf5 = chaikin_money_flow(d, 20), chaikin_money_flow(d, 5)
            if cmf20 is None or cmf5 is None:
                continue
            # volume ratio uses the last COMPLETED day, so a day still in progress (low volume so far) is not
            # compared with full-day averages
            k = -1 if bar_is_complete(d.index[-1]) else -2
            avg_vol = float(v.iloc[k - 20:k].mean())
            rows.append(dict(name=name, group=grp, chg=100 * (float(c.iloc[-1]) / float(c.iloc[-2]) - 1),
                             relvol=float(v.iloc[k]) / avg_vol if avg_vol > 0 else None,
                             cmf20=cmf20, cmf5=cmf5))
        except Exception:
            continue
    return pd.DataFrame(rows)


def flow_panel() -> None:
    view = st.radio("View", ["Currency flows (FX)", "Volume flows (markets)"], horizontal=True, key="flow_view")
    if view.startswith("Currency"):
        win = st.radio("Time window", list(FLOW_WINDOWS), index=2, horizontal=True, key="flow_window")
        try:
            prices = get_fx_hourly()
        except Exception as e:
            st.warning(f"Could not load currency data ({type(e).__name__}). The rest of the dashboard is unaffected.")
            return
        changes = fx_changes(prices, FLOW_WINDOWS[win])
        if len(changes) < 10:
            st.warning("Not enough currency data came back from Yahoo Finance right now. Try again in a minute.")
            return
        strength = currency_strength(changes)
        fig = go.Figure()
        fig.add_trace(go.Bar(x=strength.values, y=list(strength.index), orientation="h",
                             marker_color=["#1e8e5a" if v >= 0 else "#c0392b" for v in strength.values],
                             text=[f"{v:+.2f}%" for v in strength.values], textposition="outside",
                             hovertemplate="%{y}: %{x:+.3f}%<extra></extra>"))
        fig.update_layout(height=330, margin=dict(l=8, r=30, t=8, b=8), showlegend=False,
                          xaxis=dict(ticksuffix="%", zeroline=True))
        left, right = st.columns([3, 2])
        with left:
            st.markdown(f"**Currency strength, last {win}** (average move across each currency's pairs)")
            st.plotly_chart(fig, config={"displaylogo": False}, key="fx_strength_chart")
        with right:
            st.markdown("**Biggest pair moves**")
            rows = ""
            for (b, q), r in sorted(changes.items(), key=lambda kv: -abs(kv[1]))[:10]:
                into, out = (b, q) if r > 0 else (q, b)
                rows += (f'<tr tabindex="0"><td><b>{b}/{q}</b></td><td class="{"up" if r >= 0 else "down"}">{r:+.2f}%</td>'
                         f'<td>into {into} · out of {out}</td></tr>')
            st.markdown('<table class="cot-table flow-sel"><tr><th>Pair</th><th>Change</th><th>Flow signal</th></tr>'
                        f'{rows}</table>', unsafe_allow_html=True)
        strong, weak = strength.index[-1], strength.index[0]
        gap = f"Strongest: **{strong}** ({strength.iloc[-1]:+.2f}%) · Weakest: **{weak}** ({strength.iloc[0]:+.2f}%)."
        for (b, q), r in changes.items():
            if {b, q} == {strong, weak}:
                gap += f" They trade as {b}/{q}, which moved {r:+.2f}% over this window."
        st.markdown(gap)
        st.caption(f"Last updated {pd.Timestamp.now():%H:%M:%S}. Refreshes every 60 s.")
    else:
        grp = st.radio("Group", ["All", "Commodities", "Stocks & bonds", "Crypto"], horizontal=True, key="flow_group")
        try:
            df = get_flow_table()
        except Exception as e:
            st.warning(f"Could not load volume data ({type(e).__name__}). The rest of the dashboard is unaffected.")
            return
        if df.empty:
            st.warning("No volume data came back from Yahoo Finance right now.")
            return
        if grp != "All":
            df = df[df["group"] == grp]
        rows = ""
        for r in df.sort_values("cmf20", ascending=False).itertuples():
            label, color = flow_label(r.cmf20)
            lab5, col5 = flow_label(r.cmf5)
            rv = (f"{r.relvol:.1f}x" + (" &#9888;" if r.relvol > 5 else "")) if r.relvol is not None else "n/a"
            rows += (f'<tr tabindex="0"><td><b>{r.name}</b></td><td>{r.group}</td>'
                     f'<td class="{"up" if r.chg >= 0 else "down"}">{r.chg:+.2f}%</td>'
                     f'<td>{rv}</td>'
                     f'<td><span class="mini"><div style="width:{(r.cmf20 + 1) * 50:.0f}%;background:{color}"></div></span>'
                     f'{r.cmf20:+.2f} <span class="pill" style="background:{color}">{label}</span></td>'
                     f'<td>{r.cmf5:+.2f} <span class="pill" style="background:{col5}">{lab5}</span></td></tr>')
        st.markdown('<table class="cot-table flow-sel"><tr><th>Market</th><th>Group</th><th>1-day change</th>'
                    '<th>Volume vs 20-day avg (last full day)</th><th>Money flow, 20 days</th><th>Money flow, 5 days</th></tr>'
                    f'{rows}</table>', unsafe_allow_html=True)
        st.caption("Money flow = Chaikin Money Flow from daily bars (-1 to +1): positive means closes have been "
                   "near the day's highs on volume (buying pressure), negative the opposite. Inflow/Outflow "
                   "labels use +/-0.10, a common rule of thumb. Futures use front-month volume, which drops "
                   "around contract rollovers and can distort the volume columns. A warning sign next to a volume "
                   "figure means more than 5x the average, which is usually a rollover or data glitch; the flow "
                   "numbers cap each day's volume at 3x the typical level so one such day cannot dominate. The volume "
                   "ratio uses the last completed trading day, not the day still in progress.")


flow_fragment = st.fragment(run_every=60)(flow_panel) if hasattr(st, "fragment") else flow_panel


def reference_levels(close):
    """Reference levels: averages and medians of past prices (not value estimates)."""
    if close is None or len(close) < 150:
        return []
    out = [("200-day avg", float(close.tail(200).mean()))]
    if len(close) >= 200:
        out.append(("1-year avg", float(close.tail(252).mean())))
    span = (close.index[-1] - close.index[0]).days / 365.25
    if span >= 1.5:
        out.append((f"{span:.0f}-year median", float(close.median())))
    return out


# --------------------------------------------------------------------------
# Presentation helpers
# --------------------------------------------------------------------------
def zone_of(rank, cap_t, crowd_t):
    if rank >= crowd_t:
        return "Crowded"
    if rank >= 75:
        return "Overweight"
    if rank > 25:
        return "Neutral"
    if rank > cap_t:
        return "Underweight"
    return "Capitulation"


def header_html(name, group, info):
    d = info["d_rank"]
    return (f'<div class="cot-head"><div><div class="cot-name">{name}</div>'
            f'<div class="cot-sub">{group} · {info["sector"]} · {info["unit"]}</div></div>'
            f'<div><div class="cot-rank-label">POSITIONING RANK</div>'
            f'<div class="cot-rank">{info["rank"]:.0f} / 100</div>'
            f'<div class="cot-delta {"up" if d >= 0 else "down"}">{d:+.1f} pts vs 1 week ago · '
            f'{info["date"]:%Y-%m-%d}</div></div></div>')


def oi_html(info):
    fill = "#c98a1b" if info["oi_pct"] >= 50 else "#7a9a94"
    c = info["oi_chg_4w"]
    return (f'<div class="cot-row"><span>Open interest</span><div class="cot-oi">'
            f'<div class="cot-oi-fill" style="width:{info["oi_pct"]:.0f}%;background:{fill}"></div>'
            f'<i style="left:25%"></i><i style="left:50%"></i><i style="left:75%"></i></div>'
            f'<span class="cot-oi-val">{info["oi_pct"]:.0f}% of range '
            f'<span class="{"up" if c >= 0 else "down"}">{"▲" if c >= 0 else "▼"} {c:+.1f}% 4w</span></span></div>')


def zone_html(info, cap_t, crowd_t):
    rank, active = info["rank"], zone_of(info["rank"], cap_t, crowd_t)
    bounds = [0, cap_t, 25, 75, crowd_t, 100]
    segs = "".join(
        f'<div class="zone{" on" if z == active else ""}" style="width:{bounds[i + 1] - bounds[i]}%;'
        f'background:{ZONE_COLORS[z]}"></div>' for i, z in enumerate(ZONES))
    axis = "".join(f'<span style="left:{v}%">{v:g}</span>' for v in bounds)
    legend = "".join(
        f'<span class="{"on" if z == active else ""}"><b style="background:{ZONE_COLORS[z]}"></b>{z}</span>'
        for z in ZONES) + '<span><u></u>Average</span>'
    pos = min(max(rank, 0.3), 99.7)
    side = "l" if rank < 25 else "r" if rank > 75 else "c"   # near the ends the tag hangs off the marker instead of drifting away from it
    return (f'<div class="cot-box"><div class="cot-box-title">Positioning range</div>'
            f'<div class="zwrap"><div class="zonebar">{segs}</div>'
            f'<div class="zavg" style="left:{info["avg"]:.1f}%"></div>'
            f'<div class="zmark" style="left:{min(max(rank, 0.3), 99.7):.1f}%"></div>'
            f'<div class="ztag {side}" style="left:{pos:.1f}%;--zc:{ZONE_COLORS[active]}">'
            f'Now: {active} · {rank:.0f}</div><div class="zaxis">{axis}</div></div>'
            f'<div class="zleg">{legend}</div></div>')


def stats_html(info):
    def arrow(v):
        return f'<span class="{"up" if v >= 0 else "down"}">{"▲" if v >= 0 else "▼"} {v:+.1f}%</span>'
    return (
        '<div class="stats">'
        '<div class="stat"><div class="stat-label">Longs vs shorts (share · weekly change)</div>'
        f'<div class="ls"><span>Longs</span><span><b>{info["long_share"]:.0f}%</b> {arrow(info["long_chg"])}</span></div>'
        f'<div class="ls"><span>Shorts</span><span><b>{info["short_share"]:.0f}%</b> {arrow(info["short_chg"])}</span></div></div>'
        '<div class="stat"><div class="stat-label">Avg weekly change in net % OI (12w)</div>'
        f'<div class="stat-value">{info["avg_chg_12w"]:+.2f} pp</div></div>'
        '<div class="stat"><div class="stat-label">Weeks with higher positioning (of prior 12)</div>'
        f'<div class="stat-value">{info["higher_12w"]} of 12</div></div>'
        '<div class="stat"><div class="stat-label">Crowd level (net % of open interest)</div>'
        f'<div class="stat-value">{info["crowd"]:+.1f}%</div></div></div>')


def make_chart(info, price, show_price, cap_t, crowd_t):
    s = info["series"]
    x0, x1 = s.index[0], s.index[-1]
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=s.index, y=s["rank"], mode="lines+markers", name="Net position",
        line=dict(color="#2a9d8f", width=1.6, dash="dot"), marker=dict(size=5),
        hovertemplate="%{y:.0f}/100<extra>Net position</extra>"))

    def hline(y, name, color, dash):
        fig.add_trace(go.Scatter(x=[x0, x1], y=[y, y], mode="lines", name=name,
                                 line=dict(color=color, width=1.2, dash=dash), hoverinfo="skip"))
    hline(crowd_t, "Crowded", "#c0392b", "dash")
    hline(info["avg"], "Average", "#d98e04", "dash")
    hline(cap_t, "Capitulation", "#3b6fb6", "dash")
    if info["flat"] is not None and 0 <= info["flat"] <= 100:
        hline(info["flat"], "Flat (net = 0)", "#8a8a8a", "dot")
    if show_price and price is not None and len(price):
        p = price[price.index >= x0 - pd.Timedelta(days=7)]
        fig.add_trace(go.Scatter(x=p.index, y=p.values, mode="lines", name="Price (right axis)",
                                 yaxis="y2", line=dict(color="rgba(90,130,200,.6)", width=1.2)))
        fig.update_layout(yaxis2=dict(overlaying="y", side="right", showgrid=False, tickmode="auto", nticks=6))
    fig.update_layout(
        height=340, margin=dict(l=8, r=8, t=8, b=8), hovermode="x unified",
        yaxis=dict(range=[-3, 103], ticksuffix="%"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="center", x=0.5))
    return fig


def price_line(name, unit, refs):
    price = chg = None
    if HAVE_YF:
        try:
            q = get_quotes()
            if name in q.index:
                price, chg = float(q.loc[name, "price"]), float(q.loc[name, "chg"])
        except Exception:
            pass
    if price is None:
        st.markdown('<div class="cot-price muted">Live price unavailable.</div>', unsafe_allow_html=True)
        return

    def vs(ref):
        return f"{100 * (price / ref - 1):+.1f}%"
    cls = "up" if chg >= 0 else "down"
    parts = [f'<b>{price:,.2f}</b> <span class="{cls}">{"▲" if chg >= 0 else "▼"} {chg:+.2f}%</span> '
             f'<span class="muted">{unit} · {pd.Timestamp.now():%H:%M:%S}</span>']
    if refs:
        parts.append('<span class="muted">Reference levels (price vs level):</span> ' +
                     " · ".join(f"{lab} {val:,.2f} ({vs(val)})" for lab, val in refs))
    st.markdown('<div class="cot-price">' + "<br>".join(parts) + "</div>", unsafe_allow_html=True)


price_fragment = st.fragment(run_every=60)(price_line) if hasattr(st, "fragment") else price_line

# --------------------------------------------------------------------------
# TRADE SETUPS: scans every market for several signals lining up at once
# --------------------------------------------------------------------------
TS_CSS = """
<style>
.ts-table{width:100%;border-collapse:collapse;font-size:.82rem}
.ts-table th{font-size:.68rem;letter-spacing:.1em;text-transform:uppercase;opacity:.6;text-align:left;
  padding:6px 8px;border-bottom:1px solid rgba(127,127,127,.35)}
.ts-table td{padding:8px;border-bottom:1px solid rgba(127,127,127,.18);vertical-align:top}
.ts-pill{display:inline-block;color:#fff;font-size:.7rem;font-weight:700;border-radius:5px;padding:1px 8px}
.ts-long{background:#1f9d55}.ts-short{background:#c0392b}.ts-gradeA{background:#b8860b}.ts-gradeB{background:#6b7280}
.ts-why{font-size:.72rem;opacity:.85;line-height:1.5}.ts-ok{color:#1f9d55}.ts-no{opacity:.45}
.ts-muted{opacity:.65}.ts-big{font-size:1.9rem;font-weight:800}
.ts-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:14px;margin:.4rem 0 1rem}
.ts-grid-s{grid-template-columns:repeat(auto-fill,minmax(205px,1fr))}
@media(max-width:480px){.ts-grid-s{grid-template-columns:1fr 1fr;gap:10px}.ts-mini{padding:10px 8px}}
.ts-card{background:#0f172a;color:#e2e8f0;border:1px solid #1e293b;border-radius:14px;padding:14px 16px}
.ts-card.ts-b{border-top:3px solid #22c55e}.ts-card.ts-s{border-top:3px solid #ef4444}
.ts-top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.ts-name{font-weight:800;font-size:1.05rem}.ts-sub{font-size:.74rem;color:#94a3b8;margin-top:2px}
.ts-ring{--c:#22c55e;width:50px;height:50px;border-radius:50%;flex:none;display:grid;place-items:center;
  background:conic-gradient(var(--c) calc(var(--p)*1%),#1e293b 0)}
.ts-ring span{width:38px;height:38px;border-radius:50%;background:#0f172a;display:grid;place-items:center;
  font-weight:800;font-size:.85rem}
.ts-sig{display:flex;align-items:center;gap:10px;margin:10px 0 8px}
.ts-sig .ts-price{font-size:1.25rem;font-weight:800}
.ts-levels{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;font-size:.82rem;font-weight:700}
.ts-levels span{display:block;font-size:.62rem;letter-spacing:.08em;text-transform:uppercase;color:#94a3b8;font-weight:600}
.ts-card details{margin-top:10px;font-size:.74rem;color:#cbd5e1}.ts-card summary{cursor:pointer;color:#94a3b8}
.ts-card .ts-ok{color:#4ade80}.ts-card .ts-no{color:#64748b}
.ts-mini{background:#0f172a;color:#e2e8f0;border:1px solid #1e293b;border-radius:14px;padding:12px 14px;text-align:center}
.ts-mini .ts-name{font-size:.95rem;text-align:left}.ts-mini .ts-row{display:flex;justify-content:space-between;align-items:baseline}
.ts-up{color:#4ade80}.ts-dn{color:#f87171}.ts-neu{color:#fbbf24}
.ts-lab{font-weight:800;font-size:1rem;margin-top:-2px}.ts-cnt{font-size:.7rem;color:#94a3b8}
.ts-why-d{margin-top:8px;text-align:left;font-size:.74rem;color:#cbd5e1;line-height:1.55}.ts-why-d summary{cursor:pointer;color:#94a3b8}
.ts-mini .ts-no{color:#fb7185!important}.ts-mini .ts-ok{color:#4ade80!important}.ts-mini .ts-neu{color:#fbbf24}
.stTabs [data-baseweb="tab-list"]{gap:6px;overflow-x:auto}.stTabs [data-baseweb="tab"]{font-weight:700;padding:8px 14px;white-space:nowrap}
.ts-h{font-size:.72rem;letter-spacing:.12em;text-transform:uppercase;opacity:.65;margin:.9rem 0 .2rem;font-weight:700}
</style>
"""


TS_UNIVERSE, TS_SECTORS = eng.UNIVERSE, eng.SECTORS
ts_px = eng.px


@sess_cache(ttl=300, show_spinner="Loading prices for every market...")
def ts_get_prices(tickers: tuple) -> dict:
    return eng.get_prices(tickers)


@sess_cache(ttl=3600, show_spinner=False)
def ts_get_cot() -> dict:
    """Funds' (managed money) positioning rank and its change over about 2 weeks, from the CFTC data above."""
    grp, _ = get_group("Managed Money", 2)
    out = {}
    for name, i in grp.items():
        s = i["series"]["rank"]
        j = s.index.get_indexer([s.index[-1] - pd.Timedelta(days=14)], method="nearest")[0]
        out[name] = dict(rank=float(i["rank"]), d_rank_2w=float(s.iloc[-1] - s.iloc[j]), date=i["date"])
    return out


# --------------------------------------------------------------------------
# Prices and indicators
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The rules
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Track record (price and flow part only)
# --------------------------------------------------------------------------


def ts_gauge(net: float) -> str:
    """Half-circle gauge from bearish (left, red) to bullish (right, green) with a needle."""
    import math
    cx, cy, r = 70, 68, 54
    cols = ["#ef4444", "#f97316", "#eab308", "#84cc16", "#22c55e"]
    arcs = []
    for k, col in enumerate(cols):
        a1, a2 = math.radians(180 - k * 36), math.radians(180 - (k + 1) * 36 + 1.5)
        x1, y1, x2, y2 = cx + r * math.cos(a1), cy - r * math.sin(a1), cx + r * math.cos(a2), cy - r * math.sin(a2)
        arcs.append(f'<path d="M{x1:.1f} {y1:.1f} A{r} {r} 0 0 1 {x2:.1f} {y2:.1f}" stroke="{col}" stroke-width="9" '
                    f'fill="none" stroke-linecap="butt"/>')
    th = math.radians(180 - (net + 1) / 2 * 180)
    nx, ny = cx + (r - 10) * math.cos(th), cy - (r - 10) * math.sin(th)
    return (f'<svg viewBox="0 0 140 80" width="132" height="76">{"".join(arcs)}'
            f'<line x1="{cx}" y1="{cy}" x2="{nx:.1f}" y2="{ny:.1f}" stroke="#f8fafc" stroke-width="3" stroke-linecap="round"/>'
            f'<circle cx="{cx}" cy="{cy}" r="5" fill="#f8fafc"/></svg>')


def ts_tone(label: str) -> str:
    return "ts-up" if "ullish" in label else "ts-dn" if "earish" in label else "ts-neu"


def ts_mini_card(o: dict) -> str:
    chg_cls = "ts-up" if o["chg"] >= 0 else "ts-dn"
    why = "<br>".join(f'<span class="{"ts-ok" if v > 0 else "ts-no" if v < 0 else "ts-neu"}">'
                      f'{"&#9650;" if v > 0 else "&#9660;" if v < 0 else "&#9679;"} {t}</span>' for t, v in o.get("items", []))
    return (f'<div class="ts-mini"><div class="ts-row"><span class="ts-name">{o["name"]}</span>'
            f'<span class="{chg_cls}" style="font-size:.78rem;font-weight:700">{o["chg"]:+.2f}%</span></div>'
            f'<div class="ts-row"><span class="ts-sub">{ts_px(o["price"])}</span></div>'
            f'{ts_gauge(o["net"])}<div class="ts-lab {ts_tone(o["label"])}">{o["label"]}</div>'
            f'<div class="ts-cnt">{o["bull"]} bullish &middot; {o["bear"]} bearish &middot; of {o["total"]} indicators</div>'
            f'<details class="ts-why-d"><summary>Why: see each indicator</summary>{why}</details></div>')


def ts_watch_load() -> list:
    names = []
    try:
        v = st.query_params.get("watch")
        if isinstance(v, str):
            names = [x for x in v.split("|") if x]
    except Exception:
        pass
    if not names:
        try:
            names = json.loads(Path("watchlist.json").read_text())
        except Exception:
            names = ["Gold", "S&P 500", "Bitcoin"]
    return names


def ts_watch_save(names: list) -> None:
    try:
        st.query_params["watch"] = "|".join(names)
    except Exception:
        pass
    if st.session_state.get("acc_role") == "member":
        return                      # followers only change their own view, never the saved default
    try:
        Path("watchlist.json").write_text(json.dumps(names))
    except Exception:
        pass


def ts_panel(p: dict) -> None:
    tickers = tuple(m["ticker"] for m in TS_UNIVERSE if m["sector"] in p["sectors"])
    prices = ts_get_prices(tickers)
    if not prices:
        st.error("No price data could be loaded (Yahoo Finance unreachable). Check your internet connection.")
        return
    cot = ts_get_cot()
    if not cot:
        st.warning("CFTC positioning data could not be loaded, so the outlook uses price and money flow only.")
    outs = eng.outlooks(prices, cot, p["completed_only"])

    # -- market outlook: every scanned market, grouped by sector
    pool = [o for o in outs.values() if o["sector"] in p["sectors"]]
    nb = sum("ullish" in o["label"] for o in pool)
    nr = sum("earish" in o["label"] for o in pool)
    st.markdown('<div class="ts-h">Market outlook &middot; all scanned markets</div>', unsafe_allow_html=True)
    if pool:
        st.markdown(f'<span class="ts-big">{len(pool)}</span> <span class="ts-muted">markets &middot; {nb} bullish or leaning '
                    f'bullish &middot; {nr} bearish or leaning bearish &middot; {len(pool) - nb - nr} neutral</span>',
                    unsafe_allow_html=True)
        view = st.radio("Show markets that are", ["All", "Bullish", "Bearish", "Neutral"], horizontal=True)
        keep = {"All": lambda o: True, "Bullish": lambda o: "ullish" in o["label"],
                "Bearish": lambda o: "earish" in o["label"], "Neutral": lambda o: o["label"] == "Neutral"}[view]
        for sec in TS_SECTORS:
            grp = sorted((o for o in pool if o["sector"] == sec and keep(o)), key=lambda o: (-o["net"], o["name"]))
            if grp:
                st.markdown(f'<div class="ts-sub" style="margin-top:.6rem;font-weight:700">{sec} &middot; {len(grp)}</div>'
                            '<div class="ts-grid ts-grid-s">' + "".join(ts_mini_card(o) for o in grp) + "</div>",
                            unsafe_allow_html=True)
        st.caption("Each gauge counts how many of up to 9 simple indicators (trend, momentum, money flow, funds) lean "
                   "bullish or bearish; open 'Why' on a card to see them. Strongest first within each sector. It "
                   "describes current conditions, not a forecast.")
    else:
        st.info("No market data for the selected sectors.")

    # -- watchlist
    st.markdown('<div class="ts-h">My watchlist</div>', unsafe_allow_html=True)
    all_names = sorted(outs)
    default = [n for n in ts_watch_load() if n in outs]
    picked = st.multiselect("Markets to watch", all_names, default=default)
    if picked != default:
        ts_watch_save(picked)
    if picked:
        st.markdown('<div class="ts-grid ts-grid-s">' + "".join(ts_mini_card(outs[n]) for n in picked) + "</div>", unsafe_allow_html=True)
    else:
        st.caption("Pick markets above to keep them in view here. The list is remembered in this page's address.")
    st.caption(f"Last checked {dt.datetime.now():%H:%M:%S}. Prices: Yahoo Finance (delayed). Positioning: CFTC, "
               "managed money, updated twice a week.")


ts_frag = st.fragment(run_every=120)(ts_panel) if hasattr(st, "fragment") else ts_panel


# ==========================================================================
# Access control (free 7-day trial, then a one-person access code), the admin panel,
# and the Daily updates tab. Everything that is saved lives in one store: a Google Sheet when
# it is connected, otherwise files next to the dashboard.
# ==========================================================================
import hashlib
import hmac
import html as _html
import math
import secrets as _secrets
import time

ACC_TRIAL_DAYS = 7
ACC_USER_COLS = ["email", "name", "first_seen", "member_until", "status"]
ACC_CODE_COLS = ["cid", "hash", "note", "days", "created", "redeemed_by", "redeemed_at", "expires_at", "status"]
DU_STATUS = ["Open", "Update", "Closed", "Note"]
DU_COLORS = {"Open": "#2e8b57", "Update": "#d98e04", "Closed": "#6b7280", "Note": "#3b6fb6"}
DU_PKT = dt.timezone(dt.timedelta(hours=5))
DU_POST_COLS = ["id", "created", "market", "status", "title", "note", "image"]
DU_IMG_COLS = ["ref", "part", "data"]
DU_TABLES = {"posts": DU_POST_COLS, "users": ACC_USER_COLS, "codes": ACC_CODE_COLS, "settings": ["key", "value"]}
DU_FILES = {"posts": "daily_updates.csv", "users": "users.csv", "codes": "codes.csv", "settings": "settings.csv"}
DU_MAX_IMAGE = 5 * 1024 * 1024
DU_CHUNK = 45000          # a Google Sheets cell holds at most 50,000 characters
DISCLAIMER = ("Educational information only. Nothing here is investment advice, a recommendation, or a signal to buy or sell. "
              "No result is guaranteed, and trading carries a risk of loss.")


def du_secret(key: str, default=None):
    """A setting from Streamlit secrets (online) or an environment variable (on your PC)."""
    try:
        v = st.secrets[key]
        return v if v not in (None, "") else default
    except Exception:
        return os.environ.get(key.upper(), default)


def du_flag(key: str) -> bool:
    return str(du_secret(key, "")).strip().lower() in ("1", "true", "yes", "on")


def du_hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode("utf-8")).hexdigest()


def acc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def acc_iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def acc_parse(s):
    try:
        t = dt.datetime.fromisoformat(str(s))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


# ---------------------------------------------------------------- storage ----
class DuLocalStore:
    """Keeps everything in files next to the dashboard (daily_updates.csv, users.csv, codes.csv, update_images/).
    Fine on your own PC. On the free Streamlit hosting these files are lost whenever the app restarts."""
    label = "files on this computer"
    persistent = False

    def __init__(self):
        self.base = Path(".")
        self.img = self.base / "update_images"

    def _read(self, name, cols):
        f = self.base / name
        if not f.exists():
            return []
        d = pd.read_csv(f, dtype=str).fillna("")
        for c in cols:
            if c not in d.columns:
                d[c] = ""
        return d[cols].to_dict("records")

    def _write(self, name, cols, rows):
        pd.DataFrame(rows, columns=cols).to_csv(self.base / name, index=False)

    # generic table access (posts, users, codes)
    def rows(self, t):
        return self._read(DU_FILES[t], DU_TABLES[t])

    def append(self, t, row):
        rs = self.rows(t)
        rs.append({c: str(row.get(c, "")) for c in DU_TABLES[t]})
        self._write(DU_FILES[t], DU_TABLES[t], rs)

    def update(self, t, key, val, fields):
        rs = self.rows(t)
        for r in rs:
            if r[key] == val:
                r.update({k: str(v) for k, v in fields.items()})
        self._write(DU_FILES[t], DU_TABLES[t], rs)

    def delete(self, t, key, val):
        self._write(DU_FILES[t], DU_TABLES[t], [r for r in self.rows(t) if r[key] != val])

    # Daily updates
    def posts(self):
        return sorted(self.rows("posts"), key=lambda r: r["created"], reverse=True)

    def add_post(self, market, status, title, note, image_bytes=None, image_ext="png"):
        pid = _secrets.token_hex(4)
        ref = ""
        if image_bytes:
            self.img.mkdir(exist_ok=True)
            ref = f"{pid}.{image_ext}"
            (self.img / ref).write_bytes(image_bytes)
        self.append("posts", dict(id=pid, created=dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
                                  market=market, status=status, title=title, note=note, image=ref))

    def delete_post(self, pid):
        self.delete("posts", "id", pid)

    def image(self, ref):
        f = self.img / ref
        return f.read_bytes() if ref and f.exists() else None


def du_shrink(image_bytes: bytes) -> bytes:
    """Screenshots are shrunk to a JPEG of about 1400 px wide so that they fit in the sheet."""
    from PIL import Image
    im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    if im.width > 1400:
        im = im.resize((1400, int(im.height * 1400 / im.width)))
    for q in (78, 65, 50, 40):
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=q, optimize=True)
        if out.tell() <= 380_000:
            break
    return out.getvalue()


class DuSheetsStore(DuLocalStore):
    """Keeps everything in a Google Sheet (worksheets 'posts', 'users', 'codes', 'images') through a service account.
    Screenshots are stored in the sheet as text, so no Google Drive is needed. Data survives app restarts."""
    label = "your Google Sheet"
    persistent = True

    def __init__(self, info: dict, sheet_id: str):
        import gspread
        from google.oauth2.service_account import Credentials
        creds = Credentials.from_service_account_info(dict(info), scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.sh = gspread.authorize(creds).open_by_key(sheet_id)
        self.ws = {t: self._ws(t, cols) for t, cols in DU_TABLES.items()}
        self.ws_img = self._ws("images", DU_IMG_COLS)

    def _ws(self, title, cols):
        try:
            ws = self.sh.worksheet(title)
        except Exception:
            ws = self.sh.add_worksheet(title=title, rows=1000, cols=len(cols))
        if ws.row_values(1) != cols:
            ws.update(values=[cols], range_name="A1")
        return ws

    @staticmethod
    def _records(ws):
        # numericise_ignore keeps ids such as 00123456 as text instead of turning them into numbers
        return ws.get_all_records(default_blank="", numericise_ignore=["all"])

    def rows(self, t):
        return [{c: str(r.get(c, "")) for c in DU_TABLES[t]} for r in self._records(self.ws[t])]

    def append(self, t, row):
        self.ws[t].append_row([str(row.get(c, "")) for c in DU_TABLES[t]], value_input_option="RAW")

    def update(self, t, key, val, fields):
        cols = DU_TABLES[t]
        for i, r in enumerate(self._records(self.ws[t]), start=2):
            if str(r.get(key)) == val:
                new = [str(fields.get(c, r.get(c, ""))) for c in cols]
                self.ws[t].update(values=[new], range_name=f"A{i}", value_input_option="RAW")
                return

    def delete(self, t, key, val):
        for i, r in enumerate(self._records(self.ws[t]), start=2):
            if str(r.get(key)) == val:
                self.ws[t].delete_rows(i)
                return

    def add_post(self, market, status, title, note, image_bytes=None, image_ext="png"):
        import base64
        pid = _secrets.token_hex(4)
        ref = ""
        if image_bytes:
            b64 = base64.b64encode(du_shrink(image_bytes)).decode("ascii")
            parts = [b64[i:i + DU_CHUNK] for i in range(0, len(b64), DU_CHUNK)]
            self.ws_img.append_rows([[pid, str(k), c] for k, c in enumerate(parts)], value_input_option="RAW")
            ref = pid
        self.append("posts", dict(id=pid, created=dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
                                  market=market, status=status, title=title, note=note, image=ref))

    def delete_post(self, pid):
        for r in self.rows("posts"):
            if r["id"] == pid and r["image"]:
                rows = [i for i, v in enumerate(self.ws_img.get_all_values(), start=1) if i > 1 and v and v[0] == r["image"]]
                if rows:
                    self.ws_img.delete_rows(min(rows), max(rows))
        self.delete("posts", "id", pid)

    def all_images(self) -> dict:
        """Every screenshot in one read, as {post id: image bytes}."""
        import base64
        parts = {}
        for v in self.ws_img.get_all_values()[1:]:
            if len(v) >= 3 and v[0]:
                parts.setdefault(v[0], []).append((int(v[1]), v[2]))
        return {ref: base64.b64decode("".join(c for _, c in sorted(p))) for ref, p in parts.items()}

    def image(self, ref):
        return self.all_images().get(ref) if ref else None


@st.cache_resource(show_spinner=False)
def du_store():
    """Google Sheet if its settings are present, otherwise files on this computer."""
    info, sheet_id = du_secret("gcp_service_account"), du_secret("updates_sheet_id")
    if info and sheet_id:
        try:
            return DuSheetsStore(info, sheet_id), ""
        except Exception as e:
            return DuLocalStore(), f"Could not connect to Google ({type(e).__name__}: {str(e)[:120]}). Using local files instead."
    return DuLocalStore(), ""


@st.cache_data(ttl=600, show_spinner=False)
def du_images_all():
    """All screenshots at once (one read of the sheet), so that a page of posts does not hit Google once per image."""
    store = du_store()[0]
    return store.all_images() if hasattr(store, "all_images") else {}


def du_image(ref):
    store = du_store()[0]
    if hasattr(store, "all_images"):
        return du_images_all().get(ref)
    return store.image(ref)


@st.cache_data(ttl=30, show_spinner=False)
def acc_users_cached():
    return du_store()[0].rows("users")


# ------------------------------------------------------------ access rules ----
def acc_state(u: dict, now: dt.datetime):
    """The access state of one user: ('trial'|'member', days left) when allowed, otherwise
    ('trial_ended'|'sub_ended'|'blocked', 0)."""
    if u.get("status") == "blocked":
        return "blocked", 0
    until = acc_parse(u.get("member_until"))
    if until is not None:
        if until > now:
            return "member", max(1, math.ceil((until - now).total_seconds() / 86400))
        return "sub_ended", 0
    start = acc_parse(u.get("first_seen")) or now
    end = start + dt.timedelta(days=ACC_TRIAL_DAYS)
    if now < end:
        return "trial", max(1, math.ceil((end - now).total_seconds() / 86400))
    return "trial_ended", 0


def acc_get_or_create(store, email: str, name: str, now: dt.datetime) -> dict:
    email = email.strip().lower()
    for r in acc_users_cached():
        if r["email"] == email:
            return r
    for r in store.rows("users"):            # not in the cache yet: look again before creating a new trial
        if r["email"] == email:
            acc_users_cached.clear()
            return r
    row = dict(email=email, name=name or "", first_seen=acc_iso(now), member_until="", status="")
    store.append("users", row)
    acc_users_cached.clear()
    return row


def acc_new_code(store, note: str, days: int, now: dt.datetime) -> str:
    code = "-".join(_secrets.token_hex(2).upper() for _ in range(3))
    store.append("codes", dict(cid=_secrets.token_hex(4), hash=du_hash(code), note=note, days=int(days),
                               created=acc_iso(now), redeemed_by="", redeemed_at="", expires_at="", status=""))
    return code


def acc_redeem(store, email: str, code: str, now: dt.datetime):
    """One code works for one account only: the first account that enters it keeps it."""
    email = email.strip().lower()
    h = du_hash(code)
    row = next((r for r in store.rows("codes") if hmac.compare_digest(r["hash"], h)), None)
    if row is None:
        return False, "That code is not valid."
    if row["status"] == "revoked":
        return False, "This code has been cancelled."
    if row["redeemed_by"] and row["redeemed_by"] != email:
        return False, "This code is already in use on another account."
    exp = acc_parse(row["expires_at"])
    if row["redeemed_by"] == email:
        if exp and exp > now:
            return True, "This code is already active on your account."
        return False, "This code has expired."
    user = next((u for u in store.rows("users") if u["email"] == email), None)
    base = now
    cur = acc_parse(user["member_until"]) if user else None
    if cur and cur > now:
        base = cur                              # a new code adds to the time that is left
    new_end = base + dt.timedelta(days=int(row["days"]))
    store.update("codes", "cid", row["cid"], dict(redeemed_by=email, redeemed_at=acc_iso(now), expires_at=acc_iso(new_end)))
    check = next((r for r in store.rows("codes") if r["cid"] == row["cid"]), None)
    if not check or check["redeemed_by"] != email:  # someone else took it at the same moment
        return False, "This code is already in use on another account."
    store.update("users", "email", email, dict(member_until=acc_iso(new_end)))
    acc_users_cached.clear()
    return True, f"Code accepted. Your access runs until {new_end.astimezone(DU_PKT):%d %b %Y}."


def acc_admins() -> set:
    v = du_secret("admin_emails", "")
    items = v if isinstance(v, (list, tuple)) else str(v).split(",")
    return {str(x).strip().lower() for x in items if str(x).strip()}


def _asset(name: str):
    """Path of a picture that sits next to this file, or None if it is not there."""
    try:
        base = Path(__file__).resolve().parent
    except Exception:
        base = Path(".")
    for d in (base, Path(".")):
        if (d / name).exists():
            return str(d / name)
    return None


def show_logo(width: int = 96) -> None:
    f = _asset("logo.png")
    if f:
        st.image(f, width=width)


HIDE_SIDEBAR_CSS = """<style>
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"], [data-testid="collapsedControl"],
[data-testid="stSidebarCollapseButton"] {display:none !important;}
</style>"""

FAB_CSS = """<style>
.st-key-fab_refresh {position:fixed; right:18px; bottom:20px; z-index:99999; width:auto !important;}
.st-key-fab_refresh button {border-radius:999px; padding:.55rem 1.05rem; font-weight:700;
    box-shadow:0 4px 14px rgba(0,0,0,.35); border:1px solid rgba(255,255,255,.25);}
@media (max-width:640px){ .st-key-fab_refresh {right:12px; bottom:14px;} }
</style>"""


def acc_auth_check() -> None:
    """Shown only when the secret auth_debug = true. Says what is wrong with the sign-in settings, never shows secrets."""
    with st.expander("Sign-in check (author only; remove auth_debug when done)", expanded=True):
        rows = []
        def row(name, ok, note=""):
            rows.append(("OK  " if ok else "FIX ") + name + (": " + note if note else ""))
        row("Streamlit version", hasattr(st, "login"), getattr(st, "__version__", "?") + " (needs 1.42 or newer)")
        try:
            import authlib
            row("Authlib installed", True, getattr(authlib, "__version__", ""))
        except Exception as e:
            row("Authlib installed", False, "missing - add Authlib to requirements.txt and reboot")
        try:
            a = dict(st.secrets.get("auth", {}) or {})
        except Exception:
            a = {}
        row("[auth] section found", bool(a), "" if a else "none of the [auth] lines were read; check the heading is exactly [auth]")
        for k in ("redirect_uri", "cookie_secret", "client_id", "client_secret", "server_metadata_url"):
            v = str(a.get(k, "") or "")
            row("auth." + k, bool(v.strip()) and v == v.strip(),
                "missing or empty" if not v.strip() else ("has a space before/after it" if v != v.strip() else str(len(v)) + " characters"))
        ru = str(a.get("redirect_uri", "") or "")
        row("redirect_uri ends with /oauth2callback and has no extra slash", ru.endswith("/oauth2callback"), ru)
        row("redirect_uri starts with https://", ru.startswith("https://"))
        cid = str(a.get("client_id", "") or "")
        row("client_id ends with .apps.googleusercontent.com", cid.endswith(".apps.googleusercontent.com"))
        row("cookie_secret is long enough (20+)", len(str(a.get("cookie_secret", "") or "")) >= 20)
        smu = str(a.get("server_metadata_url", "") or "")
        row("server_metadata_url is the Google address", smu == "https://accounts.google.com/.well-known/openid-configuration", smu)
        try:
            r = requests.get(smu or "https://accounts.google.com/.well-known/openid-configuration", timeout=10)
            row("server can read Google's sign-in settings", r.status_code == 200, "HTTP " + str(r.status_code))
        except Exception as e:
            row("server can read Google's sign-in settings", False, type(e).__name__)
        row("Google Sheet id present", bool(str(du_secret("updates_sheet_id") or "").strip()))
        row("gcp_service_account present", bool(du_secret("gcp_service_account")))
        st.code("\n".join(rows))


def access_gate() -> None:
    """Runs first. With require_login on, nothing else is shown until the person has signed in with Google and
    is inside their free trial or has a valid code. Sets st.session_state['acc_role'] to 'admin', 'member', or
    None when sign-in is switched off (as on your own PC)."""
    if not du_flag("require_login"):
        st.session_state["acc_role"] = None
        return
    if not hasattr(st, "login") or not du_secret("auth"):
        show_logo(110)
        st.title("Commodity Positioning Monitor")
        st.error("Sign-in is switched on but not set up yet. The author needs to add the Google sign-in settings "
                 "(see ACCESS_SETUP.md).")
        if du_flag("auth_debug"):
            acc_auth_check()
        st.stop()
    if not getattr(st.user, "is_logged_in", False):
        show_logo(110)
        st.title("Commodity Positioning Monitor")
        st.write(f"Sign in with your Google account to start your free {ACC_TRIAL_DAYS}-day trial, or to use your access code.")
        st.button("Sign in with Google", on_click=st.login, type="primary")
        if du_flag("auth_debug"):
            acc_auth_check()
        st.caption(DISCLAIMER)
        st.stop()
    email = str(getattr(st.user, "email", "") or "").strip().lower()
    verified = getattr(st.user, "email_verified", True)
    if not email or verified is False:
        show_logo(110)
        st.title("Commodity Positioning Monitor")
        st.error("Your Google account has no verified email address, so it cannot be used here.")
        st.button("Sign out", on_click=st.logout)
        st.stop()
    name = str(getattr(st.user, "name", "") or "")
    st.session_state["acc_email"] = email
    if email in acc_admins():
        st.session_state["acc_role"] = "admin"
        st.sidebar.caption(f"Signed in as {email} (author)")
        st.sidebar.button("Sign out", on_click=st.logout, key="acc_out")
        return
    store = du_store()[0]
    now = acc_now()
    user = acc_get_or_create(store, email, name, now)
    state, left = acc_state(user, now)
    if state in ("trial", "member"):
        st.session_state["acc_role"] = "member"
        st.markdown(HIDE_SIDEBAR_CSS, unsafe_allow_html=True)     # settings are for the author only
        what = (f"Free trial: {left} day{'s' if left != 1 else ''} left" if state == "trial"
                else f"Access active: {left} day{'s' if left != 1 else ''} left")
        c_a, c_b = st.columns([6, 1])
        c_a.caption(f"Signed in as {email} · {what}")
        c_b.button("Sign out", on_click=st.logout, key="acc_out")
        if state == "trial" and left <= 2:
            st.warning(f"Your free trial ends in {left} day{'s' if left != 1 else ''}. "
                       "Ask the author for an access code to keep going.")
        elif state == "member" and left <= 3:
            st.warning(f"Your access ends in {left} day{'s' if left != 1 else ''}. Ask the author for a new code to extend it.")
        return
    # locked
    st.session_state["acc_role"] = None
    show_logo(110)
    st.title("Commodity Positioning Monitor")
    msg = {"trial_ended": "Your free trial has ended.", "sub_ended": "Your subscription has ended.",
           "blocked": "Your access has been turned off."}[state]
    st.error(msg)
    st.write(du_secret("contact_text", "To continue, contact the author to get an access code."))
    if state != "blocked":
        with st.form("acc_code"):
            code = st.text_input("Access code")
            go_ = st.form_submit_button("Unlock")
        if go_ and code.strip():
            tries = st.session_state.get("acc_tries", 0)
            if tries >= 5:
                st.error("Too many wrong codes. Reload the page and try again later.")
            else:
                ok, text = acc_redeem(store, email, code, now)
                if ok:
                    st.rerun()
                st.session_state["acc_tries"] = tries + 1
                time.sleep(1)
                st.error(text)
    st.caption(f"Signed in as {email}")
    st.button("Sign out", on_click=st.logout, key="acc_out2")
    st.caption(DISCLAIMER)
    st.stop()


# --------------------------------------------------------------- admin tab ----
def acc_status_text(u: dict, now: dt.datetime) -> str:
    s, left = acc_state(u, now)
    return {"trial": f"Trial, {left} day(s) left", "member": f"Active, {left} day(s) left",
            "trial_ended": "Trial ended", "sub_ended": "Subscription ended", "blocked": "Blocked"}[s]


def acc_admin_panel() -> None:
    st.subheader("Admin")
    store, warn = du_store()
    if warn:
        st.warning(warn)
    if not store.persistent:
        st.warning("Users and codes are saved as files here. On the free online hosting they are erased whenever the app "
                   "restarts, so trials would start again and codes would be forgotten. Connect the Google Sheet "
                   "(ACCESS_SETUP.md) before you invite anyone.")
    now = acc_now()
    users, codes = store.rows("users"), store.rows("codes")
    states = [acc_state(u, now)[0] for u in users]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("People signed up", len(users))
    c2.metric("In free trial", states.count("trial"))
    c3.metric("With active access", states.count("member"))
    c4.metric("Codes unused", sum(1 for c in codes if not c["redeemed_by"] and c["status"] != "revoked"))

    st.markdown("#### Create an access code")
    with st.form("acc_newcode", clear_on_submit=True):
        a, b = st.columns([3, 1])
        note = a.text_input("Who is it for (your note)")
        days = b.number_input("Days of access", min_value=1, max_value=730, value=30)
        made = st.form_submit_button("Create code")
    if made:
        code = acc_new_code(store, note.strip(), days, now)
        st.success(f"Code: **{code}**  \nSend it to the person. It works for one account only and is shown just this once "
                   "(it is stored in scrambled form). The days start when they enter it.")
    st.markdown("#### Codes")
    if not codes:
        st.caption("No codes yet.")
    for c in sorted(codes, key=lambda r: r["created"], reverse=True):
        exp = acc_parse(c["expires_at"])
        if c["status"] == "revoked":
            stat = "Cancelled"
        elif not c["redeemed_by"]:
            stat = "Unused"
        else:
            stat = f"Used by {c['redeemed_by']}, " + ("active until " if exp and exp > now else "ended ") + \
                   (f"{exp.astimezone(DU_PKT):%d %b %Y}" if exp else "")
        a, b, d = st.columns([3, 5, 1])
        a.write(f"{c['note'] or '(no note)'} · {c['days']} days")
        b.write(stat)
        if c["status"] != "revoked" and d.button("Cancel", key=f"rc_{c['cid']}"):
            store.update("codes", "cid", c["cid"], dict(status="revoked"))
            if c["redeemed_by"]:
                store.update("users", "email", c["redeemed_by"], dict(member_until=acc_iso(now)))
            acc_users_cached.clear()
            st.rerun()
    st.markdown("#### People")
    if users:
        st.dataframe(pd.DataFrame([{"Email": u["email"], "Name": u["name"], "Signed up": u["first_seen"][:10],
                                    "Status": acc_status_text(u, now)} for u in users]), hide_index=True)
        pick = st.selectbox("Manage a person", [u["email"] for u in users], key="acc_pick")
        a, b, d = st.columns(3)
        if a.button("Block"):
            store.update("users", "email", pick, dict(status="blocked"))
            acc_users_cached.clear()
            st.rerun()
        if b.button("Unblock"):
            store.update("users", "email", pick, dict(status=""))
            acc_users_cached.clear()
            st.rerun()
        extra = d.number_input("Add days", min_value=1, max_value=365, value=7, key="acc_extra")
        if st.button("Add these days of access"):
            u = next(x for x in users if x["email"] == pick)
            cur = acc_parse(u["member_until"])
            base = cur if cur and cur > now else now
            store.update("users", "email", pick, dict(member_until=acc_iso(base + dt.timedelta(days=int(extra)))))
            acc_users_cached.clear()
            st.rerun()
    else:
        st.caption("Nobody has signed up yet.")


# ----------------------------------------------------------- daily updates ----
def du_show_post(store, p: dict, admin: bool) -> None:
    try:
        when = dt.datetime.fromisoformat(p["created"]).astimezone(DU_PKT).strftime("%d %b %Y, %H:%M PKT")
    except Exception:
        when = p["created"]
    col = DU_COLORS.get(p["status"], "#6b7280")
    esc = _html.escape
    with st.container(border=True):
        st.markdown(
            f'<span style="background:{col};color:#fff;border-radius:6px;padding:2px 9px;font-size:.75rem;font-weight:700">'
            f'{esc(p["status"])}</span> &nbsp;<b>{esc(p["market"])}</b> &nbsp;<span style="opacity:.6;font-size:.8rem">{when}</span>',
            unsafe_allow_html=True)
        if p["title"]:
            st.markdown(f'<div style="font-size:1.1rem;font-weight:700;margin:6px 0 2px">{esc(p["title"])}</div>', unsafe_allow_html=True)
        if p["note"]:
            st.markdown(esc(p["note"]).replace("\n", "  \n"))
        if p["image"]:
            img = du_image(p["image"])
            if img:
                st.image(img)
            else:
                st.caption("(screenshot not available)")
        if admin:
            if st.session_state.get("du_del") == p["id"]:
                a, b, _ = st.columns([1, 1, 4])
                if a.button("Yes, delete", key=f"dy_{p['id']}"):
                    store.delete_post(p["id"])
                    st.session_state.pop("du_del", None)
                    du_images_all.clear()
                    st.rerun()
                if b.button("Cancel", key=f"dn_{p['id']}"):
                    st.session_state.pop("du_del", None)
                    st.rerun()
            elif st.button("Delete", key=f"d_{p['id']}"):
                st.session_state["du_del"] = p["id"]
                st.rerun()


def daily_updates_panel() -> None:
    st.subheader("Daily updates")
    st.caption("The author's notes and market commentary. Educational commentary only: not personal investment advice, "
               "not a recommendation, and no result is guaranteed. Trading carries a risk of loss.")
    role = st.session_state.get("acc_role")
    admin = role == "admin" or (role is None and du_flag("local_admin"))
    if role is None and not admin:
        st.info("This tab is available once sign-in is switched on (see ACCESS_SETUP.md).")
        return
    store, warn = du_store()
    if warn:
        st.warning(warn)
    if admin and not store.persistent:
        st.warning("Posts are saved as files here. On the free online hosting they are erased whenever the app restarts. "
                   "Connect the Google Sheet (ACCESS_SETUP.md) to keep them.")
    if admin:
        with st.expander("Post an update", expanded=not store.posts()):
            with st.form("du_new", clear_on_submit=True):
                names = ["General"] + [m["name"] for m in eng.UNIVERSE]
                c1, c2 = st.columns(2)
                market = c1.selectbox("Market", names)
                status = c2.selectbox("Status", DU_STATUS)
                title = st.text_input("Title", max_chars=120)
                note = st.text_area("Note", height=140, max_chars=4000)
                shot = st.file_uploader("Chart screenshot (optional)", type=["png", "jpg", "jpeg"])
                sent = st.form_submit_button("Publish")
            if sent:
                if not title.strip() and not note.strip():
                    st.error("Write a title or a note first.")
                elif shot is not None and shot.size > DU_MAX_IMAGE:
                    st.error("The screenshot is larger than 5 MB. Use a smaller image.")
                else:
                    ext = (shot.name.rsplit(".", 1)[-1].lower() if shot is not None else "png")
                    try:
                        store.add_post(market, status, title.strip(), note.strip(), shot.getvalue() if shot is not None else None, ext)
                        du_images_all.clear()
                        st.success("Published.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"Could not save the post ({type(e).__name__}: {str(e)[:150]}).")
    posts = store.posts()
    if not posts:
        st.info("No updates yet.")
        return
    f1, f2 = st.columns(2)
    mk = f1.selectbox("Market", ["All markets"] + sorted({p["market"] for p in posts}), key="du_f_mk")
    stt = f2.selectbox("Status", ["All"] + DU_STATUS, key="du_f_st")
    shown = [p for p in posts if (mk == "All markets" or p["market"] == mk) and (stt == "All" or p["status"] == stt)]
    limit = 30 if not st.checkbox("Show all older updates", key="du_all") else len(shown)
    for p in shown[:limit]:
        du_show_post(store, p, admin)
    if len(shown) > limit:
        st.caption(f"{len(shown) - limit} older updates hidden.")




# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------
st.set_page_config(page_title="Commodity Positioning Monitor", page_icon=_asset("logo_icon.png") or "📊", layout="wide",
                   initial_sidebar_state="auto")
st.markdown(CSS, unsafe_allow_html=True)
st.markdown(TS_CSS, unsafe_allow_html=True)

access_gate()   # trial / access code / admin; does nothing unless require_login is switched on

if st.session_state.get("acc_role") == "member":
    # followers: the settings bar is hidden; they see the author's defaults and cannot change them
    years, crowd_t, cap_t, show_price, infl_manual = 2, 90, 10, True, 0.0
    show_indicators = show_flow = show_ts = True
    sort_by = "Default order"
else:
    st.sidebar.header("Settings")
    years = st.sidebar.slider("Lookback window (years)", 1, 5, 2)
    crowd_t = st.sidebar.slider("Crowded at or above", 76, 99, 90)
    cap_t = st.sidebar.slider("Capitulation at or below", 1, 24, 10)
    show_price = st.sidebar.checkbox("Show price on charts", value=True)
    infl_manual = st.sidebar.number_input("Inflation % for the real rate (only used if online CPI data fails; 0 = off)",
                                          min_value=0.0, max_value=15.0, value=0.0, step=0.1)
    show_indicators = show_flow = show_ts = True   # each section now has its own tab
    sort_by = st.sidebar.selectbox("Sort cards by", [
        "Default order", "Rank: high to low", "Rank: low to high", "Biggest weekly move", "A to Z"])
    if st.sidebar.button("Refresh data now (everyone)"):
        st.cache_data.clear()

# floating refresh button: reloads the data for THIS screen only (shared cache is not touched)
st.markdown(FAB_CSS, unsafe_allow_html=True)
REFRESH_WAIT = 60          # seconds a follower must wait between refreshes (the author is exempt)


@st.cache_resource
def _refresh_log() -> dict:
    return {}              # email -> time of the last refresh; survives page reloads, shared by all sessions


if st.button("⟳ Refresh", key="fab_refresh", help="Reload the latest data on your screen only"):
    _who = st.session_state.get("acc_email") or "anon"
    _wait = 0
    if st.session_state.get("acc_role") == "member":
        _wait = REFRESH_WAIT - (time.time() - _refresh_log().get(_who, 0))
    if _wait > 0:
        st.toast(f"Please wait {int(_wait) + 1} more seconds before refreshing again.")
    else:
        _refresh_log()[_who] = time.time()
        st.session_state["refresh_key"] = time.time_ns()

group = st.radio("Trader group", list(GROUPS), horizontal=True)
st.caption(GROUP_NOTE[group])
data, failed = get_group(group, years)
if not data:
    st.error("Could not download CFTC data. Check your internet connection and try "
             "'Refresh data now'. (If it persists, the CFTC site may be down.)")
    st.stop()
if failed:
    st.warning(f"Some years could not be downloaded ({', '.join(map(str, failed))}); "
               "history may be shorter than requested.")

latest = max(i["date"] for i in data.values())
_lg, left, right = st.columns([1, 5, 2], vertical_alignment="center")
with _lg:
    show_logo(88)
left.title("Commodity Positioning Monitor")
right.markdown(f'<div class="pill-date">Data as of {latest:%d %b %Y}</div>', unsafe_allow_html=True)
st.caption("CFTC Commitments of Traders · published twice a week since 16 Dec 2026 (Monday data on "
           "Wednesday, Wednesday data on Friday, 3:30pm ET) · "
           f"rank = where net position (as % of open interest) sits in its {years}-year range")

# ---- alerts ----
alerts = []
for n, i in data.items():
    z = zone_of(i["rank"], cap_t, crowd_t)
    if z in ("Crowded", "Capitulation"):
        alerts.append(f"**{n}**: {z.lower()} ({i['rank']:.0f}/100)")
    if abs(i["d_rank"]) >= 12:
        alerts.append(f"**{n}**: rank moved {i['d_rank']:+.1f} pts in a week")
_is_author = st.session_state.get("acc_role") == "admin" or (
    st.session_state.get("acc_role") is None and du_flag("local_admin"))
if _is_author:
    _al_col, _ts_col = st.columns([4, 1])
else:
    _al_col, _ts_col = st.container(), None
with _al_col:
    if alerts:
        st.warning("**Alerts**\n\n" + "\n".join(f"- {a}" for a in alerts))
    else:
        st.success("No extremes or unusually large weekly moves right now.")

TRUSTED_SOURCES = [
    ("Bond auction results", [("TreasuryDirect", "https://www.treasurydirect.gov/auctions/announcements-data-results/")]),
    ("PCE inflation", [("US Bureau of Economic Analysis", "https://www.bea.gov/data/personal-consumption-expenditures-price-index")]),
    ("Fed rate odds", [("CME FedWatch", "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html")]),
    ("Futures positioning", [("CFTC Commitments of Traders", "https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm")]),
    ("Gold news", [("Kitco", "https://www.kitco.com/news/category/commodities/gold"),
                   ("Reuters", "https://www.reuters.com/markets/commodities/")]),
]


def trusted_sources() -> None:
    """Links to the official pages behind the numbers (author only). Links only; nothing is fetched."""
    with st.popover("Trusted sources", use_container_width=True):
        lines = []
        for topic, links in TRUSTED_SOURCES:
            a = " &middot; ".join(f'<a href="{u}" target="_blank" rel="noopener noreferrer">{_html.escape(n)}</a>' for n, u in links)
            lines.append(f"<li><b>{_html.escape(topic)}:</b> {a}</li>")
        st.markdown("<ul>" + "".join(lines) + "</ul>", unsafe_allow_html=True)
        st.caption("Links open the official sites in a new tab. These sites are run by other organisations, not by this dashboard.")


if _ts_col is not None:
    with _ts_col:
        trusted_sources()


# ---- options key levels (estimated from Yahoo Finance option chains) ----
OPT_MARKETS = {"Gold": ("GLD", "GC=F", "gold futures"),
               "S&P 500": ("SPY", "ES=F", "S&P 500 futures"),
               "Nasdaq 100": ("QQQ", "NQ=F", "Nasdaq 100 futures")}
OPT_DAYS_AHEAD = 35      # expiries used: today up to this many days ahead
OPT_MAX_EXPIRIES = 4     # keeps the number of Yahoo requests small


def _opt_mid(row) -> float:
    b, a, l = row.get("bid"), row.get("ask"), row.get("lastPrice")
    try:
        if b is not None and a is not None and b > 0 and a > 0 and a >= b:
            return (float(b) + float(a)) / 2
        if l is not None and float(l) > 0:
            return float(l)
    except (TypeError, ValueError):
        pass
    return float("nan")


def opt_levels(S: float, chains: list, today: dt.date) -> dict:
    """Pure maths, no network. S = ETF price. chains = [(expiry date, calls df, puts df)].
    Returns the typical 1-day move, the strikes with most open calls and puts, and the estimated
    volatility switch (where dealers' net option gamma changes sign), all in ETF price terms."""
    import numpy as np
    out = {"move": None, "move_pct": None, "max_call": None, "max_put": None, "switch": None,
           "net_at_spot": None, "expiries": [], "move_expiry": None}
    chains = [c for c in chains if c[0] >= today][:OPT_MAX_EXPIRIES]
    out["expiries"] = [c[0] for c in chains]
    if not chains:
        return out
    # 1) typical move: from the at-the-money straddle of the first expiry at least 3 days away
    ordered = sorted(chains, key=lambda c: c[0])
    cand = [c for c in ordered if (c[0] - today).days >= 3] or ordered[-1:]
    for exp, calls, puts in cand + [c for c in ordered if all(c[0] != x[0] for x in cand)]:
        try:
            k = float(calls.iloc[(calls["strike"] - S).abs().argsort().iloc[0]]["strike"])
            cm = _opt_mid(calls[calls["strike"] == k].iloc[0])
            pm = _opt_mid(puts[puts["strike"] == k].iloc[0])
        except Exception:
            continue
        if not (cm == cm and pm == pm) or cm + pm <= 0:
            continue
        cal_days = max((exp - today).days, 1)
        # an at-the-money straddle costs about 0.8 x price x volatility x sqrt(time in years). Solve for the
        # annual volatility, then take one trading day of it (1/sqrt(252)).
        vol = (cm + pm) / (0.8 * S * math.sqrt(cal_days / 365.0))
        mv = S * vol / math.sqrt(252.0)
        out["move"], out["move_pct"], out["move_expiry"] = mv, mv / S * 100, exp
        break
    # 2) strikes with the most open calls and puts across the expiries used
    co, po = {}, {}
    for _, calls, puts in chains:
        for k, o in zip(calls["strike"], calls["openInterest"]):
            if o == o and o > 0:
                co[float(k)] = co.get(float(k), 0) + float(o)
        for k, o in zip(puts["strike"], puts["openInterest"]):
            if o == o and o > 0:
                po[float(k)] = po.get(float(k), 0) + float(o)
    if co:
        out["max_call"] = max(co, key=co.get)
    if po:
        out["max_put"] = max(po, key=po.get)
    # 3) volatility switch: net gamma of all open options at a grid of prices, assuming dealers are long calls
    #    and short puts (the usual simplification). Where the total crosses zero nearest to price = the switch.
    K, IV, T, OI, SG = [], [], [], [], []
    for exp, calls, puts in chains:
        t_years = max((exp - today).days, 0.5) / 365.0
        for df, sg in ((calls, 1.0), (puts, -1.0)):
            for k, iv, oi in zip(df["strike"], df["impliedVolatility"], df["openInterest"]):
                if k == k and iv == iv and oi == oi and oi > 0 and 0.03 < iv < 3.0:
                    K.append(float(k)); IV.append(float(iv)); T.append(t_years); OI.append(float(oi)); SG.append(sg)
    if len(K) >= 10:
        K, IV, T, OI, SG = (np.array(x) for x in (K, IV, T, OI, SG))
        grid = np.linspace(S * 0.85, S * 1.15, 241)

        def net(sp):
            d1 = (np.log(sp / K) + 0.5 * IV * IV * T) / (IV * np.sqrt(T))
            gamma = np.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (sp * IV * np.sqrt(T))
            return float(np.sum(SG * OI * gamma) * sp * sp)

        vals = np.array([net(g) for g in grid])
        out["net_at_spot"] = net(S)
        idx = np.where(np.sign(vals[:-1]) * np.sign(vals[1:]) < 0)[0]
        if len(idx):
            xs = []
            for i in idx:
                x0, x1, y0, y1 = grid[i], grid[i + 1], vals[i], vals[i + 1]
                xs.append(x0 - y0 * (x1 - x0) / (y1 - y0))
            out["switch"] = float(min(xs, key=lambda x: abs(x - S)))
    return out


@sess_cache(ttl=900, show_spinner="Loading option chains from Yahoo Finance...")
def get_opt_data(etf: str, fut: str) -> dict:
    """Option chains for the ETF plus the ETF and futures prices. Raises on failure so a failure is never cached."""
    last_err = None
    for attempt in range(2):
        try:
            t = yf.Ticker(etf)
            s_etf = float(t.history(period="5d")["Close"].dropna().iloc[-1])
            s_fut = float(yf.Ticker(fut).history(period="5d")["Close"].dropna().iloc[-1])
            today = dt.date.today()
            exps = [e for e in t.options
                    if 0 <= (dt.date.fromisoformat(e) - today).days <= OPT_DAYS_AHEAD][:OPT_MAX_EXPIRIES]
            if not exps:
                raise RuntimeError("no option expiries returned")
            cols = ["strike", "bid", "ask", "lastPrice", "openInterest", "impliedVolatility"]
            chains = []
            for e in exps:
                ch = t.option_chain(e)
                chains.append((dt.date.fromisoformat(e), ch.calls[cols].copy(), ch.puts[cols].copy()))
            return {"s_etf": s_etf, "s_fut": s_fut, "chains": chains, "fetched": pd.Timestamp.now()}
        except Exception as e:
            last_err = e
            time.sleep(1)
    raise RuntimeError(f"{type(last_err).__name__}")


def opt_visible() -> bool:
    return str(get_setting("opt_tab_visible", "0")) == "1"


def options_tab() -> None:
    st.subheader("Options key levels")
    if _is_author:
        v = st.checkbox("Show this tab to followers", value=opt_visible(), key="opt_vis_cb")
        if v != opt_visible():
            set_setting("opt_tab_visible", "1" if v else "0")
            st.toast("Followers can now see this tab." if v else "This tab is now hidden from followers.")
    st.caption("Estimated from free Yahoo Finance option chains on an ETF that tracks each market, scaled to the "
               "futures price. Delayed data. These are close estimates, not CME's official numbers, and the "
               "volatility switch is a model estimate. Educational information, not advice.")
    if not HAVE_YF:
        st.info("Install the price package to use this tab: pip install yfinance, then restart.")
        return
    mkt = st.radio("Market", list(OPT_MARKETS), horizontal=True, key="opt_mkt")
    etf, fut, fut_name = OPT_MARKETS[mkt]
    if not st.session_state.get("opt_loaded"):
        if st.button("Load option levels"):
            st.session_state["opt_loaded"] = True
            st.rerun()
        else:
            st.caption("Press the button to download the option chains (a few seconds).")
            return
    try:
        d = get_opt_data(etf, fut)
    except Exception as e:
        st.warning(f"Could not load option data from Yahoo Finance right now ({e}). Try the Refresh button in a minute.")
        return
    S, F = d["s_etf"], d["s_fut"]
    ratio = F / S
    r = opt_levels(S, d["chains"], dt.date.today())
    sc = lambda x: None if x is None else x * ratio
    if r["move"] is None:
        st.warning("Not enough option prices came back to estimate the typical move.")
        return
    mv, sw = r["move"] * ratio, sc(r["switch"])
    if r["net_at_spot"] is None:
        st.info("**Volatility: unknown.** Not enough open-interest data to estimate the volatility switch.")
    elif r["net_at_spot"] < 0:
        st.warning("**Volatile day.** Options dealers look positioned so that moves tend to be amplified. Expect "
                   "bigger swings than usual, in both directions. This is not a sell signal.")
    else:
        st.success("**Calmer day.** Options dealers look positioned so that moves tend to be dampened. This is "
                   "not a buy signal.")
    left, right = st.columns([3, 2])
    with left:
        st.markdown(f"**Typical move today: ±{mv:,.1f}** ({r['move_pct']:.2f}%) from the last price {F:,.1f}. "
                    "Price usually stays inside this range, but intraday spikes past it are common.")
        levels = [("Top of typical range", F + mv, "up"), ("Last price (" + fut_name + ", delayed)", F, "ref"),
                  ("Bottom of typical range", F - mv, "down")]
        if sw is not None:
            levels.append(("Volatility switch", sw, "sw"))
        rows = ""
        for name, val, kind in sorted(levels, key=lambda x: -x[1]):
            diff = val - F
            extra = "" if kind == "ref" else f"{diff:+,.1f} ({diff / F * 100:+.2f}%)"
            hl = ' style="background:rgba(230,160,30,.15)"' if kind == "sw" else ""
            rows += (f'<tr tabindex="0"{hl}><td><b>{_html.escape(name)}</b></td>'
                     f'<td><b>{val:,.1f}</b></td><td>{extra}</td></tr>')
        st.markdown('<table class="cot-table flow-sel"><tr><th>Level</th><th>Price</th><th>vs last price</th></tr>'
                    f'{rows}</table>', unsafe_allow_html=True)
        st.caption(f"These are {fut_name} prices. A CFD can differ by a few points, so use the distance from price, "
                   "not the exact number.")
    with right:
        with st.container(border=True):
            st.markdown("**How to use it**")
            st.markdown("- **Inside the typical range:** trade your own setup as normal.\n"
                        "- **Near an edge:** a sensible place to take profit, a poor place to open a new trade in the "
                        "same direction.\n"
                        "- **Beyond an edge:** the day has already moved more than usual. Don't chase it late.\n"
                        "- **Volatility switch:** if price is below it, expect faster moves. If it climbs back above, "
                        "moves should calm down.")
            st.caption("Nothing here predicts direction. It shows how much the market is likely to move.")
        with st.container(border=True):
            st.markdown("**For information only**")
            mc, mp = sc(r["max_call"]), sc(r["max_put"])
            st.markdown(f"Strike with the most open calls: **{mc:,.0f}**" if mc else "Most open calls: n/a")
            st.markdown(f"Strike with the most open puts: **{mp:,.0f}**" if mp else "Most open puts: n/a")
            st.caption("Expiries used: " + ", ".join(f"{e:%d %b}" for e in r["expiries"]) +
                       f". Source: {etf} options on Yahoo Finance, fetched {d['fetched']:%H:%M}. Big positions "
                       "sit at these strikes, so traders watch them, but they are not levels where price must turn.")


# ---- tabs ----
_tab_names = ["Positioning", "Market outlook", "Market indicators", "Money flow", "Daily updates"]
_show_opt = _is_author or opt_visible()
if _show_opt:
    _tab_names.append("Options key levels")
if st.session_state.get("acc_role") == "admin":
    _tab_names.append("Admin")
_tabs = st.tabs(_tab_names)
tab_pos, tab_out, tab_ind, tab_flow, tab_upd = _tabs[:5]
_ti = 5
tab_opt = None
if _show_opt:
    tab_opt, _ti = _tabs[_ti], _ti + 1
tab_adm = _tabs[_ti] if st.session_state.get("acc_role") == "admin" else None

with tab_out:
    # ---- market outlook ----
    if show_ts:
        st.subheader("Market outlook")
        if HAVE_YF:
            st.caption("A gauge for every market on this page: how many simple indicators (trend, momentum, money flow, what "
                       "the big players (funds) are doing) lean bullish or bearish. It describes current conditions and is not a "
                       "forecast or a trade signal. Open 'Why' on any card to see each indicator. Not advice.")
            ts_sectors = st.multiselect("Markets shown", TS_SECTORS, default=TS_SECTORS)
            ts_frag(dict(completed_only=True, sectors=tuple(ts_sectors)))
        else:
            st.info("Install the price package to use the market outlook: pip install yfinance, then restart.")

with tab_ind:
    # ---- market indicators ----
    if show_indicators:
        st.subheader("Market indicators")
        arrange_panel()
        if HAVE_YF:
            ind_hist = {}
            try:
                ind_hist = get_indicator_history()
            except Exception as e:
                st.warning(f"Could not load indicator history ({type(e).__name__}). Live values may still appear.")
            # extra, non-Yahoo series
            real_note = ""
            try:
                rs, rdetail, real_note, rparts = get_real_rates(float(infl_manual))
            except Exception as e:
                rs, rdetail, real_note, rparts = None, "", f"Real interest rate: could not be calculated ({type(e).__name__}).", None
            if rs is not None:
                ind_hist["REAL"] = rs
                ind_hist["_REAL_DETAIL"] = rdetail
                ind_hist["_REAL_PARTS"] = rparts
            # 2-year yield and the two "yield minus inflation" cards
            y2note = ""
            try:
                us2y, y2src, ten = get_us2y()
            except Exception as e:
                us2y, y2src, ten = None, type(e).__name__, None
            if us2y is not None:
                ind_hist["US2Y"] = us2y
                if "^TNX" not in ind_hist and ten is not None and len(ten) > 30:
                    ind_hist["^TNX"] = ten      # Yahoo history unavailable: use the Treasury's own 10-year
                    y2note += " The 10-year history comes from the US Treasury because Yahoo did not return it."
            else:
                y2note = f" 2-year yield could not be loaded ({y2src})."
            try:
                cpi_yoy, cpi_src = get_cpi(float(infl_manual))
            except Exception:
                cpi_yoy, cpi_src = None, ""
            infl_note = ""
            if cpi_yoy is not None:
                cpi_lbl = f"{cpi_yoy.index[-1]:%b %Y}" if len(cpi_yoy) > 1 else "your input"
                for tk, base in (("REAL10", ind_hist.get("^TNX")), ("REAL2", us2y)):
                    if base is not None and len(base) > 30:
                        ind_hist[tk] = real_yield(base, cpi_yoy)
                        ind_hist["_P_" + tk] = (float(base.iloc[-1]), float(cpi_yoy.iloc[-1]), cpi_lbl)
                infl_note = f" Inflation: {cpi_src}."
            else:
                infl_note = " Inflation data could not be loaded, so the two real yields are unavailable."
            tips_note = ""
            try:
                tips = get_tips_real10()
                ind_hist["DFII10"] = tips["ry"]
                ind_hist["_TIPS"] = tips
                tips_note = (" (the last saved reading is shown because FRED could not be reached)" if tips.get("stale") else "")
            except Exception as e:
                tips_note = f" (could not be loaded: {type(e).__name__})"
            cb, cbmsg = load_cb_net()
            if cb is not None:
                ind_hist["CBGOLD"] = cb
                cb_note = ("Central banks: monthly net gold purchases from cb_gold_net.csv (World Gold Council data). "
                           "Positive = net buying. There is no live feed: the WGC publishes each month's figure in the "
                           "first week of the next month, so the newest month here is always about a month old. "
                           "Add a row to the file when each new report comes out.")
            elif cbmsg == "missing":
                cb_note = ("Central banks: put cb_gold_net.csv next to this script with two columns, date and net_tonnes "
                           "(positive = net buying), taking each month's figure from the World Gold Council's monthly "
                           "central bank statistics update.")
            else:
                cb_note = f"Central banks: {cbmsg}"
            ind_fragment(ind_hist)
            ind_range = st.radio("Chart range", ["3M", "6M", "1Y", "2Y"], index=2, horizontal=True, key="ind_range")
            indicator_charts(ind_hist, {"3M": 91, "6M": 182, "1Y": 365, "2Y": 730}[ind_range])
            st.caption("Stock market, yields, dollar and VIX: Yahoo Finance via yfinance, typically delayed 10-15 min; "
                       "values refresh every 60 s. VIX regimes are common rules of thumb, not official thresholds. "
                       "Gold itself is in the Metals cards below.")
            st.caption(real_note)
            st.caption("2-year yield: US Treasury daily yield curve (updates once a day after the US close, unlike the "
                       "10-year above). Real yields = Treasury yield minus the latest year-over-year CPI inflation, "
                       "so they move with the yield each day and with inflation once a month." + infl_note + y2note)
            st.caption("US 10-year real yield: the market's own inflation-protected (TIPS) yield. Source: FRED (series "
                       "DFII10, with the breakeven T10YIE as expected inflation); if FRED does not answer, the US "
                       "Treasury's own real-yield file, which is the same data. The card shows which one was used. "
                       "Daily data published after the US close, refreshed every few hours." + tips_note)
            st.caption(cb_note)
        else:
            st.info("Install the price package to see market indicators: pip install yfinance, then restart.")

with tab_flow:
    # ---- money flow ----
    if show_flow:
        st.subheader("Money flow")
        if HAVE_YF:
            st.caption("Where money appears to be moving. Currencies have no central volume, so FX flow here is "
                       "inferred from price moves across 28 pairs (a strength meter), not measured money. The "
                       "volume view uses real reported volume where it exists. Yahoo Finance data: FX and crypto "
                       "are near real time, futures are typically delayed 10-15 min. Not financial advice.")
            flow_fragment()
        else:
            st.info("Install the price package to see money flow: pip install yfinance, then restart.")

if tab_opt is not None:
    with tab_opt:
        options_tab()

with tab_upd:
    daily_updates_panel()

if tab_adm is not None:
    with tab_adm:
        acc_admin_panel()

with tab_pos:
    # ---- overview table (all sectors) ----
    st.subheader("Overview")
    rows = ""
    for n, i in sorted(data.items(), key=lambda kv: -kv[1]["rank"]):
        z = zone_of(i["rank"], cap_t, crowd_t)
        c = ZONE_COLORS[z]
        d = i["d_rank"]
        rows += (f'<tr tabindex="0"><td><b>{n}</b></td><td>{i["sector"]}</td>'
                 f'<td><span class="mini"><div style="width:{i["rank"]:.0f}%;background:{c}"></div></span>{i["rank"]:.0f}</td>'
                 f'<td><span class="pill" style="background:{c}">{z}</span></td>'
                 f'<td class="{"up" if d >= 0 else "down"}">{d:+.1f}</td>'
                 f'<td>{i["crowd"]:+.1f}%</td><td>{i["net"]:,}</td></tr>')
    st.markdown('<table class="cot-table flow-sel"><tr><th>Market</th><th>Sector</th><th>Rank</th><th>Zone</th>'
                f'<th>Wk change (pts)</th><th>Net % OI</th><th>Net contracts</th></tr>{rows}</table>',
                unsafe_allow_html=True)
    summary = pd.DataFrame([{"market": n, "sector": i["sector"], "as_of": i["date"].date(),
                             "rank": round(i["rank"], 1), "zone": zone_of(i["rank"], cap_t, crowd_t),
                             "weekly_rank_change": round(i["d_rank"], 1), "net_pct_oi": round(i["crowd"], 2),
                             "net_contracts": i["net"], "long_share_pct": round(i["long_share"], 1)}
                            for n, i in data.items()])
    st.download_button("Download overview as CSV", summary.to_csv(index=False), f"cot_overview_{latest:%Y%m%d}.csv")

    with st.expander("How to read this"):
        st.markdown(
            "- **Positioning rank (0-100):** where the group's net position (longs minus shorts, as a share of "
            "open interest) sits between its lowest and highest reading in the lookback window. 100 means the most "
            "bullish positioning of the window, 0 the most bearish.\n"
            "- **Zones:** Capitulation (very low), Underweight, Neutral (25-75), Overweight, Crowded (very high). "
            "Thresholds for the outer zones are adjustable in the sidebar.\n"
            "- **Chart lines:** *Average* is the window's mean rank. *Flat* is the rank at which net position is "
            "exactly zero (only shown if zero falls inside the window range).\n"
            "- **Open interest:** where total open contracts sit in their window range, and the 4-week change.\n"
            "- **Longs vs shorts:** each side's share of gross positions, and its week-on-week change in contracts.\n"
            "- **Crowd level:** net position as % of open interest. **Weeks with higher positioning:** how many of "
            "the prior 12 weeks had a higher net % OI than now.\n"
            "- Extremes show how stretched positioning is, not where price goes next. They can persist for months.")

    # ---- cards ----
    hist = {}
    if HAVE_YF:
        try:
            start = (dt.date.today() - dt.timedelta(days=max(years, 2) * 365 + 30)).isoformat()
            hist = get_all_history(start)
        except Exception as e:
            st.warning(f"Could not load price history ({e}). Positioning is unaffected.")
    else:
        st.info("Install the price package for live prices: pip install yfinance, then restart.")

    sector = st.radio("Sector", SECTORS, horizontal=True)
    items = [(n, i) for n, i in data.items() if i["sector"] == sector]
    if sort_by == "Rank: high to low":
        items.sort(key=lambda kv: -kv[1]["rank"])
    elif sort_by == "Rank: low to high":
        items.sort(key=lambda kv: kv[1]["rank"])
    elif sort_by == "Biggest weekly move":
        items.sort(key=lambda kv: -abs(kv[1]["d_rank"]))
    elif sort_by == "A to Z":
        items.sort(key=lambda kv: kv[0])

    for name, info in items:
        with st.container(border=True):
            st.markdown(header_html(name, group, info), unsafe_allow_html=True)
            st.markdown(oi_html(info), unsafe_allow_html=True)
            st.markdown(zone_html(info, cap_t, crowd_t), unsafe_allow_html=True)
            st.markdown(stats_html(info), unsafe_allow_html=True)
            st.plotly_chart(make_chart(info, hist.get(info["ticker"]), show_price, cap_t, crowd_t),
                            config={"scrollZoom": True, "displaylogo": False},
                            key=f"chart_{group}_{name}")
            st.caption("Scroll = zoom · drag = pan · double-click = reset")
            price_fragment(name, info["unit"], reference_levels(hist.get(info["ticker"])))

    st.caption("Data: CFTC Commitments of Traders (disaggregated, futures only); prices: Yahoo Finance, "
               "typically delayed 10-15 min. Reference levels are averages of past prices. "
               "Educational research, not financial advice.")

# ---- disclaimer (shown under every tab) ----
st.divider()
st.caption("Educational information only. Nothing here is investment advice, a recommendation, or a signal to buy or sell. "
           "The positioning data, prices and indicators describe past and current conditions and do not predict future results. "
           "No result is guaranteed, and trading carries a risk of loss, including more than the money you put in. "
           "Data: CFTC and other public sources; prices from Yahoo Finance, delayed. Do your own research and speak to a licensed "
           "adviser before you trade.")
