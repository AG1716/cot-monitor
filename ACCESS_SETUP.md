# Access control: 7-day free trial + one-person access codes

## What it does
- Visitors sign in with Google. The 7-day trial starts at their first sign-in.
- After 7 days: "Your free trial has ended." and a box for an access code.
- A code works for ONE Google account only (first to redeem owns it). It gives 30 days (you can choose days when creating).
- After the 30 days: "Your subscription has ended."
- Followers are read-only: the left Settings bar is hidden (author only), they cannot change the saved watchlist and cannot post. They do get a floating "Refresh" button that reloads data on their own screen only; it does not change anyone else's screen. (The author's sidebar button "Refresh data now (everyone)" clears the shared copy.) Only accounts in `admin_emails` see the Admin tab and can post in Daily updates.
- Admin tab: create codes (shown once), cancel a code (also ends that person's access), block/unblock, add days.

## Honest limits
- A person can make another Google account and get another trial. This stops sharing a code, not new accounts.
- Gating is inside the app, fine for a small community, not bank-grade.
- Online you NEED the Google Sheet (free hosting wipes local files, so trials would reset without it).
- Not tested against real Google sign-in or real Sheets yet: test with a second Google account before inviting anyone.
- Selling signals in Pakistan may need SECP permission; check first. Yahoo data is personal-use only.

## Setup
1. Google Cloud console > new project > APIs & Services > OAuth consent screen: External, then **Publish to production** (testing mode limits users and logs them out).
2. Credentials > Create OAuth client ID > Web application. Authorized redirect URI: `https://YOUR-APP.streamlit.app/oauth2callback` (and `http://localhost:8501/oauth2callback` for the PC).
3. Create a Google Sheet; share it (Editor) with the service-account email; copy the ID from its URL.
4. Fill `secrets_template.toml` and paste it in the app's Secrets box (Manage app > Settings > Secrets).
5. Upload ALL files in this folder to GitHub (cot_dashboard.py and setups_engine.py together, plus requirements.txt). Reboot the app.
6. Sign in with your admin email, open Admin, create a code, test it with a second account.

## On your PC
Without `require_login` the dashboard opens normally. To see the Admin tab locally, add the secrets and sign in, or set `local_admin = true` to post without sign-in.
