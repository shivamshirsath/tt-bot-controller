import os
import threading
import time
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask

# =====================================================================
# ENVIRONMENT VARIABLES (Set these in Render Dashboard)
# =====================================================================
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = str(os.getenv("TG_CHAT_ID", "")).strip()
GH_PAT = os.getenv("GH_PAT", "").strip()
GH_OWNER = os.getenv("GH_OWNER", "shivamshirsath").strip()
GH_REPO = os.getenv("GH_REPO", "tt-6model-sniper").strip()
GH_WORKFLOW = os.getenv("GH_WORKFLOW", "tt_6model_sniper.yml").strip()
GH_BRANCH = os.getenv("GH_BRANCH", "main").strip()
START_BANKROLL = os.getenv("START_BANKROLL", "5800").strip()

INTERVAL_SEC = 1800  # Exact 30 minutes
IST = timezone(timedelta(hours=5, minutes=30))

app = Flask(__name__)

# Shared state
state_lock = threading.Lock()
is_running = False
next_run_ts = None
last_run_str = "Never"


def now_ist_str(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=IST) if ts else datetime.now(IST)
    return dt.strftime("%I:%M %p IST")


def send_tg(text: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            json={
                "chat_id": TG_CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception as e:
        print(f"[TG] Send error: {e}")


def trigger_github_scan(source: str = "AUTO") -> tuple[bool, str]:
    global last_run_str
    url = f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}/actions/workflows/{GH_WORKFLOW}/dispatches"
    headers = {
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    payload = {
        "ref": GH_BRANCH,
        "inputs": {
            "mode": "scan_and_grade",
            "start_bankroll": START_BANKROLL,
        },
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=20)
        if r.status_code == 204:
            last_run_str = f"{now_ist_str()} ({source})"
            print(f"[GH] Triggered successfully ({source}) at {last_run_str}")
            return True, "Triggered"
        err = f"HTTP {r.status_code}: {r.text[:150]}"
        print(f"[GH] Failed: {err}")
        return False, err
    except Exception as e:
        print(f"[GH] Exception: {e}")
        return False, str(e)


def scheduler_loop():
    global next_run_ts
    while True:
        should_fire = False
        with state_lock:
            if is_running and next_run_ts is not None and time.time() >= next_run_ts:
                should_fire = True
                # Drift-free exact 30-min step
                next_run_ts += INTERVAL_SEC
                if next_run_ts <= time.time():
                    next_run_ts = time.time() + INTERVAL_SEC
                nxt_str = now_ist_str(next_run_ts)

        if should_fire:
            ok, err = trigger_github_scan("30m AUTO")
            if not ok:
                send_tg(f"⚠️ <b>Auto-Scan Trigger Failed</b>\n<code>{err}</code>\nNext try: {nxt_str}")

        time.sleep(5)


def telegram_poll_loop():
    global is_running, next_run_ts
    offset = 0
    # Drop any old unread messages on boot
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/getUpdates",
            params={"timeout": 1},
            timeout=10,
        ).json()
        if r.get("result"):
            offset = r["result"][-1]["update_id"] + 1
    except Exception:
        pass

    print("[TG] Polling started...")
    while True:
        try:
            resp = requests.get(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/getUpdates",
                params={"offset": offset, "timeout": 25},
                timeout=35,
            ).json()

            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id", ""))
                text = str(msg.get("text") or "").strip().lower().split("@")[0]

                # Security: ignore messages from anyone else
                if chat_id != TG_CHAT_ID or not text.startswith("/"):
                    continue

                if text == "/start_scan":
                    with state_lock:
                        is_running = True
                        next_run_ts = time.time() + INTERVAL_SEC
                        nxt_str = now_ist_str(next_run_ts)
                    ok, err = trigger_github_scan("START")
                    if ok:
                        send_tg(
                            f"🟢 <b>AUTO-SCAN STARTED</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n"
                            f"🚀 Triggered scan <b>NOW</b> ({now_ist_str()})\n"
                            f"⏰ Next scan: <b>{nxt_str}</b> <i>(every 30 mins)</i>\n"
                            f"🛑 Send /stop_scan anytime to pause."
                        )
                    else:
                        send_tg(f"⚠️ <b>Failed to trigger scan:</b>\n<code>{err}</code>")

                elif text == "/stop_scan":
                    with state_lock:
                        is_running = False
                        next_run_ts = None
                    send_tg(
                        f"🔴 <b>AUTO-SCAN STOPPED</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"💤 Bot is paused ({now_ist_str()}).\n"
                        f"▶️ Send /start_scan to resume or /scan_now for a 1-time scan."
                    )

                elif text == "/scan_now":
                    ok, err = trigger_github_scan("MANUAL")
                    if ok:
                        send_tg(f"⚡ <b>Manual Scan Triggered</b> ({now_ist_str()})\n<i>Results will arrive in ~1-2 mins.</i>")
                    else:
                        send_tg(f"⚠️ <b>Manual Scan Failed:</b>\n<code>{err}</code>")

                elif text in ("/status", "/start", "/help"):
                    with state_lock:
                        st_lbl = "🟢 ON (Every 30 mins)" if is_running else "🔴 OFF (Paused)"
                        nxt_lbl = now_ist_str(next_run_ts) if (is_running and next_run_ts) else "—"
                    send_tg(
                        f"🤖 <b>TT Sniper Controller</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"• <b>Status:</b> {st_lbl}\n"
                        f"• <b>Last Trigger:</b> {last_run_str}\n"
                        f"• <b>Next Trigger:</b> {nxt_lbl}\n\n"
                        f"<b>Commands:</b>\n"
                        f"/start_scan — Run now + every 30m\n"
                        f"/stop_scan — Pause auto-scan\n"
                        f"/scan_now — 1-time manual scan\n"
                        f"/status — Check status"
                    )
        except Exception as e:
            print(f"[TG] Poll error: {e}")
            time.sleep(5)


# Start background threads once when Gunicorn loads the module
threading.Thread(target=scheduler_loop, daemon=True).start()
threading.Thread(target=telegram_poll_loop, daemon=True).start()


@app.route("/")
@app.route("/health")
def health():
    return "OK", 200


if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
