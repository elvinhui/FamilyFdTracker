import os
import sys
import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from notifier import Notifier, build_digest

TODAY = date(2026, 12, 12)


def dep(bank, tail, rate, maturity):
    return {
        'deposit_id': f'{bank}-{tail}',
        'bank_code': bank,
        'account_tail': f'****{tail}',
        'principal_amount': '50000.0',
        'interest_rate': rate,
        'maturity_date': maturity,
    }


class TestBuildDigest(unittest.TestCase):
    def test_no_deposits_returns_none(self):
        self.assertIsNone(build_digest([], TODAY))

    def test_groups_and_sorts_by_maturity(self):
        deposits = [
            dep('PBB', '2222', '4.05', '2026-12-19'),
            dep('MBB', '1111', '3.85', '2026-12-12'),
            dep('HLB', '3333', '3.50', '2026-12-01'),
            dep('CIMB', '4444', '3.90', '2026-12-15'),
        ]
        text = build_digest(deposits, TODAY)

        # 分组顺序：已过期 → 今天 → 即将到期
        overdue = text.index('已过期')
        today = text.index('今天到期')
        upcoming = text.index('即将到期')
        self.assertLess(overdue, today)
        self.assertLess(today, upcoming)
        self.assertLess(text.index('HLB'), text.index('MBB'))
        self.assertLess(text.index('CIMB'), text.index('PBB'))
        self.assertIn('****1111', text)
        self.assertIn('3.85%', text)
        self.assertIn('11 天前', text)
        self.assertIn('3 天后', text)
        self.assertIn('2026-12-12', text)

    def test_omits_principal(self):
        text = build_digest([dep('MBB', '1111', '3.85', '2026-12-13')], TODAY)
        self.assertNotIn('50000', text)
        self.assertNotIn('50,000', text)

    def test_escapes_html_in_fields(self):
        text = build_digest([dep('A<B>', '1111', '3.85', '2026-12-13')], TODAY)
        self.assertIn('A&lt;B&gt;', text)
        self.assertNotIn('A<B>', text)

    def test_skips_unparseable_dates_without_crashing(self):
        deposits = [dep('MBB', '1111', '3.85', 'not-a-date'), dep('PBB', '2222', '4.0', '2026-12-13')]
        text = build_digest(deposits, TODAY)
        self.assertIn('PBB', text)
        self.assertIn('not-a-date', text)


def fake_response(status, body):
    response = MagicMock()
    response.status = status
    response.read.return_value = json.dumps(body).encode('utf-8')
    response.__enter__.return_value = response
    return response


class TestSendTelegramAlert(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"BOT_TOKEN": "t", "CHAT_ID": "1"}):
            self.notifier = Notifier()

    def test_sends_html_and_returns_true_on_ok(self):
        with patch('notifier.urllib.request.urlopen', return_value=fake_response(200, {"ok": True})) as urlopen:
            self.assertTrue(self.notifier.send_telegram_alert("hi"))
        request = urlopen.call_args[0][0]
        payload = json.loads(urlopen.call_args[0][1].decode('utf-8'))
        self.assertEqual(payload['parse_mode'], 'HTML')
        self.assertIn('/sendMessage', request.full_url)

    def test_returns_false_when_telegram_says_not_ok(self):
        body = {"ok": False, "description": "Bad Request: can't parse entities"}
        with patch('notifier.urllib.request.urlopen', return_value=fake_response(200, body)):
            self.assertFalse(self.notifier.send_telegram_alert("hi"))

    def test_returns_false_on_network_error(self):
        with patch('notifier.urllib.request.urlopen', side_effect=OSError("down")):
            self.assertFalse(self.notifier.send_telegram_alert("hi"))


if __name__ == '__main__':
    unittest.main()
