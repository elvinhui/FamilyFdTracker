import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from bot_helpers import (
    is_authorized,
    format_deposit_card,
    format_deposit_list,
    validate_field_update,
    parse_gemini_nl_response,
    match_deposit_heuristically,
)

class TestBotHelpers(unittest.TestCase):
    def test_is_authorized(self):
        self.assertTrue(is_authorized(123456, "123456"))
        self.assertTrue(is_authorized("123456", "123456"))
        self.assertFalse(is_authorized(999999, "123456"))
        self.assertFalse(is_authorized("999999", "123456"))
        # If no allowed_chat_id is configured, allow for dev/open or check policy
        self.assertTrue(is_authorized(123456, None))
        self.assertTrue(is_authorized(123456, ""))

    def test_validate_field_update_amount(self):
        valid, val, msg = validate_field_update("principal_amount", "50000")
        self.assertTrue(valid)
        self.assertEqual(val, "50000.0")

        valid, val, msg = validate_field_update("principal_amount", "50,000.50")
        self.assertTrue(valid)
        self.assertEqual(val, "50000.5")

        valid, val, msg = validate_field_update("principal_amount", "-100")
        self.assertFalse(valid)

        valid, val, msg = validate_field_update("principal_amount", "abc")
        self.assertFalse(valid)

    def test_validate_field_update_rate(self):
        valid, val, msg = validate_field_update("interest_rate", "3.85")
        self.assertTrue(valid)
        self.assertEqual(val, "3.85")

        valid, val, msg = validate_field_update("interest_rate", "3.85%")
        self.assertTrue(valid)
        self.assertEqual(val, "3.85")

        valid, val, msg = validate_field_update("interest_rate", "150")
        self.assertFalse(valid)

    def test_validate_field_update_date(self):
        valid, val, msg = validate_field_update("maturity_date", "2025-12-31")
        self.assertTrue(valid)
        self.assertEqual(val, "2025-12-31")

        valid, val, msg = validate_field_update("maturity_date", "2025/12/31")
        self.assertTrue(valid)
        self.assertEqual(val, "2025-12-31")

        valid, val, msg = validate_field_update("maturity_date", "invalid-date")
        self.assertFalse(valid)

    def test_validate_field_update_bank_code(self):
        valid, val, msg = validate_field_update("bank_code", "mbb")
        self.assertTrue(valid)
        self.assertEqual(val, "MBB")

        valid, val, msg = validate_field_update("bank_code", "12345678")
        self.assertFalse(valid)

    def test_format_deposit_card(self):
        deposit = {
            'deposit_id': 'id-1',
            'bank_code': 'MBB',
            'account_tail': '****1234',
            'principal_amount': '50000',
            'interest_rate': '3.85',
            'maturity_date': '2025-12-31'
        }
        text = format_deposit_card(deposit, index=1)
        self.assertIn("1. 🏦 MBB", text)
        self.assertIn("****1234", text)
        self.assertIn("50,000", text)
        self.assertIn("3.85%", text)
        self.assertIn("2025-12-31", text)

    def test_parse_gemini_nl_response_clean(self):
        raw = '{"intent": "update", "deposit_id": "dep-1", "updates": {"principal_amount": "60000.0"}, "message": "Updated"}'
        parsed = parse_gemini_nl_response(raw)
        self.assertEqual(parsed.get("intent"), "update")
        self.assertEqual(parsed.get("deposit_id"), "dep-1")
        self.assertEqual(parsed.get("updates"), {"principal_amount": "60000.0"})

    def test_parse_gemini_nl_response_with_markdown(self):
        raw = '```json\n{"intent": "archive", "deposit_id": "dep-2", "message": "Archived"}\n```'
        parsed = parse_gemini_nl_response(raw)
        self.assertEqual(parsed.get("intent"), "archive")
        self.assertEqual(parsed.get("deposit_id"), "dep-2")

    def test_match_deposit_heuristically(self):
        deposits = [
            {'deposit_id': '1', 'bank_code': 'MBB', 'account_tail': '****1111'},
            {'deposit_id': '2', 'bank_code': 'PBB', 'account_tail': '****2222'},
        ]
        matches = match_deposit_heuristically("修改 MBB 的存款", deposits)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['deposit_id'], '1')

        matches = match_deposit_heuristically("把尾号 2222 的金额改成 5000", deposits)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['deposit_id'], '2')

if __name__ == '__main__':
    unittest.main()
