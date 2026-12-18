"""
Background alert checker for TRADE SETUPS.
Runs without the dashboard open (on GitHub Actions, see README). Scans every market, and sends any
setup it has not announced before to your Telegram. Prints a short report either way.

Needs the environment variables TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
Optional: ALERT_MIN_CONDITIONS (3 to 5, default 4).
"""
import os
import sys

import setups_engine as eng


def main() -> int:
    params = dict(eng.DEFAULT_PARAMS)
    try:
        params["need"] = min(5, max(3, int(os.environ.get("ALERT_MIN_CONDITIONS", "4"))))
    except ValueError:
        pass
    configured = bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))
    if not configured:
        print("WARNING: Telegram is not configured, so nothing can be sent. Setups are still listed below.")
    prices = eng.get_prices(tuple(m["ticker"] for m in eng.UNIVERSE))
    if not prices:
        print("No price data could be loaded (Yahoo Finance did not answer). Will try again next run.")
        return 0
    cot = eng.get_cot()
    if not cot:
        print("Note: CFTC positioning data could not be loaded, setups use price and money flow only.")
    setups, near = eng.scan(prices, cot, params)
    new = eng.announce(setups) if configured else []   # not marked as sent until Telegram works
    print(f"{len(prices)} markets scanned, {len(setups)} live setups, {len(new)} new, {len(near)} almost there.")
    for s in setups:
        tag = "NEW " if s in new else "    "
        print(f"{tag}{s['market']}: {eng.SIDE[s['side']]}, {eng.KIND[s['kind']].lower()}, "
              f"grade {s['grade']} ({s['met']}/{s['avail']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
