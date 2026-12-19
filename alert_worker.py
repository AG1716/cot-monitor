"""
Background worker for the PAPER ACCOUNT (live track record).
Runs without the dashboard open (on GitHub Actions, see README). Scans every market, opens one simulated
trade for each new setup, follows open trades to their stop, target or time limit, and saves everything
to track_record.csv. It sends no messages. Prints a short report.

Optional: ALERT_MIN_CONDITIONS (3 to 5, default 4) sets how many conditions a setup needs.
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
    prices = eng.get_prices(tuple(m["ticker"] for m in eng.UNIVERSE))
    if not prices:
        print("No price data could be loaded (Yahoo Finance did not answer). Will try again next run.")
        return 0
    cot = eng.get_cot()
    if not cot:
        print("Note: CFTC positioning data could not be loaded, setups use price and money flow only.")
    setups, near = eng.scan(prices, cot, params)
    rows, added, closed = eng.ledger_update(prices, setups)
    try:
        eng.ledger_save(rows)
    except Exception as e:
        print(f"Could not save the track record ({type(e).__name__}).")
    print(f"{len(prices)} markets scanned, {len(setups)} live setups, {len(near)} almost there.")
    print(f"Paper account: {len(added)} trade(s) opened, {len(closed)} closed, "
          f"{sum(r['status'] in eng.ACTIVE for r in rows)} active.")
    for s in setups:
        print(f"    {s['market']}: {eng.SIDE[s['side']]}, {eng.KIND[s['kind']].lower()}, "
              f"grade {s['grade']} ({s['met']}/{s['avail']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
