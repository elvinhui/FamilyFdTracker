import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from bot_helpers import (
    is_auth_configured,
    is_authorized,
    format_deposit_card,
    format_deposit_list,
    validate_field_update,
    build_ocr_prompt,
    parse_gemini_ocr_response,
    validate_ocr_record,
    is_duplicate_deposit,
    format_ocr_preview_card,
    format_nl_preview,
    parse_gemini_nl_response,
    match_deposit_heuristically,
)


class TestBotHelpers(unittest.TestCase):
    def test_is_authorized_fail_closed_and_legacy_chat_id(self):
        # Legacy CHAT_ID compatibility
        self.assertTrue(is_authorized(123456, "123456"))
        self.assertTrue(is_authorized("123456", "123456"))
        self.assertFalse(is_authorized(999999, "123456"))
        self.assertFalse(is_authorized("999999", "123456"))
        # Fail-closed when unconfigured
        self.assertFalse(is_authorized(123456, None))
        self.assertFalse(is_authorized(123456, ""))
        self.assertFalse(is_authorized(123456, "   "))
        self.assertFalse(is_auth_configured(None, None))
        self.assertFalse(is_auth_configured("", "  "))

    def test_is_authorized_allowed_user_ids(self):
        # ALLOWED_USER_IDS validates effective_user.id
        self.assertTrue(is_authorized(chat_id=999, allowed_chat_id=None, user_id=111, allowed_user_ids="111, 222"))
        self.assertTrue(is_authorized(chat_id=999, allowed_chat_id=None, user_id="222", allowed_user_ids="111,222"))
        self.assertFalse(is_authorized(chat_id=999, allowed_chat_id=None, user_id=333, allowed_user_ids="111,222"))
        self.assertFalse(is_authorized(chat_id=999, allowed_chat_id=None, user_id=None, allowed_user_ids="111,222"))
        # When ALLOWED_USER_IDS is set, it takes precedence over CHAT_ID
        self.assertFalse(is_authorized(chat_id=123456, allowed_chat_id="123456", user_id=333, allowed_user_ids="111,222"))
        self.assertTrue(is_auth_configured(None, "111,222"))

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

        valid, val, msg = validate_field_update("interest_rate", "0")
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

        valid, val, msg = validate_field_update("bank_code", "UNK")
        self.assertFalse(valid)

    def test_ocr_prompt_extracts_tail_only(self):
        prompt = build_ocr_prompt()
        self.assertIn("account_tail", prompt)
        self.assertNotIn('"account_full"', prompt)

    def test_validate_ocr_record_valid(self):
        item = {
            "bank_code": "mbb",
            "account_tail": "5678",
            "principal": 50000,
            "interest_rate": 3.85,
            "maturity_date": "2027-06-30",
        }
        ok, norm, errs = validate_ocr_record(item, today=date(2026, 12, 20))
        self.assertTrue(ok)
        self.assertEqual(errs, [])
        self.assertEqual(norm["bank_code"], "MBB")
        self.assertEqual(norm["account_tail"], "****5678")
        self.assertEqual(norm["principal_amount"], 50000.0)
        self.assertEqual(norm["interest_rate"], 3.85)
        self.assertEqual(norm["maturity_date"], "2027-06-30")

    def test_validate_ocr_record_rejects_invalid_and_placeholders(self):
        bad_item = {
            "bank_code": "UNK",
            "account_tail": "",
            "principal": 0,
            "interest_rate": 99,
            "maturity_date": "1970-01-01",
        }
        ok, norm, errs = validate_ocr_record(bad_item, today=date(2026, 12, 20))
        self.assertFalse(ok)
        self.assertEqual(len(errs), 5)

        past_item = {
            "bank_code": "PBB",
            "account_tail": "1234",
            "principal": 10000,
            "interest_rate": 3.5,
            "maturity_date": "2026-12-19",
        }
        ok, _, errs = validate_ocr_record(past_item, today=date(2026, 12, 20))
        self.assertFalse(ok)
        self.assertTrue(any("早于今天" in e for e in errs))

    def test_is_duplicate_deposit(self):
        active = [
            {
                "deposit_id": "d1",
                "bank_code": "MBB",
                "account_tail": "****1234",
                "principal_amount": "50000.0",
                "maturity_date": "2027-06-30",
            }
        ]
        dup_cand = {
            "bank_code": "mbb",
            "account_tail": "1234",
            "principal_amount": 50000,
            "maturity_date": "2027-06-30",
        }
        diff_cand = {
            "bank_code": "MBB",
            "account_tail": "1234",
            "principal_amount": 60000,
            "maturity_date": "2027-06-30",
        }
        self.assertTrue(is_duplicate_deposit(dup_cand, active))
        self.assertFalse(is_duplicate_deposit(diff_cand, active))

    def test_format_ocr_preview_card_states(self):
        rec = {
            "bank_code": "MBB",
            "account_tail": "****1234",
            "principal_amount": 50000.0,
            "interest_rate": 3.85,
            "maturity_date": "2027-06-30",
        }
        invalid_card = format_ocr_preview_card(rec, 1, 1, ["本金金额必须大于 0"], False)
        self.assertIn("🔴", invalid_card)
        self.assertIn("本金金额必须大于 0", invalid_card)

        dup_card = format_ocr_preview_card(rec, 1, 1, [], True)
        self.assertIn("重复", dup_card)

    def test_format_nl_preview(self):
        dep = {
            "deposit_id": "dep-12345678",
            "bank_code": "MBB",
            "account_tail": "****1234",
            "principal_amount": "50000.0",
            "interest_rate": "3.85",
            "maturity_date": "2027-06-30",
        }
        upd_text = format_nl_preview("update", dep, {"principal_amount": "60000.0"})
        self.assertIn("50000.0 → 60000.0", upd_text)
        arch_text = format_nl_preview("archive", dep)
        self.assertIn("ACTIVE → CLOSED", arch_text)

    def test_format_deposit_card(self):
        deposit = {
            'deposit_id': 'id-1',
            'owner': '爸爸',
            'bank_code': 'MBB',
            'account_tail': '****1234',
            'principal_amount': '50000',
            'interest_rate': '3.85',
            'maturity_date': '2026-12-31'
        }
        text = format_deposit_card(deposit, index=1, today=date(2026, 12, 20))
        self.assertIn("1. 🏦 MBB | 👤 爸爸", text)
        self.assertIn("****1234", text)
        self.assertIn("RM 50,000.00", text)
        self.assertNotIn("$50,000", text)
        self.assertIn("3.85%", text)
        self.assertIn("2026-12-31", text)
        self.assertIn("剩余 11 天", text)

    def test_format_deposit_list_sorted_and_paginated(self):
        from bot_helpers import sort_deposits_by_maturity, paginate_deposits, suggest_renewal_maturity_date
        deposits = [
            {'deposit_id': f'd{i}', 'bank_code': 'MBB', 'account_tail': f'****000{i}',
             'principal_amount': '10000', 'interest_rate': '3.5',
             'maturity_date': f'2027-0{(i % 9) + 1}-15'}
            for i in range(12)
        ]
        sorted_deps = sort_deposits_by_maturity(deposits)
        dates = [d['maturity_date'] for d in sorted_deps]
        self.assertEqual(dates, sorted(dates))

        page1_items, cur, total_pages, start = paginate_deposits(sorted_deps, page=1, page_size=5)
        self.assertEqual(len(page1_items), 5)
        self.assertEqual(cur, 1)
        self.assertEqual(total_pages, 3)
        self.assertEqual(start, 1)

        text_p1 = format_deposit_list(deposits, page=1, page_size=5, today=date(2026, 12, 20))
        self.assertIn("第 1/3 页", text_p1)
        self.assertLess(len(text_p1), 4096)

        suggested, reason = suggest_renewal_maturity_date(
            {'maturity_date': '2026-12-31', 'tenure_months': 6},
            today=date(2026, 12, 20),
        )
        self.assertEqual(suggested, '2027-06-30')
        self.assertIn("6 个月", reason)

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

    def test_parse_gemini_ocr_response(self):
        raw = '```json\n[{"bank_code": "MBB", "account_tail": "1234"}]\n```'
        parsed = parse_gemini_ocr_response(raw)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["bank_code"], "MBB")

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
