import os
import sys
import unittest
from datetime import date
from unittest.mock import MagicMock

# Pre-mock external dependencies before importing main
mock_boto3 = MagicMock()
sys.modules['boto3'] = mock_boto3
sys.modules['boto3.dynamodb'] = MagicMock()
sys.modules['boto3.dynamodb.conditions'] = MagicMock()
sys.modules['schedule'] = MagicMock()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import main

TODAY = date(2026, 12, 12)
DEPOSIT = {
    'deposit_id': 'dep-1',
    'bank_code': 'MBB',
    'account_tail': '****1111',
    'interest_rate': '3.85',
    'maturity_date': '2026-12-15',
}


class TestCheckMaturingDeposits(unittest.TestCase):
    def setUp(self):
        self.mock_db = MagicMock()
        self.mock_notifier = MagicMock()
        main.db = self.mock_db
        main.notifier = self.mock_notifier

    def test_queries_window_including_overdue_and_sends_one_digest(self):
        self.mock_db.get_active_deposits_maturing_by.return_value = [DEPOSIT, dict(DEPOSIT, deposit_id='dep-2')]
        self.mock_notifier.send_telegram_alert.return_value = True

        result = main.check_maturing_deposits(TODAY)

        self.assertTrue(result)
        self.mock_db.get_active_deposits_maturing_by.assert_called_once_with('2026-12-19')
        self.mock_notifier.send_telegram_alert.assert_called_once()
        self.assertIn('MBB', self.mock_notifier.send_telegram_alert.call_args[0][0])

    def test_sends_nothing_when_no_deposits_due(self):
        self.mock_db.get_active_deposits_maturing_by.return_value = []
        self.assertTrue(main.check_maturing_deposits(TODAY))
        self.mock_notifier.send_telegram_alert.assert_not_called()

    def test_returns_false_when_send_fails(self):
        self.mock_db.get_active_deposits_maturing_by.return_value = [DEPOSIT]
        self.mock_notifier.send_telegram_alert.return_value = False
        self.assertFalse(main.check_maturing_deposits(TODAY))

    def test_safe_check_swallows_exceptions(self):
        # 一次失败不能让调度循环崩溃，否则之后所有提醒都会静默消失
        self.mock_db.get_active_deposits_maturing_by.side_effect = Exception("DynamoDB down")
        self.assertFalse(main.safe_check_maturing_deposits())


if __name__ == '__main__':
    unittest.main()
