import os
import sys
import time
import asyncio
import inspect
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
        telegram_bot.db = self.mock_db

    async def test_check_auth_authorized(self):
        update = MagicMock()
        update.effective_chat.id = 123456
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            authorized = await telegram_bot.check_auth(update)
            self.assertTrue(authorized)

    async def test_check_auth_unauthorized(self):
        update = MagicMock()
        update.effective_chat.id = 999999
        update.effective_message.reply_text = AsyncMock()
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            authorized = await telegram_bot.check_auth(update)
            self.assertFalse(authorized)
            update.effective_message.reply_text.assert_called_once()
            self.assertIn("权限", update.effective_message.reply_text.call_args[0][0])

    async def test_handle_text_message_pending_edit_success(self):
        update = MagicMock()
        update.effective_chat.id = 123456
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

        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.handle_text_message(update, context)

        self.mock_db.update_deposit.assert_called_once_with('dep-1', {'principal_amount': '65000.0'})
        self.assertNotIn('pending_edit', context.user_data)
        update.message.reply_text.assert_called_once()
        self.assertIn("修改成功", update.message.reply_text.call_args[0][0])

    async def test_handle_text_message_pending_edit_invalid_input(self):
        update = MagicMock()
        update.effective_chat.id = 123456
        update.message.text = "-500"
        update.message.reply_text = AsyncMock()

        context = MagicMock()
        context.user_data = {
            'pending_edit': {
                'deposit_id': 'dep-1',
                'field': 'principal_amount'
            }
        }

        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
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
        query.data = "confirm_arch:dep-1"

        self.mock_db.archive_deposit.return_value = True

        context = MagicMock()
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.handle_callback_query(update, context)

        query.answer.assert_called_once()
        self.mock_db.archive_deposit.assert_called_once_with('dep-1')
        query.edit_message_text.assert_called_once()
        self.assertIn("归档", query.edit_message_text.call_args[0][0])

ACTIVE_DEPOSITS = [
    {
        'deposit_id': 'dep-1',
        'bank_code': 'MBB',
        'account_tail': '****1234',
        'principal_amount': '50000.0',
        'interest_rate': '3.85',
        'maturity_date': '2026-12-31'
    }
]


def make_text_update(text):
    update = MagicMock()
    update.effective_chat.id = 123456
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def make_callback_update(data):
    update = MagicMock()
    query = MagicMock()
    update.callback_query = query
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.message.chat_id = 123456
    query.data = data
    return update, query


def mock_model_returning(text):
    model = MagicMock()
    model.generate_content.return_value.text = text
    return model


class TestNaturalLanguageSafety(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mock_db = MagicMock()
        self.mock_db.get_all_active_deposits.return_value = ACTIVE_DEPOSITS
        telegram_bot.db = self.mock_db

    async def _send(self, text, model_reply):
        update = make_text_update(text)
        context = MagicMock()
        context.user_data = {}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}), \
                patch.object(telegram_bot, "model", mock_model_returning(model_reply)):
            await telegram_bot.handle_text_message(update, context)
        return update

    async def test_update_with_unknown_deposit_id_is_rejected(self):
        reply = '{"intent": "update", "deposit_id": "hallucinated-id", "updates": {"interest_rate": "4.1"}, "message": "ok"}'
        update = await self._send("改利率", reply)
        self.mock_db.update_deposit.assert_not_called()
        last_reply = update.message.reply_text.call_args[0][0]
        self.assertIn("未找到", last_reply)

    async def test_update_failure_is_reported(self):
        self.mock_db.update_deposit.return_value = False
        reply = '{"intent": "update", "deposit_id": "dep-1", "updates": {"interest_rate": "4.1"}, "message": "已修改"}'
        update = await self._send("MBB 利率改成 4.1", reply)
        self.mock_db.update_deposit.assert_called_once_with('dep-1', {'interest_rate': '4.1'})
        last_reply = update.message.reply_text.call_args[0][0]
        self.assertIn("失败", last_reply)
        self.assertNotIn("✅", last_reply)

    async def test_archive_requires_confirmation(self):
        reply = '{"intent": "archive", "deposit_id": "dep-1", "message": "归档"}'
        update = await self._send("MBB 结清了", reply)
        self.mock_db.archive_deposit.assert_not_called()
        last_call = update.message.reply_text.call_args
        self.assertIn("确认", last_call[0][0])
        self.assertIn("reply_markup", last_call[1])
        telegram_bot.InlineKeyboardButton.assert_any_call(
            "✅ 确认归档/结清", callback_data="confirm_arch:dep-1"
        )

    async def test_archive_with_unknown_deposit_id_is_rejected(self):
        reply = '{"intent": "archive", "deposit_id": "ghost", "message": "归档"}'
        update = await self._send("归档", reply)
        self.mock_db.archive_deposit.assert_not_called()
        self.assertIn("未找到", update.message.reply_text.call_args[0][0])


