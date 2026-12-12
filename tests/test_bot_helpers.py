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
    validate_extracted_deposit,
    parse_gemini_deposit_list,
)

class TestBotHelpers(unittest.TestCase):
    def test_is_authorized(self):
        self.assertTrue(is_authorized(123456, "123456"))
        self.assertTrue(is_authorized("123456", "123456"))
        self.assertFalse(is_authorized(999999, "123456"))
        self.assertFalse(is_authorized("999999", "123456"))
        # 未配置 CHAT_ID 时必须拒绝访问 (fail closed)
        self.assertFalse(is_authorized(123456, None))
        self.assertFalse(is_authorized(123456, ""))
        self.assertFalse(is_authorized(123456, "   "))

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

    def test_validate_extracted_deposit_valid(self):
        item = {
            "bank_code": "mbb",
            "account_full": "1234-5678-90",
            "principal": 50000,
            "interest_rate": 3.85,
            "maturity_date": "2026/12/31",
        }
        ok, clean, errors = validate_extracted_deposit(item)
        self.assertTrue(ok)
        self.assertEqual(errors, [])
        self.assertEqual(clean, {
            "bank_code": "MBB",
            "account_full": "1234567890",
            "principal": 50000.0,
            "interest_rate": 3.85,
            "maturity_date": "2026-12-31",
        })

    def test_validate_extracted_deposit_missing_fields_rejected(self):
        ok, clean, errors = validate_extracted_deposit({"bank_code": "MBB"})
        self.assertFalse(ok)
        self.assertIsNone(clean)
        # 缺失的账号、本金、利率、到期日都要报错，不能用默认值顶替
        self.assertEqual(len(errors), 4)

    def test_validate_extracted_deposit_bad_values_rejected(self):
        item = {
            "bank_code": "MBB",
            "account_full": "12",
            "principal": "abc",
            "interest_rate": 3.85,
            "maturity_date": "1970-13-01",
        }
        ok, clean, errors = validate_extracted_deposit(item)
        self.assertFalse(ok)
        self.assertEqual(len(errors), 3)

    def test_validate_extracted_deposit_non_dict_rejected(self):
        ok, clean, errors = validate_extracted_deposit("garbage")
        self.assertFalse(ok)
        self.assertTrue(errors)

    def test_parse_gemini_deposit_list(self):
        self.assertEqual(len(parse_gemini_deposit_list('[{"a": 1}, {"a": 2},]')), 2)
        self.assertEqual(parse_gemini_deposit_list('```json\n{"a": 1}\n```'), [{"a": 1}])
        self.assertEqual(parse_gemini_deposit_list("not json at all"), [])
        self.assertEqual(parse_gemini_deposit_list('"just a string"'), [])

    def test_format_deposit_card_escapes_html(self):
        deposit = {'bank_code': 'A<B>&', 'account_tail': '****1234', 'principal_amount': '1',
                   'interest_rate': '3.85', 'maturity_date': '<x>'}
        text = format_deposit_card(deposit)
        self.assertIn('A&lt;B&gt;&amp;', text)
        self.assertIn('&lt;x&gt;', text)
        self.assertNotIn('<x>', text)

    def test_format_deposit_list_uses_html_bold(self):
        text = format_deposit_list([{'bank_code': 'MBB'}])
        self.assertIn('<b>', text)
        self.assertNotIn('*当前', text)

if __name__ == '__main__':
    unittest.main()
