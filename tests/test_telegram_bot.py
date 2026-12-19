import os
import sys
import json
import unittest
from unittest.mock import MagicMock, AsyncMock, patch

# Pre-mock dependencies before importing telegram_bot
mock_boto3 = MagicMock()
mock_dynamodb = MagicMock()
mock_boto3.resource.return_value = mock_dynamodb
sys.modules['boto3'] = mock_boto3
sys.modules['boto3.dynamodb'] = MagicMock()
sys.modules['boto3.dynamodb.conditions'] = MagicMock()

mock_genai = MagicMock()
sys.modules['google'] = MagicMock()
sys.modules['google.generativeai'] = mock_genai

mock_telegram = MagicMock()
mock_telegram_ext = MagicMock()
sys.modules['telegram'] = mock_telegram
sys.modules['telegram.ext'] = mock_telegram_ext

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import telegram_bot


class TestTelegramBotHandlers(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mock_db = MagicMock()
        self.mock_model = MagicMock()
        telegram_bot.db = self.mock_db
        telegram_bot.model = self.mock_model

    async def test_check_auth_authorized_legacy_chat_id(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            authorized = await telegram_bot.check_auth(update)
            self.assertTrue(authorized)

    async def test_check_auth_fail_closed_when_unconfigured(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.effective_message.reply_text = AsyncMock()
        with patch.dict(os.environ, {}, clear=True):
            authorized = await telegram_bot.check_auth(update)
            self.assertFalse(authorized)
            update.effective_message.reply_text.assert_called_once()

    async def test_check_auth_allowed_user_ids(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = -100999
        update.effective_user.id = 222
        with patch.dict(os.environ, {"ALLOWED_USER_IDS": "111,222"}, clear=True):
            self.assertTrue(await telegram_bot.check_auth(update))

        update.effective_user.id = 333
        update.effective_message.reply_text = AsyncMock()
        with patch.dict(os.environ, {"ALLOWED_USER_IDS": "111,222"}, clear=True):
            self.assertFalse(await telegram_bot.check_auth(update))

    async def test_check_auth_unauthorized(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 999999
        update.effective_user.id = 999999
        update.effective_message.reply_text = AsyncMock()
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            authorized = await telegram_bot.check_auth(update)
            self.assertFalse(authorized)
            update.effective_message.reply_text.assert_called_once()
            self.assertIn("权限", update.effective_message.reply_text.call_args[0][0])

    async def test_handle_text_message_pending_edit_success(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.text = "65000"
        update.message.reply_text = AsyncMock()

        context = MagicMock()
        context.user_data = {
            'pending_edit': {
                'deposit_id': 'dep-1',
                'field': 'principal_amount'
            }
        }

        self.mock_db.update_deposit.return_value = True
        self.mock_db.get_deposit_by_id.return_value = {
            'deposit_id': 'dep-1',
            'bank_code': 'MBB',
            'principal_amount': '65000.0',
            'interest_rate': '3.85',
            'maturity_date': '2025-12-31',
            'account_tail': '****1234'
        }

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_text_message(update, context)

        self.mock_db.update_deposit.assert_called_once_with('dep-1', {'principal_amount': '65000.0'})
        self.assertNotIn('pending_edit', context.user_data)
        update.message.reply_text.assert_called_once()
        self.assertIn("修改成功", update.message.reply_text.call_args[0][0])

    async def test_handle_text_message_pending_edit_invalid_input(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.text = "-500"
        update.message.reply_text = AsyncMock()

        context = MagicMock()
        context.user_data = {
            'pending_edit': {
                'deposit_id': 'dep-1',
                'field': 'principal_amount'
            }
        }

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_text_message(update, context)

        self.mock_db.update_deposit.assert_not_called()
        self.assertIn('pending_edit', context.user_data)
        self.assertIn("必须大于 0", update.message.reply_text.call_args[0][0])

    async def test_handle_callback_query_confirm_arch(self):
        update = MagicMock()
        query = MagicMock()
        update.callback_query = query
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.message.chat_id = 123456
        query.from_user.id = 123456
        query.data = "confirm_arch:dep-1"

        self.mock_db.archive_deposit.return_value = True

        context = MagicMock()
        context.user_data = {}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(update, context)

        query.answer.assert_called_once()
        self.mock_db.archive_deposit.assert_called_once_with('dep-1')
        query.edit_message_text.assert_called_once()
        self.assertIn("归档", query.edit_message_text.call_args[0][0])

    async def test_ocr_preview_then_confirm_flow(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.user_data = {}

        async def fake_download(path):
            with open(path, "wb") as f:
                f.write(b"fake-image-bytes")

        file_obj = MagicMock()
        file_obj.download_to_drive = AsyncMock(side_effect=fake_download)

        fake_resp = MagicMock()
        fake_resp.text = json.dumps([
            {
                "bank_code": "MBB",
                "account_tail": "1234",
                "principal": 50000,
                "interest_rate": 3.85,
                "maturity_date": "2027-06-30",
            },
            {
                "bank_code": "UNK",
                "account_tail": "",
                "principal": 0,
                "interest_rate": 0,
                "maturity_date": "1970-01-01",
            },
        ])
        self.mock_model.generate_content.return_value = fake_resp
        self.mock_db.get_all_active_deposits.return_value = []

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.process_document_or_photo(update, context, file_obj, "test.jpg", ".jpg")

        # Must NOT write to DB directly before confirmation
        self.mock_db.add_deposit.assert_not_called()
        # Only valid record gets a pending confirmation token
        self.assertEqual(len(context.user_data['pending_ocr']), 1)
        token = next(iter(context.user_data['pending_ocr'].keys()))
        # Invalid record preview was sent with red error marker
        replies = [c[0][0] for c in update.message.reply_text.call_args_list]
        self.assertTrue(any("🔴" in r for r in replies))

        # Now confirm via callback
        cb_update = MagicMock()
        query = MagicMock()
        cb_update.callback_query = query
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.message.chat_id = 123456
        query.from_user.id = 123456
        query.data = f"ocr_ok:{token}"

        self.mock_db.add_deposit.return_value = "new-dep-id"
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(cb_update, context)

        self.mock_db.add_deposit.assert_called_once_with(
            bank_code="MBB",
            account_full="****1234",
            principal=50000.0,
            interest_rate=3.85,
            maturity_date="2027-06-30",
        )
        self.assertIn("入库", query.edit_message_text.call_args[0][0])

    async def test_ocr_duplicate_skipped_on_confirm(self):
        cb_update = MagicMock()
        query = MagicMock()
        cb_update.callback_query = query
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.message.chat_id = 123456
        query.from_user.id = 123456
        query.data = "ocr_ok:tok1"

        context = MagicMock()
        context.user_data = {
            "pending_ocr": {
                "tok1": {
                    "record": {
                        "bank_code": "MBB",
                        "account_tail": "****1234",
                        "principal_amount": 50000.0,
                        "interest_rate": 3.85,
                        "maturity_date": "2027-06-30",
                    },
                    "is_duplicate": True,
                }
            }
        }
        self.mock_db.get_all_active_deposits.return_value = [
            {
                "deposit_id": "existing-1",
                "bank_code": "MBB",
                "account_tail": "****1234",
                "principal_amount": "50000.0",
                "maturity_date": "2027-06-30",
            }
        ]

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(cb_update, context)

        self.mock_db.add_deposit.assert_not_called()
        self.assertIn("跳过", query.edit_message_text.call_args[0][0])

    async def test_ocr_temp_file_deleted_on_gemini_error(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.user_data = {}

        created_paths = []

        async def fake_download(path):
            created_paths.append(path)
            with open(path, "wb") as f:
                f.write(b"bytes")

        file_obj = MagicMock()
        file_obj.download_to_drive = AsyncMock(side_effect=fake_download)
        self.mock_model.generate_content.side_effect = RuntimeError("Gemini timeout")

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.process_document_or_photo(update, context, file_obj, "err.jpg", ".jpg")

        self.assertEqual(len(created_paths), 1)
        self.assertFalse(os.path.exists(created_paths[0]))

    async def test_nl_update_requires_preview_and_checks_return_value(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.text = "把 MBB 的金额改成 60000"
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.user_data = {}

        active_dep = {
            "deposit_id": "dep-1",
            "bank_code": "MBB",
            "account_tail": "****1234",
            "principal_amount": "50000.0",
            "interest_rate": "3.85",
            "maturity_date": "2027-06-30",
        }
        self.mock_db.get_all_active_deposits.return_value = [active_dep]
        fake_resp = MagicMock()
        fake_resp.text = json.dumps({
            "intent": "update",
            "deposit_id": "dep-1",
            "updates": {"principal_amount": "60000.0"},
            "message": "将金额改为 60000",
        })
        self.mock_model.generate_content.return_value = fake_resp

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_text_message(update, context)

        # Must NOT update immediately before confirmation
        self.mock_db.update_deposit.assert_not_called()
        self.assertEqual(len(context.user_data['pending_nl']), 1)
        token = next(iter(context.user_data['pending_nl'].keys()))
        preview_msg = update.message.reply_text.call_args_list[-1][0][0]
        self.assertIn("50000.0 → 60000.0", preview_msg)

        # Simulate DB failure on confirm -> must report failure honestly
        cb_update = MagicMock()
        query = MagicMock()
        cb_update.callback_query = query
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.message.chat_id = 123456
        query.from_user.id = 123456
        query.data = f"nl_ok:{token}"

        self.mock_db.get_deposit_by_id.return_value = active_dep
        self.mock_db.update_deposit.return_value = False
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(cb_update, context)

        self.mock_db.update_deposit.assert_called_once_with("dep-1", {"principal_amount": "60000.0"})
        self.assertIn("失败", query.edit_message_text.call_args[0][0])

    async def test_nl_rejects_unknown_deposit_id(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.text = "归档不存在的存单"
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.user_data = {}

        self.mock_db.get_all_active_deposits.return_value = [
            {
                "deposit_id": "dep-real",
                "bank_code": "MBB",
                "account_tail": "****1234",
                "principal_amount": "50000.0",
                "interest_rate": "3.85",
                "maturity_date": "2027-06-30",
            }
        ]
        fake_resp = MagicMock()
        fake_resp.text = json.dumps({
            "intent": "archive",
            "deposit_id": "dep-hallucinated",
            "message": "归档",
        })
        self.mock_model.generate_content.return_value = fake_resp

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_text_message(update, context)

        self.mock_db.archive_deposit.assert_not_called()
        self.assertFalse(context.user_data.get('pending_nl'))
        self.assertIn("无法匹配", update.message.reply_text.call_args_list[-1][0][0])

    async def test_renewal_full_flow_creates_new_and_archives_old(self):
        old_dep = {
            "deposit_id": "dep-old",
            "owner": "爸爸",
            "bank_code": "MBB",
            "account_tail": "****1234",
            "principal_amount": "50000.0",
            "interest_rate": "3.60",
            "maturity_date": "2026-12-31",
            "tenure_months": 6,
            "maturity_instruction": "本息续存",
        }
        self.mock_db.get_deposit_by_id.return_value = old_dep
        context = MagicMock()
        context.user_data = {}

        # Step 1: Click [🔄 续存]
        cb1 = MagicMock()
        q1 = MagicMock()
        cb1.callback_query = q1
        q1.answer = AsyncMock()
        q1.message.chat_id = 123456
        q1.from_user.id = 123456
        q1.message.reply_text = AsyncMock()
        q1.data = "renew:dep-old"

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(cb1, context)
        self.assertEqual(context.user_data["pending_renew"]["step"], "rate")

        # Step 2: Reply with new rate
        m_rate = MagicMock()
        m_rate.callback_query = None
        m_rate.effective_chat.id = 123456
        m_rate.effective_user.id = 123456
        m_rate.message.text = "4.05%"
        m_rate.message.reply_text = AsyncMock()

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_text_message(m_rate, context)
        self.assertEqual(context.user_data["pending_renew"]["step"], "date")
        self.assertEqual(context.user_data["pending_renew"]["new_rate"], "4.05")

        # Step 3: Reply with new maturity date
        m_date = MagicMock()
        m_date.callback_query = None
        m_date.effective_chat.id = 123456
        m_date.effective_user.id = 123456
        m_date.message.text = "2027-06-30"
        m_date.message.reply_text = AsyncMock()

        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_text_message(m_date, context)
        self.assertEqual(context.user_data["pending_renew"]["step"], "confirm")
        self.mock_db.renew_deposit.assert_not_called()

        # Step 4: Confirm renewal
        cb2 = MagicMock()
        q2 = MagicMock()
        cb2.callback_query = q2
        q2.answer = AsyncMock()
        q2.edit_message_text = AsyncMock()
        q2.message.chat_id = 123456
        q2.from_user.id = 123456
        q2.data = "renew_confirm"

        self.mock_db.renew_deposit.return_value = {
            "deposit_id": "dep-new",
            "owner": "爸爸",
            "bank_code": "MBB",
            "account_tail": "****1234",
            "principal_amount": "50000.0",
            "interest_rate": "4.05",
            "maturity_date": "2027-06-30",
            "renewed_from_id": "dep-old",
        }
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(cb2, context)

        self.mock_db.renew_deposit.assert_called_once_with(
            old_deposit_id="dep-old",
            new_interest_rate=4.05,
            new_maturity_date="2027-06-30",
            new_placement_date="2026-12-31",
        )
        self.assertIn("续存成功", q2.edit_message_text.call_args[0][0])

    async def test_snooze_callback_updates_snoozed_until(self):
        cb = MagicMock()
        q = MagicMock()
        cb.callback_query = q
        q.answer = AsyncMock()
        q.edit_message_text = AsyncMock()
        q.message.chat_id = 123456
        q.from_user.id = 123456
        q.data = "snooze:dep-1:3"

        self.mock_db.get_deposit_by_id.return_value = {"deposit_id": "dep-1", "bank_code": "MBB"}
        self.mock_db.update_deposit.return_value = True

        context = MagicMock()
        context.user_data = {}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.handle_callback_query(cb, context)

        self.mock_db.update_deposit.assert_called_once()
        dep_arg, upd_arg = self.mock_db.update_deposit.call_args[0]
        self.assertEqual(dep_arg, "dep-1")
        self.assertIn("snoozed_until", upd_arg)
        self.assertIn("3 天后", q.edit_message_text.call_args[0][0])

    async def test_health_command_reports_heartbeat_and_count(self):
        update = MagicMock()
        update.callback_query = None
        update.effective_chat.id = 123456
        update.effective_user.id = 123456
        update.message.reply_text = AsyncMock()

        self.mock_db.get_scheduler_heartbeat.return_value = {"last_run_at": "2026-12-20T09:00:00+08:00"}
        self.mock_db.get_all_active_deposits.return_value = [{"deposit_id": "1"}, {"deposit_id": "2"}]

        context = MagicMock()
        with patch.dict(os.environ, {"CHAT_ID": "123456"}, clear=True):
            await telegram_bot.health_command(update, context)

        reply = update.message.reply_text.call_args[0][0]
        self.assertIn("ACTIVE 存单数: 2", reply)
        self.assertIn("2026-12-20T09:00:00+08:00", reply)


if __name__ == '__main__':
    unittest.main()