class TestDocumentImportPreview(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mock_db = MagicMock()
        self.mock_db.mask_account.side_effect = lambda a: "****" + a[-4:]
        telegram_bot.db = self.mock_db

    async def test_extraction_shows_preview_without_saving(self):
        extracted = (
            '[{"bank_code": "MBB", "account_full": "1234567890", "principal": 50000, '
            '"interest_rate": 3.85, "maturity_date": "2026-12-31"},'
            ' {"bank_code": "PBB", "principal": 1000}]'
        )
        update = make_text_update("")
        context = MagicMock()
        context.user_data = {}
        file_obj = MagicMock()
        file_obj.download_as_bytearray = AsyncMock(return_value=bytearray(b"img"))

        with patch.dict(os.environ, {"CHAT_ID": "123456"}), \
                patch.object(telegram_bot, "model", mock_model_returning(extracted)):
            await telegram_bot.process_document_or_photo(update, context, file_obj, "x", ".jpg")

        self.mock_db.add_deposit.assert_not_called()
        pending = context.user_data['pending_import']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['bank_code'], 'MBB')
        last_call = update.message.reply_text.call_args
        self.assertIn("reply_markup", last_call[1])
        # 预览里不能出现完整账号
        self.assertNotIn("1234567890", last_call[0][0])
        # 无效记录要告诉用户被跳过
        self.assertIn("跳过", last_call[0][0])

    async def test_extraction_with_no_valid_records_saves_nothing(self):
        update = make_text_update("")
        context = MagicMock()
        context.user_data = {}
        file_obj = MagicMock()
        file_obj.download_as_bytearray = AsyncMock(return_value=bytearray(b"img"))

        with patch.dict(os.environ, {"CHAT_ID": "123456"}), \
                patch.object(telegram_bot, "model", mock_model_returning('[{"bank_code": "MBB"}]')):
            await telegram_bot.process_document_or_photo(update, context, file_obj, "x", ".jpg")

        self.mock_db.add_deposit.assert_not_called()
        self.assertNotIn('pending_import', context.user_data)

    async def test_confirm_import_saves_pending_records(self):
        update, query = make_callback_update("confirm_import")
        context = MagicMock()
        record = {
            "bank_code": "MBB", "account_full": "1234567890", "principal": 50000.0,
            "interest_rate": 3.85, "maturity_date": "2026-12-31",
        }
        context.user_data = {'pending_import': [record, dict(record, bank_code="PBB")]}
        self.mock_db.add_deposit.side_effect = ["id-1", Exception("boom")]

        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.handle_callback_query(update, context)

        self.assertEqual(self.mock_db.add_deposit.call_count, 2)
        self.mock_db.add_deposit.assert_any_call(**record)
        self.assertNotIn('pending_import', context.user_data)
        text = query.edit_message_text.call_args[0][0]
        self.assertIn("1", text)
        self.assertIn("失败", text)

    async def test_confirm_import_without_pending_does_nothing(self):
        update, query = make_callback_update("confirm_import")
        context = MagicMock()
        context.user_data = {}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.handle_callback_query(update, context)
        self.mock_db.add_deposit.assert_not_called()
        self.assertIn("过期", query.edit_message_text.call_args[0][0])

    async def test_cancel_clears_pending_import(self):
        update, query = make_callback_update("cancel_action")
        context = MagicMock()
        context.user_data = {'pending_import': [{}]}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.handle_callback_query(update, context)
        self.assertNotIn('pending_import', context.user_data)


