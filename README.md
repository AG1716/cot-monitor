# Commodity Positioning Monitor: put it online (free)

This gives you one web link that opens on any phone, tablet or computer.

You need two free accounts: **GitHub** (github.com) and **Streamlit Community Cloud** (share.streamlit.io,
sign in with your GitHub account).

## Part 1. Put the files on GitHub (10 minutes)
1. Sign in at github.com, click **+** (top right) > **New repository**. Name it `cot-monitor`, choose **Public**,
   leave everything else unticked, and click **Create repository**.
2. On the new page click **uploading an existing file**.
3. Unzip this package. Drag **all the files and the two hidden folders** into the browser:
   `cot_dashboard.py`, `setups_engine.py`, `requirements.txt`, `cb_gold_net.csv`,
   `.gitignore`, and the folders `.streamlit` and `.github`.
   (If the hidden folders do not show in your file explorer: on Windows open the unzipped folder, click
   View > Show > Hidden items.) Click **Commit changes**.

## Part 2. Put the dashboard online
1. Go to share.streamlit.io, sign in with GitHub, click **Create app** (or **New app**).
2. Pick your `cot-monitor` repository, branch `main`, and set **Main file path** to `cot_dashboard.py`.
3. Click **Deploy**. The first start takes a few minutes. You get a link like `https://yourname-cot-monitor.streamlit.app`.
4. **On your phone:** open the link, then use the browser menu > **Add to Home Screen**. It then opens like an app.

## Keeping it up to date
- **Central bank gold:** when the World Gold Council publishes a new month, open `cb_gold_net.csv` in your
  repository, click the pencil icon, add a line like `2026-11-30,45`, and commit. The app picks it up.
- **Inflation:** fetched automatically. The sidebar box is only a backup.

## Things to know
- I could not test the online hosting from my side. The scanning rules were tested on
  simulated data only.
- Yahoo Finance sometimes slows down requests from shared cloud servers. If prices fail to load, press
  "Refresh data now" in the sidebar, or wait a few minutes.
- Streamlit puts apps to sleep after a period of no visitors. Opening the link wakes it in under a minute.
- A public link means anyone who has it can see the dashboard. Do not share it if you want it private.
- The market outlook describes current conditions. It is not a forecast, a trade signal or advice.

## Running on your own PC instead
Put `cot_dashboard.py` and `setups_engine.py` in the same folder, then:
`python -m streamlit run cot_dashboard.py`
