import os
import sys
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

# Mock external deps before importing main
mock_boto3 = MagicMock()
sys.modules['boto3'] = mock_boto3
sys.modules['boto3.dynamodb'] = MagicMock()
sys.modules['boto3.dynamodb.conditions'] = MagicMock()
sys.modules['schedule'] = MagicMock()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from bot_helpers import evaluate_deposit_reminder, format_health_report
from notifier import Notifier
import main as scheduler_main


KL_TZ = ZoneInfo("Asia/Kuala_Lumpur")


class TestReminderLogic(unittest.TestCase):
    def test_stages_30_14_7_1_0_and_dedup(self):
        today = date(2026, 12, 20)

        # 31 days away -> not due yet
        dep_31 = {"maturity_date": "2027-01-20", "notified_stages": []}
        res = evaluate_deposit_reminder(dep_31, today=today)
        self.assertFalse(res["should_send"])
        self.assertEqual(res["reason"], "not_due_yet")

        # 30 days away -> stage "30"
        dep_30 = {"maturity_date": "2027-01-19", "notified_stages": []}
        res = evaluate_deposit_reminder(dep_30, today=today)
        self.assertTrue(res["should_send"])
        self.assertEqual(res["stage"], "30")
        self.assertEqual(res["updates"]["notified_stages"], ["30"])

        # Same stage already sent -> do not re-send
        dep_25_sent = {"maturity_date": "2027-01-14", "notified_stages": ["30"]}
        res = evaluate_deposit_reminder(dep_25_sent, today=today)
        self.assertFalse(res["should_send"])
        self.assertEqual(res["stage"], "30")
        self.assertEqual(res["reason"], "already_notified")

        # 14 days away -> stage "14"
        dep_14 = {"maturity_date": "2027-01-03", "notified_stages": ["30"]}
        res = evaluate_deposit_reminder(dep_14, today=today)
        self.assertTrue(res["should_send"])
        self.assertEqual(res["stage"], "14")
        self.assertEqual(res["updates"]["notified_stages"], ["30", "14"])

        # 1 day away -> stage "1"
        dep_1 = {"maturity_date": "2026-12-21", "notified_stages": ["30", "14", "7"]}
        res = evaluate_deposit_reminder(dep_1, today=today)
        self.assertTrue(res["should_send"])
        self.assertEqual(res["stage"], "1")

        # 0 days away -> stage "0"
        dep_0 = {"maturity_date": "2026-12-20", "notified_stages": ["30", "14", "7", "1"]}
        res = evaluate_deposit_reminder(dep_0, today=today)
        self.assertTrue(res["should_send"])
        self.assertEqual(res["stage"], "0")

    def test_downtime_catchup_only_sends_current_stage_once(self):
        # Scheduler was down at day 30 and day 14; recovers at day 5 -> ONLY sends stage "7"
        today = date(2026, 12, 20)
        dep = {"maturity_date": "2026-12-25", "notified_stages": []}
        res = evaluate_deposit_reminder(dep, today=today)
        self.assertTrue(res["should_send"])
        self.assertEqual(res["stage"], "7")
        self.assertEqual(res["updates"]["notified_stages"], ["7"])

        # Next day (4 days left), stage "7" is already recorded -> suppressed
        dep_after = {"maturity_date": "2026-12-25", "notified_stages": ["7"]}
        res2 = evaluate_deposit_reminder(dep_after, today=date(2026, 12, 21))
        self.assertFalse(res2["should_send"])
        self.assertEqual(res2["reason"], "already_notified")

    def test_overdue_first_and_every_7_days(self):
        dep = {"maturity_date": "2026-12-18", "notified_stages": ["0"]}

        # First overdue alert
        res1 = evaluate_deposit_reminder(dep, today=date(2026, 12, 20))
        self.assertTrue(res1["should_send"])
        self.assertEqual(res1["stage"], "overdue")
        self.assertEqual(res1["reason"], "overdue_first")
        self.assertEqual(res1["updates"]["last_overdue_notified_at"], "2026-12-20")

        # 6 days later -> cooldown, skip
        dep_notified = dict(dep, last_overdue_notified_at="2026-12-20")
        res2 = evaluate_deposit_reminder(dep_notified, today=date(2026, 12, 26))
        self.assertFalse(res2["should_send"])
        self.assertEqual(res2["reason"], "overdue_cooldown")

        # 7 days later -> repeat overdue alert
        res3 = evaluate_deposit_reminder(dep_notified, today=date(2026, 12, 27))
        self.assertTrue(res3["should_send"])
        self.assertEqual(res3["stage"], "overdue")
        self.assertEqual(res3["reason"], "overdue_repeat_7d")
        self.assertEqual(res3["updates"]["last_overdue_notified_at"], "2026-12-27")

    def test_snooze_suppresses_until_date(self):
        dep = {
            "maturity_date": "2026-12-22",
            "notified_stages": [],
            "snoozed_until": "2026-12-23",
        }
        # Before snoozed_until -> suppressed
        res_snoozed = evaluate_deposit_reminder(dep, today=date(2026, 12, 20))
        self.assertFalse(res_snoozed["should_send"])
        self.assertIn("snoozed", res_snoozed["reason"])

        # On snoozed_until -> reminder resumes
        res_resumed = evaluate_deposit_reminder(dep, today=date(2026, 12, 23))
        self.assertTrue(res_resumed["should_send"])
        self.assertEqual(res_resumed["stage"], "overdue")


