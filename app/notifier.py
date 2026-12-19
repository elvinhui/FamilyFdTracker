import json
import os
import time
import urllib.request
from typing import Optional, Dict, Any


class Notifier:
    def __init__(self, timeout: int = 15, max_retries: int = 1, retry_delay: float = 2.0):
        self.bot_token = os.getenv('BOT_TOKEN')
        self.chat_id = os.getenv('CHAT_ID')
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_delay = retry_delay

    def format_reminder_message(
        self,
        deposit: Dict[str, Any],
        days_left: int,
        stage: str,
    ) -> str:
        """
        Format plain-text reminder message (immune to Markdown special characters)
        including owner, bank, account tail, principal (RM), rate, maturity date, days left.
        """
        owner = deposit.get('owner') or '未指定'
        bank_code = deposit.get('bank_code', 'Unknown')
        account_tail = deposit.get('account_tail', '****')
        interest_rate = deposit.get('interest_rate', '0.00')
        maturity_date = deposit.get('maturity_date', 'N/A')
        instruction = deposit.get('maturity_instruction') or '未定'

        try:
            principal_str = f"RM {float(deposit.get('principal_amount', 0)):,.2f}"
        except (ValueError, TypeError):
            principal_str = f"RM {deposit.get('principal_amount', '0.00')}"

        if stage == "overdue" or days_left < 0:
            header = "🚨 定期存款已过期提醒 (Overdue FD)"
            days_desc = f"已过期 {abs(days_left)} 天"
        elif days_left == 0:
            header = "🔔 定期存款今日到期提醒 (Matures Today)"
            days_desc = "今天到期 (0 天)"
        else:
            header = f"🔔 定期存款到期提醒 ({stage}天档)"
            days_desc = f"剩余 {days_left} 天"

        lines = [
            header,
            "",
            f"👤 持有人: {owner}",
            f"🏦 银行: {bank_code}",
            f"🔢 账号尾号: {account_tail}",
            f"💰 本金: {principal_str}",
            f"📈 利率: {interest_rate}%",
            f"📅 到期日: {maturity_date}",
            f"⏳ 剩余天数: {days_desc}",
            f"📌 到期指示: {instruction}",
            "",
            "请选择后续操作：",
        ]
        return "\n".join(lines)

    def build_reminder_keyboard(self, deposit_id: str) -> Dict[str, Any]:
        """Build Telegram inline_keyboard payload for reminder action buttons."""
        return {
            "inline_keyboard": [
                [
                    {"text": "🔄 已续存", "callback_data": f"renew:{deposit_id}"},
                    {"text": "✅ 已取出/归档", "callback_data": f"arch:{deposit_id}"},
                ],
                [
                    {"text": "⏰ 3天后再提醒", "callback_data": f"snooze:{deposit_id}:3"},
                ],
            ]
        }

    def format_message(self, bank_code, account_tail, interest_rate, days_left):
        """Legacy helper preserved for compatibility (plain text)."""
        if days_left < 0:
            time_str = f"OVERDUE by {abs(days_left)} days"
        elif days_left == 0:
            time_str = "TODAY"
        else:
            time_str = f"in {days_left} days"

        return (
            f"🔔 Fixed Deposit Reminder\n\n"
            f"Your {bank_code} FD (account {account_tail}) matures {time_str}!\n\n"
            f"Current Rate: {interest_rate}%\n"
            f"Please review for renewal or withdrawal."
        )

    def send_telegram_alert(
        self,
        message: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        target_chat_id = chat_id or self.chat_id
        if not self.bot_token or not target_chat_id:
            print("Telegram credentials not configured. Skipping notification.")
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload: Dict[str, Any] = {
            "chat_id": target_chat_id,
            "text": message,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup

        jsondata = json.dumps(payload).encode('utf-8')
        attempts = 1 + max(0, self.max_retries)

        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(url)
            req.add_header('Content-Type', 'application/json; charset=utf-8')
            try:
                with urllib.request.urlopen(req, jsondata, timeout=self.timeout) as response:
                    status = getattr(response, 'status', 200)
                    if status == 200:
                        print("Successfully sent Telegram alert.")
                        return True
                    print(f"Attempt {attempt}/{attempts}: Failed to send alert. Status code: {status}")
            except Exception as e:
                print(f"Attempt {attempt}/{attempts}: Error sending Telegram alert: {e}")

            if attempt < attempts and self.retry_delay > 0:
                time.sleep(self.retry_delay)

        return False