BLOCKING_SECONDS = 0.3
TICK_SECONDS = 0.02


async def count_ticks_while(coro):
    """Run coro while a ticker counts how often the event loop stays responsive."""
    ticks = 0
    done = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not done.is_set():
            await asyncio.sleep(TICK_SECONDS)
            ticks += 1

    task = asyncio.create_task(ticker())
    try:
        await coro
    finally:
        done.set()
        await task
    return ticks


class TestEventLoopNotBlocked(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mock_db = MagicMock()
        telegram_bot.db = self.mock_db

    async def test_gemini_call_does_not_block_event_loop(self):
        self.mock_db.get_all_active_deposits.return_value = ACTIVE_DEPOSITS
        model = MagicMock()

        def slow_generate(prompt):
            time.sleep(BLOCKING_SECONDS)
            result = MagicMock()
            result.text = '{"intent": "unknown", "message": "?"}'
            return result

        model.generate_content.side_effect = slow_generate
        update = make_text_update("随便问问")
        context = MagicMock()
        context.user_data = {}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}), patch.object(telegram_bot, "model", model):
            ticks = await count_ticks_while(telegram_bot.handle_text_message(update, context))
        # 阻塞调用会让 ticker 几乎不跑；放进线程后 ticker 应该持续运行
        self.assertGreaterEqual(ticks, 5)

    async def test_db_call_does_not_block_event_loop(self):
        def slow_list():
            time.sleep(BLOCKING_SECONDS)
            return []

        self.mock_db.get_all_active_deposits.side_effect = slow_list
        update = make_text_update("/list")
        context = MagicMock()
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            ticks = await count_ticks_while(telegram_bot.list_deposits(update, context))
        self.assertGreaterEqual(ticks, 5)


class TestHtmlParseMode(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mock_db = MagicMock()
        telegram_bot.db = self.mock_db

    def test_no_markdown_parse_mode_left(self):
        # Markdown 会被 ****1234 / 下划线等字符打断，统一用 HTML + 转义
        self.assertNotIn('"Markdown"', inspect.getsource(telegram_bot))

    async def test_list_uses_html(self):
        self.mock_db.get_all_active_deposits.return_value = ACTIVE_DEPOSITS
        update = make_text_update("/list")
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.list_deposits(update, MagicMock())
        self.assertEqual(update.message.reply_text.call_args[1]["parse_mode"], "HTML")

    async def test_start_uses_html(self):
        update = make_text_update("/start")
        with patch.dict(os.environ, {"CHAT_ID": "123456"}):
            await telegram_bot.start(update, MagicMock())
        self.assertEqual(update.message.reply_text.call_args[1]["parse_mode"], "HTML")
        self.assertIn("<b>", update.message.reply_text.call_args[0][0])

    async def test_error_reply_does_not_leak_exception_details(self):
        self.mock_db.get_all_active_deposits.return_value = ACTIVE_DEPOSITS
        model = MagicMock()
        model.generate_content.side_effect = Exception("SECRET internal stack detail")
        update = make_text_update("改一下")
        context = MagicMock()
        context.user_data = {}
        with patch.dict(os.environ, {"CHAT_ID": "123456"}), patch.object(telegram_bot, "model", model):
            await telegram_bot.handle_text_message(update, context)
        self.assertNotIn("SECRET", update.message.reply_text.call_args[0][0])

    def test_deposit_list_keyboard_has_row_per_deposit_plus_refresh(self):
        keyboard = telegram_bot.build_deposit_list_keyboard(ACTIVE_DEPOSITS * 3)
        self.assertEqual(len(keyboard), 4)


if __name__ == '__main__':
    unittest.main()
