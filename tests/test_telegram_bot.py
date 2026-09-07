import os
import sys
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

if __name__ == '__main__':
    unittest.main()
