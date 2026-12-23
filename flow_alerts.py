"""Telegram alerts when Gold or Silver money flow changes status.

Runs once a day on GitHub Actions (see .github/workflows/flow_alerts.yml), after the futures daily close.
It uses the same Chaikin Money Flow (CMF) maths and the same +/-0.10 thresholds as the dashboard's Money flow tab,
for the 20-day and the 5-day window. It remembers the last status in flow_state.json and messages you only when
a status CHANGES (Balanced / Inflow / Outflow). The first run saves the starting status and sends a confirmation.

Secrets (set in GitHub: Settings > Secrets and variables > Actions, never in this file):
    TELEGRAM_BOT_TOKEN   the token BotFather gave you
    TELEGRAM_CHAT_ID     your chat id
Educational information, not advice. Data: Yahoo Finance (delayed, personal use).
"""
import json
import os
import sys
from pathlib import Path

import pandas as pd
import requests

MARKETS = {"Gold": "GC=F", "Silver": "SI=F"}
WINDOWS = (20, 5)
THRESHOLD = 0.10
STATE_FILE = Path(__file__).with_name("flow_state.json")


def chaikin_money_flow(df: pd.DataFrame, n: int):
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


def status(cmf: float) -> str:
    if cmf >= THRESHOLD:
        return "Inflow"
    if cmf <= -THRESHOLD:
        return "Outflow"
    return "Balanced"


def compute(raw) -> dict:
    """{market: {window: (status, cmf)}} from a yfinance download (group_by ticker)."""
    out = {}
    for name, tk in MARKETS.items():
        try:
            d = raw[tk][["High", "Low", "Close", "Volume"]].dropna()
            if len(d) < 25:
                continue
            res = {}
            for w in WINDOWS:
                c = chaikin_money_flow(d, w)
                if c is None:
                    raise ValueError("no volume")
                res[str(w)] = (status(c), round(c, 3))
            out[name] = res
        except Exception as e:
            print(f"skip {name}: {type(e).__name__}", file=sys.stderr)
    return out


def changes(old: dict, new: dict) -> list:
    msgs = []
    for name, wins in new.items():
        for w, (st, c) in wins.items():
            before = (old.get(name) or {}).get(w)
            if before and before != st:
                msgs.append(f"{name} {w}-day flow: {before} -> {st} (CMF {c:+.2f})")
    return msgs


def summary(new: dict) -> str:
    return "\n".join(f"{n}: " + ", ".join(f"{w}-day {s} ({c:+.2f})" for w, (s, c) in wins.items())
                     for n, wins in new.items())


def send(text: str) -> None:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not tok or not chat:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID (add them as GitHub secrets).")
    r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data={"chat_id": chat, "text": text}, timeout=30)
    if not r.ok:
        raise SystemExit(f"Telegram refused the message (HTTP {r.status_code}). Check the token and chat id.")


def main() -> None:
    if os.environ.get("FLOW_TEST") == "1":
        send("Test message from your Commodity Positioning Monitor flow alerts. Telegram is connected.")
        print("test message sent")
        return
    import yfinance as yf
    raw = yf.download(list(MARKETS.values()), period="3mo", interval="1d", group_by="ticker",
                      progress=False, auto_adjust=True)
    new = compute(raw)
    if not new:
        raise SystemExit("No data from Yahoo Finance this time; will try again tomorrow.")
    saved = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    old = saved
    if not old:
        send("Flow alerts started. Current money flow:\n" + summary(new) +
             "\nYou will get a message when any of these changes. Not advice.")
    else:
        ch = changes(old, new)
        if ch:
            send("Money flow change:\n" + "\n".join(ch) + "\n\nNow:\n" + summary(new) + "\nNot advice.")
        print("changes:", ch or "none")
    # only the statuses are saved, so the file (and the app's GitHub repo) changes only when a status changes
    merged = {**saved, **{n: {w: s for w, (s, c) in wins.items()} for n, wins in new.items()}}
    STATE_FILE.write_text(json.dumps(merged, indent=1))


if __name__ == "__main__":
    main()
