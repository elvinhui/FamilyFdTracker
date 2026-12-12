import os
import time
from datetime import date, datetime, timedelta

import schedule

from db import DynamoDBHandler
from notifier import Notifier, build_digest

REMINDER_WINDOW_DAYS = int(os.environ.get("REMINDER_WINDOW_DAYS", "7"))
REMINDER_TIME = os.environ.get("REMINDER_TIME", "09:00")
SCHEDULER_POLL_SECONDS = 60

db = DynamoDBHandler()
notifier = Notifier()


def check_maturing_deposits(today: date = None) -> bool:
    """
    Send one digest covering every ACTIVE deposit that is overdue or matures
    within REMINDER_WINDOW_DAYS. Overdue deposits keep showing up daily until
    they are renewed or archived, so a missed run never loses a reminder.
    """
    today = today or datetime.now().date()
    window_end = (today + timedelta(days=REMINDER_WINDOW_DAYS)).strftime("%Y-%m-%d")
    print(f"🔍 [{datetime.now()}] Checking deposits maturing on or before {window_end}...")

    due = db.get_active_deposits_maturing_by(window_end)
    message = build_digest(due, today)
    if message is None:
        print("✅ No deposits due. Nothing to send.")
        return True

    print(f"📬 {len(due)} deposit(s) due, sending digest.")
    return notifier.send_telegram_alert(message)


def safe_check_maturing_deposits() -> bool:
    """Run the check but never let an exception kill the scheduler loop."""
    try:
        return check_maturing_deposits()
    except Exception as e:
        print(f"❌ Maturity check failed, will retry at next schedule: {e}")
        return False


def run_scheduler():
    schedule.every().day.at(REMINDER_TIME).do(safe_check_maturing_deposits)
    print(f"🚀 Scheduler started (daily at {REMINDER_TIME}, TZ={os.environ.get('TZ', 'system default')}).")

    # Run once at startup so downtime at the scheduled time never skips a day
    safe_check_maturing_deposits()

    while True:
        schedule.run_pending()
        time.sleep(SCHEDULER_POLL_SECONDS)


if __name__ == "__main__":
    run_scheduler()
