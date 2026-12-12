import os
import html
import json
import urllib.request
from datetime import date, datetime

TELEGRAM_TIMEOUT_SECONDS = 15


def _days_until(maturity_date: str, today: date):
    """Return days from today to maturity, or None if the date can't be parsed."""
    try:
        return (datetime.strptime(maturity_date, "%Y-%m-%d").date() - today).days
    except (TypeError, ValueError):
        return None


def _format_line(deposit: dict, days_left) -> str:
    bank = html.escape(str(deposit.get('bank_code', 'UNK')))
    tail = html.escape(str(deposit.get('account_tail', '****')))
    rate = html.escape(str(deposit.get('interest_rate', '0.0')))
    maturity = html.escape(str(deposit.get('maturity_date', 'N/A')))
    if days_left is None:
        when = "日期无法识别"
    elif days_left < 0:
        when = f"{-days_left} 天前"
    elif days_left == 0:
        when = "今天"
    else:
        when = f"{days_left} 天后"
    return f"• <b>{bank}</b> {tail} · {rate}% · {maturity}（{when}）"


def build_digest(deposits: list, today: date):
    """
    Build one daily digest (HTML) of deposits that are overdue, due today or due soon.
    Principal amounts are deliberately left out. Returns None when nothing is due.
    """
    if not deposits:
        return None

    with_days = sorted(
        ((d, _days_until(d.get('maturity_date'), today)) for d in deposits),
        key=lambda pair: (pair[1] is None, pair[1] if pair[1] is not None else 0),
    )
    sections = (
        ("⚠️ <b>已过期未处理</b>", lambda n: n is not None and n < 0),
        ("📅 <b>今天到期</b>", lambda n: n == 0),
        ("⏳ <b>即将到期</b>", lambda n: n is not None and n > 0),
        ("❓ <b>日期异常</b>", lambda n: n is None),
    )

    parts = [f"🔔 <b>定期存款到期提醒</b>（{today.isoformat()}）"]
    for title, belongs in sections:
        lines = [_format_line(d, n) for d, n in with_days if belongs(n)]
        if lines:
            parts.append(title + "\n" + "\n".join(lines))
    parts.append("请及时续存或取出，处理后在 /list 中修改或归档。")
    return "\n\n".join(parts)


class Notifier:
    def __init__(self):
        self.bot_token = os.getenv('BOT_TOKEN')
        self.chat_id = os.getenv('CHAT_ID')

    def send_telegram_alert(self, message: str) -> bool:
        if not self.bot_token or not self.chat_id:
            print("⚠️ Telegram credentials not configured. Skipping notification.")
            print(f"Message would have been: \n{message}")
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        data = {
            "chat_id": self.chat_id,
            "text": message,
            "parse_mode": "HTML"
        }

        req = urllib.request.Request(url)
        req.add_header('Content-Type', 'application/json; charset=utf-8')
        jsondata = json.dumps(data).encode('utf-8')

        try:
            with urllib.request.urlopen(req, jsondata, timeout=TELEGRAM_TIMEOUT_SECONDS) as response:
                body = json.loads(response.read().decode('utf-8'))
            if response.status == 200 and body.get("ok") is True:
                print("✅ Successfully sent Telegram alert.")
                return True
            print(f"❌ Telegram rejected alert. Status {response.status}: {body.get('description')}")
            return False
        except Exception as e:
            print(f"❌ Error sending Telegram alert: {e}")
            return False
