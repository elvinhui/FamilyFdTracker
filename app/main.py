import argparse
import time
from pathlib import Path
from typing import Optional, Dict, Any
from datetime import date

import schedule

from db import DynamoDBHandler, now_kl_iso
from notifier import Notifier
from bot_helpers import evaluate_deposit_reminder, kl_now, kl_today


SCHEDULER_HEARTBEAT_FILE = Path("/tmp/scheduler_heartbeat")


def touch_liveness_file():
    """Update container liveness file for Docker healthcheck."""
    try:
        SCHEDULER_HEARTBEAT_FILE.write_text(now_kl_iso(), encoding="utf-8")
    except OSError as e:
        print(f"Warning: could not update liveness file: {e}")


def check_maturing_deposits(
    db: Optional[DynamoDBHandler] = None,
    notifier: Optional[Notifier] = None,
    today: Optional[date] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Daily check over all ACTIVE deposits using stage-based reminder evaluation
    (30/14/7/1/0 days + overdue initial & 7-day repeat + snoozed_until).
    Records a scheduler heartbeat in DynamoDB after each real run.
    """
    db_handler = db or DynamoDBHandler()
    notif = notifier or Notifier()
    ref_today = today or kl_today()
    mode_tag = "[DRY-RUN] " if dry_run else ""

    print(f"[{kl_now().isoformat(timespec='seconds')}] {mode_tag}Running daily reminder check (today={ref_today})...")

    active_items = db_handler.get_all_active_deposits()
    checked_count = len(active_items)
    sent_count = 0
    would_send_count = 0

    for item in active_items:
        dep_id = item.get("deposit_id", "")
        bank = item.get("bank_code", "UNK")
        tail = item.get("account_tail", "****")
        owner = item.get("owner") or "未指定"
        mat_date = item.get("maturity_date", "N/A")

        decision = evaluate_deposit_reminder(item, today=ref_today)
        stage = decision["stage"]
        days_left = decision["days_left"]
        reason = decision["reason"]

        if not decision["should_send"]:
            print(
                f"  {mode_tag}SKIP  {dep_id[:8]} | {owner} | {bank} {tail} | mat={mat_date} | "
                f"days_left={days_left} | stage={stage} | reason={reason}"
            )
            continue

        msg = notif.format_reminder_message(item, days_left=days_left, stage=stage)
        keyboard = notif.build_reminder_keyboard(dep_id)

        if dry_run:
            would_send_count += 1
            print(
                f"  {mode_tag}WOULD_SEND {dep_id[:8]} | {owner} | {bank} {tail} | mat={mat_date} | "
                f"days_left={days_left} | stage={stage} | reason={reason} | updates={decision['updates']}"
            )
            continue

        ok = notif.send_telegram_alert(msg, reply_markup=keyboard)
        if ok:
            sent_count += 1
            if decision["updates"]:
                updated = db_handler.update_deposit(dep_id, decision["updates"])
                if not updated:
                    print(f"  WARNING: sent alert for {dep_id[:8]} but failed to persist {decision['updates']}")
            print(
                f"  SENT  {dep_id[:8]} | {owner} | {bank} {tail} | mat={mat_date} | "
                f"days_left={days_left} | stage={stage} | reason={reason}"
            )
        else:
            print(
                f"  FAILED {dep_id[:8]} | {owner} | {bank} {tail} | mat={mat_date} | "
                f"days_left={days_left} | stage={stage}"
            )

        time.sleep(1)

    if not dry_run:
        db_handler.record_scheduler_heartbeat(
            timestamp_iso=now_kl_iso(),
            checked_count=checked_count,
            sent_count=sent_count,
        )

    touch_liveness_file()

    summary = {
        "today": ref_today.strftime("%Y-%m-%d"),
        "dry_run": dry_run,
        "checked_count": checked_count,
        "sent_count": sent_count,
        "would_send_count": would_send_count,
    }
    print(f"[{kl_now().isoformat(timespec='seconds')}] {mode_tag}Check complete: {summary}")
    return summary


def run_scheduler():
    db = DynamoDBHandler()
    notifier = Notifier()

    # Schedule daily check at 09:00 Asia/Kuala_Lumpur (container TZ=Asia/Kuala_Lumpur)
    schedule.every().day.at("09:00").do(check_maturing_deposits, db=db, notifier=notifier, dry_run=False)

    print(f"[{kl_now().isoformat(timespec='seconds')}] Scheduler started (TZ=Asia/Kuala_Lumpur). Running startup catch-up check...")
    # Safe and idempotent because notified_stages prevents duplicates; also records initial heartbeat
    check_maturing_deposits(db=db, notifier=notifier, dry_run=False)

    while True:
        schedule.run_pending()
        touch_liveness_file()
        time.sleep(60)


def parse_args():
    parser = argparse.ArgumentParser(description="Family FD Tracker Reminder Scheduler")
    parser.add_argument("--dry-run", action="store_true", help="Run reminder check once without sending alerts or writing DB")
    parser.add_argument("--check-once", action="store_true", help="Run reminder check once and exit")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.dry_run:
        check_maturing_deposits(dry_run=True)
    elif args.check_once:
        check_maturing_deposits(dry_run=False)
    else:
        run_scheduler()
