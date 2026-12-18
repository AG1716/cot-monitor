# Commodity Positioning Monitor: put it online (free)

This gives you one web link that opens on any phone, tablet or computer, plus Telegram alerts
for new trade setups even when no page is open.

You need two free accounts: **GitHub** (github.com) and **Streamlit Community Cloud** (share.streamlit.io,
sign in with your GitHub account). Alerts also need **Telegram**.

## Part 1. Put the files on GitHub (10 minutes)
1. Sign in at github.com, click **+** (top right) > **New repository**. Name it `cot-monitor`, choose **Public**,
   leave everything else unticked, and click **Create repository**.
2. On the new page click **uploading an existing file**.
3. Unzip this package. Drag **all the files and the two hidden folders** into the browser:
   `cot_dashboard.py`, `setups_engine.py`, `alert_worker.py`, `requirements.txt`, `cb_gold_net.csv`,
   `.gitignore`, and the folders `.streamlit` and `.github`.
   (If the hidden folders do not show in your file explorer: on Windows open the unzipped folder, click
   View > Show > Hidden items.) Click **Commit changes**.

## Part 2. Put the dashboard online
1. Go to share.streamlit.io, sign in with GitHub, click **Create app** (or **New app**).
2. Pick your `cot-monitor` repository, branch `main`, and set **Main file path** to `cot_dashboard.py`.
3. Click **Deploy**. The first start takes a few minutes. You get a link like `https://yourname-cot-monitor.streamlit.app`.
4. **On your phone:** open the link, then use the browser menu > **Add to Home Screen**. It then opens like an app.

## Part 3. Telegram alerts (works with every page closed)
1. In Telegram search for **@BotFather**, send `/newbot`, follow the two questions. It gives you a **token**
   (long text like `123456:ABC...`). Keep it private.
2. Open your new bot in Telegram and send it any message (for example "hi").
3. In a browser open `https://api.telegram.org/bot<YOUR TOKEN>/getUpdates` (put your token in place of
   `<YOUR TOKEN>`). Find `"chat":{"id":` followed by a number. That number is your **chat id**.
4. In your GitHub repository: **Settings > Secrets and variables > Actions > New repository secret**. Add two:
   - name `TELEGRAM_BOT_TOKEN`, value: your token
   - name `TELEGRAM_CHAT_ID`, value: your chat id
5. Open the **Actions** tab, click "I understand my workflows, enable them" if asked, choose
   **Trade setup alerts** on the left, then **Run workflow**. Within a minute you should get a Telegram message
   listing the current setups. After that it checks every 30 minutes and only messages you about NEW ones.

## Keeping it up to date
- **Central bank gold:** when the World Gold Council publishes a new month, open `cb_gold_net.csv` in your
  repository, click the pencil icon, add a line like `2026-11-30,45`, and commit. The app picks it up.
- **Inflation:** fetched automatically. The sidebar box is only a backup.

## Things to know
- I could not test the online hosting from my side. The scanning rules and the alert checker were tested on
  simulated data only.
- Yahoo Finance sometimes slows down requests from shared cloud servers. If prices fail to load, press
  "Refresh data now" in the sidebar, or wait a few minutes.
- Streamlit puts apps to sleep after a period of no visitors. Opening the link wakes it in under a minute.
  Telegram alerts run on GitHub, so sleeping does not affect them.
- GitHub pauses scheduled jobs if a repository has no activity for 60 days. Re-enable under the Actions tab if
  that happens, or commit any small change.
- A public link means anyone who has it can see the dashboard. Do not share it if you want it private.
- Setups are screening signals, not advice or a promise of profit.

## Running on your own PC instead
Put `cot_dashboard.py` and `setups_engine.py` in the same folder, then:
`python -m streamlit run cot_dashboard.py`