class TestNotifierAndScheduler(unittest.TestCase):
    def test_notifier_formats_plain_text_rm_and_buttons(self):
        notifier = Notifier()
        dep = {
            "deposit_id": "dep-1",
            "owner": "爸爸",
            "bank_code": "MBB_SPECIAL*Bank",
            "account_tail": "****1234",
            "principal_amount": "50000",
            "interest_rate": "3.85",
            "maturity_date": "2026-12-27",
            "maturity_instruction": "本息续存",
        }
        msg = notifier.format_reminder_message(dep, days_left=7, stage="7")
        self.assertIn("爸爸", msg)
        self.assertIn("MBB_SPECIAL*Bank", msg)
        self.assertIn("****1234", msg)
        self.assertIn("RM 50,000.00", msg)
        self.assertIn("3.85%", msg)
        self.assertIn("2026-12-27", msg)
        self.assertIn("剩余 7 天", msg)

        kb = notifier.build_reminder_keyboard("dep-1")
        callbacks = [btn["callback_data"] for row in kb["inline_keyboard"] for btn in row]
        self.assertIn("renew:dep-1", callbacks)
        self.assertIn("arch:dep-1", callbacks)
        self.assertIn("snooze:dep-1:3", callbacks)

    def test_notifier_timeout_and_retry(self):
        with patch.dict(os.environ, {"BOT_TOKEN": "fake-token", "CHAT_ID": "12345"}):
            notifier = Notifier(timeout=10, max_retries=1, retry_delay=0)
            ok_resp = MagicMock()
            ok_resp.status = 200
            ok_resp.__enter__.return_value = ok_resp
            ok_resp.__exit__.return_value = None

            with patch("urllib.request.urlopen", side_effect=[TimeoutError("timeout"), ok_resp]) as mock_open:
                ok = notifier.send_telegram_alert("Hello plain text _with_ *chars*")
                self.assertTrue(ok)
                self.assertEqual(mock_open.call_count, 2)
                self.assertEqual(mock_open.call_args[1]["timeout"], 10)
                # Ensure no parse_mode Markdown is forced
                sent_body = mock_open.call_args[0][1].decode("utf-8")
                self.assertNotIn("parse_mode", sent_body)

    def test_scheduler_dry_run_does_not_send_or_mutate(self):
        mock_db = MagicMock()
        mock_notifier = MagicMock()
        mock_db.get_all_active_deposits.return_value = [
            {
                "deposit_id": "dep-1",
                "owner": "自己",
                "bank_code": "MBB",
                "account_tail": "****1234",
                "principal_amount": "50000",
                "interest_rate": "3.85",
                "maturity_date": "2026-12-25",
                "notified_stages": [],
            }
        ]
        summary = scheduler_main.check_maturing_deposits(
            db=mock_db,
            notifier=mock_notifier,
            today=date(2026, 12, 20),
            dry_run=True,
        )
        self.assertEqual(summary["checked_count"], 1)
        self.assertEqual(summary["would_send_count"], 1)
        self.assertEqual(summary["sent_count"], 0)
        mock_notifier.send_telegram_alert.assert_not_called()
        mock_db.update_deposit.assert_not_called()
        mock_db.record_scheduler_heartbeat.assert_not_called()

    def test_health_report_warns_after_25_hours(self):
        now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=KL_TZ)

        fresh_hb = {"last_run_at": "2026-12-20T09:00:00+08:00"}
        fresh_msg = format_health_report(fresh_hb, active_count=4, now=now)
        self.assertIn("ACTIVE 存单数: 4", fresh_msg)
        self.assertIn("心跳正常", fresh_msg)
        self.assertNotIn("超过 25 小时", fresh_msg)

        stale_hb = {"last_run_at": "2026-12-19T10:00:00+08:00"}
        stale_msg = format_health_report(stale_hb, active_count=4, now=now)
        self.assertIn("⚠️ 警告", stale_msg)
        self.assertIn("25 小时", stale_msg)

        missing_msg = format_health_report(None, active_count=0, now=now)
        self.assertIn("⚠️ 警告", missing_msg)


if __name__ == '__main__':
    unittest.main()
