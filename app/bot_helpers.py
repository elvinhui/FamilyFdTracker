import calendar
import math
import re
import json
from datetime import date, datetime
from typing import Optional, Tuple, Dict, Any, List, Set
from zoneinfo import ZoneInfo


KL_TZ = ZoneInfo("Asia/Kuala_Lumpur")

INVALID_BANK_CODES = {"UNK", "UNKNOWN", "NA", "N/A", "NONE", "NULL", "TBD"}

OWNER_OPTIONS = ["自己", "爸爸", "妈妈", "其他"]
MATURITY_INSTRUCTION_OPTIONS = ["未定", "本息续存", "本金续存", "转入户口"]

REMINDER_STAGES = (0, 1, 7, 14, 30)
OVERDUE_REPEAT_DAYS = 7
HEARTBEAT_WARN_HOURS = 25.0

FIELD_LABELS = {
    "principal_amount": "本金金额 (RM)",
    "interest_rate": "年利率 (%)",
    "maturity_date": "到期日",
    "bank_code": "银行代码",
    "account_tail": "账号尾号",
    "owner": "持有人",
    "placement_date": "存入日期",
    "tenure_months": "期限 (月)",
    "maturity_instruction": "到期指示",
    "notes": "备注",
}


def kl_now() -> datetime:
    """Return current timezone-aware datetime in Asia/Kuala_Lumpur."""
    return datetime.now(KL_TZ)


def kl_today() -> date:
    """Return current date in Asia/Kuala_Lumpur."""
    return kl_now().date()


def parse_allowed_user_ids(raw: Optional[Any]) -> Set[str]:
    """Parse comma-separated Telegram user IDs into a set of stripped strings."""
    if raw is None:
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {str(x).strip() for x in raw if str(x).strip()}
    return {part.strip() for part in str(raw).split(",") if part.strip()}


def is_auth_configured(
    allowed_chat_id: Optional[Any] = None,
    allowed_user_ids: Optional[Any] = None,
) -> bool:
    """Return True if at least one authorization config (ALLOWED_USER_IDS or CHAT_ID) is set."""
    if parse_allowed_user_ids(allowed_user_ids):
        return True
    if allowed_chat_id is not None and str(allowed_chat_id).strip():
        return True
    return False


def is_authorized(
    chat_id: Any,
    allowed_chat_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    allowed_user_ids: Optional[Any] = None,
) -> bool:
    """
    Fail-closed authorization check.
    - If ALLOWED_USER_IDS is configured, validate effective_user.id against it.
    - Otherwise, fall back to legacy CHAT_ID (matches chat_id or user_id).
    - If neither is configured, deny all requests.
    """
    allowed_users = parse_allowed_user_ids(allowed_user_ids)
    if allowed_users:
        if user_id is None:
            return False
        return str(user_id).strip() in allowed_users

    if allowed_chat_id is not None:
        allowed_chat_str = str(allowed_chat_id).strip()
        if allowed_chat_str:
            if chat_id is not None and str(chat_id).strip() == allowed_chat_str:
                return True
            if user_id is not None and str(user_id).strip() == allowed_chat_str:
                return True
            return False

    return False


def extract_account_tail_digits(value: Any) -> str:
    """Extract the last 4 digits of an account number or tail string."""
    if value is None:
        return ""
    digits = re.sub(r"\D", "", str(value))
    if len(digits) >= 4:
        return digits[-4:]
    return ""


def normalize_account_tail(value: Any) -> str:
    """Normalize account number/tail to ****XXXX format (last 4 digits only)."""
    tail_digits = extract_account_tail_digits(value)
    if not tail_digits:
        return ""
    return f"****{tail_digits}"


def parse_iso_date(date_str: Optional[Any]) -> Optional[date]:
    """Parse YYYY-MM-DD (or YYYY/MM/DD, YYYY.MM.DD) into date, returning None if invalid."""
    if not date_str:
        return None
    cleaned = str(date_str).strip().replace("/", "-").replace(".", "-")
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError:
        return None


def compute_days_left(maturity_date_str: Optional[str], today: Optional[date] = None) -> Optional[int]:
    """Return days remaining until maturity_date (negative if overdue), or None if unparseable."""
    parsed = parse_iso_date(maturity_date_str)
    if parsed is None:
        return None
    ref_today = today or kl_today()
    return (parsed - ref_today).days


def format_days_left_label(days_left: Optional[int]) -> str:
    if days_left is None:
        return "未知"
    if days_left < 0:
        return f"已过期 {abs(days_left)} 天"
    if days_left == 0:
        return "今天到期 (0 天)"
    return f"剩余 {days_left} 天"


def format_rm(value: Any) -> str:
    """Format monetary amount in MYR (RM)."""
    try:
        num = float(str(value).replace(",", "").strip())
        return f"RM {num:,.2f}"
    except (ValueError, TypeError):
        return f"RM {value if value is not None else '0.00'}"


def sort_deposits_by_maturity(deposits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort deposits ascending by maturity_date (invalid/missing dates last)."""
    def _sort_key(dep: Dict[str, Any]):
        parsed = parse_iso_date(dep.get("maturity_date"))
        return (parsed is None, parsed or date.max, str(dep.get("bank_code", "")))
    return sorted(deposits, key=_sort_key)


def paginate_deposits(
    deposits: List[Dict[str, Any]],
    page: int = 1,
    page_size: int = 5,
) -> Tuple[List[Dict[str, Any]], int, int, int]:
    """
    Paginate sorted deposits.
    Returns (page_items, current_page, total_pages, start_index_1based).
    """
    safe_size = max(1, page_size)
    total = len(deposits)
    total_pages = max(1, math.ceil(total / safe_size))
    current_page = min(max(1, page), total_pages)
    start_idx = (current_page - 1) * safe_size
    return deposits[start_idx:start_idx + safe_size], current_page, total_pages, start_idx + 1


def format_deposit_card(
    deposit: Dict[str, Any],
    index: Optional[int] = None,
    today: Optional[date] = None,
) -> str:
    """Format a single Fixed Deposit record as a readable plain-text card in RM."""
    prefix = f"{index}. " if index is not None else ""
    bank_code = deposit.get('bank_code', 'UNK')
    account_tail = deposit.get('account_tail', '****')
    owner = deposit.get('owner') or '未指定'
    principal_str = format_rm(deposit.get('principal_amount', 0.0))
    rate = deposit.get('interest_rate', '0.00')
    maturity_date = deposit.get('maturity_date', 'N/A')
    days_left = compute_days_left(maturity_date, today=today)
    days_str = format_days_left_label(days_left)
    instruction = deposit.get('maturity_instruction') or '未定'
    notes = (deposit.get('notes') or '').strip()

    lines = [
        f"{prefix}🏦 {bank_code} | 👤 {owner}",
        f"   🔢 账号: {account_tail}",
        f"   💰 本金: {principal_str}",
        f"   📈 利率: {rate}%",
        f"   📅 到期日: {maturity_date} ({days_str})",
    ]
    if instruction and instruction != "未定":
        lines.append(f"   📌 到期指示: {instruction}")
    if notes:
        lines.append(f"   📝 备注: {notes}")
    return "\n".join(lines)


def format_deposit_list(
    deposits: List[Dict[str, Any]],
    page: int = 1,
    page_size: int = 5,
    today: Optional[date] = None,
) -> str:
    """Format a sorted, paginated list of deposits (kept safely under Telegram message limits)."""
    if not deposits:
        return "ℹ️ 当前没有正在生效的存单记录 (No active deposits)。"

    sorted_deps = sort_deposits_by_maturity(deposits)
    page_items, cur_page, total_pages, start_num = paginate_deposits(sorted_deps, page=page, page_size=page_size)
    cards = [format_deposit_card(dep, index=start_num + i, today=today) for i, dep in enumerate(page_items)]
    header = f"📋 当前有效定期存款列表 (共 {len(sorted_deps)} 笔 | 第 {cur_page}/{total_pages} 页):"
    return header + "\n\n" + "\n\n".join(cards)


def validate_field_update(field: str, value_str: str) -> Tuple[bool, Any, str]:
    """
    Validate and format user input for a specific field.
    Returns (is_valid, formatted_value, error_message).
    """
    cleaned = value_str.strip()
    if not cleaned:
        return False, None, "输入不能为空 (Input cannot be empty)。"

    if field in ("principal_amount", "principal"):
        cleaned_num = re.sub(r"^(RM|MYR|\$)\s*", "", cleaned, flags=re.IGNORECASE).replace(",", "").strip()
        try:
            val = float(cleaned_num)
            if not math.isfinite(val) or val <= 0:
                return False, None, "❌ 本金金额必须大于 0。"
            return True, str(round(val, 2)), ""
        except ValueError:
            return False, None, "❌ 请输入有效的数字金额 (例如: 50000 或 50000.50)。"

    elif field in ("interest_rate", "rate"):
        cleaned_rate = cleaned.replace("%", "").strip()
        try:
            val = float(cleaned_rate)
            if not math.isfinite(val) or val <= 0 or val > 25:
                return False, None, "❌ 年利率必须在 0% 到 25% 之间 (且大于 0)。"
            return True, str(round(val, 2)), ""
        except ValueError:
            return False, None, "❌ 请输入有效的利率数值 (例如: 3.85)。"

    elif field in ("maturity_date", "date", "placement_date"):
        parsed = parse_iso_date(cleaned)
        if parsed is None:
            return False, None, "❌ 日期格式无效，请按照 YYYY-MM-DD 格式输入 (例如: 2026-12-31)。"
        return True, parsed.strftime("%Y-%m-%d"), ""

    elif field in ("bank_code", "bank"):
        code = cleaned.upper()
        if code in INVALID_BANK_CODES or not code.isalpha() or len(code) < 2 or len(code) > 10:
            return False, None, "❌ 银行代码需为 2-10 位纯字母 (例如: MBB, PBB, CIMB, HLB)。"
        return True, code, ""

    elif field in ("account_tail", "account"):
        digits = re.sub(r'\D', '', cleaned)
        if len(digits) >= 4:
            return True, f"****{digits[-4:]}", ""
        return False, None, "❌ 账号尾号需包含至少 4 位数字 (例如: 1234)。"

    elif field == "owner":
        if len(cleaned) > 20:
            return False, None, "❌ 持有人名称不能超过 20 个字符。"
        return True, cleaned, ""

    elif field == "tenure_months":
        try:
            months = int(cleaned)
            if months <= 0 or months > 120:
                return False, None, "❌ 期限月数需在 1 到 120 之间。"
            return True, months, ""
        except ValueError:
            return False, None, "❌ 请输入有效的整数月数 (例如: 6 或 12)。"

    elif field == "maturity_instruction":
        if cleaned not in MATURITY_INSTRUCTION_OPTIONS:
            return False, None, f"❌ 到期指示需为以下之一: {', '.join(MATURITY_INSTRUCTION_OPTIONS)}。"
        return True, cleaned, ""

    elif field == "notes":
        if len(cleaned) > 200:
            return False, None, "❌ 备注长度不能超过 200 字。"
        return True, cleaned, ""

    return False, None, f"未知字段: {field}"


def build_ocr_prompt() -> str:
    """Build OCR extraction prompt that extracts only last 4 account digits and avoids fake defaults."""
    return """
Extract ALL fixed deposit records from this document. The document might be a table, a formal letter, a receipt, or a screenshot. Dynamically identify and extract all distinct fixed deposit placements you can find.

IMPORTANT PRIVACY & ACCURACY RULES:
- For account numbers, extract ONLY the last 4 digits in "account_tail" (e.g. "1234"). NEVER output the full account number.
- If a field is missing or unreadable, set its value to null. Do NOT invent placeholder values like "UNK", "0000", 0, or "1970-01-01".
- "bank_code" should be a short uppercase bank code (e.g., "MBB", "PBB", "CIMB", "HLB", "RHB", "UOB", "OCBC", "HSBC", "AFFIN", "AMBANK").
- "principal" and "interest_rate" must be numeric values (not strings).
- "maturity_date" and optional "placement_date" must be in "YYYY-MM-DD" format.
- Optional "tenure_months" should be an integer if clearly shown (e.g. 6, 12), otherwise null.

Return ONLY a valid JSON ARRAY of objects matching the schema below. Do NOT include comments or markdown formatting:
[
  {
    "bank_code": "MBB",
    "account_tail": "1234",
    "principal": 50000.00,
    "interest_rate": 3.85,
    "placement_date": "2026-06-30",
    "maturity_date": "2026-12-31",
    "tenure_months": 6
  }
]
"""


def parse_gemini_ocr_response(raw_text: str) -> List[Dict[str, Any]]:
    """Parse JSON array (or single JSON object) returned by Gemini OCR."""
    text = (raw_text or "").strip()
    if not text:
        return []

    if "```json" in text:
        text = text.split("```json")[1].split("```")[0].strip()
    elif "```" in text:
        text = text.split("```")[1].strip()

    text = re.sub(r',\s*\}', '}', text)
    text = re.sub(r',\s*\]', ']', text)

    start_idx = -1
    for i, c in enumerate(text):
        if c in '{[':
            start_idx = i
            break

    if start_idx == -1:
        return []

    decoder = json.JSONDecoder(strict=False)
    try:
        result, _ = decoder.raw_decode(text[start_idx:])
    except json.JSONDecodeError:
        result = json.loads(text[start_idx:], strict=False)

    if isinstance(result, dict):
        return [result]
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    return []


def validate_ocr_record(
    item: Dict[str, Any],
    today: Optional[date] = None,
) -> Tuple[bool, Dict[str, Any], List[str]]:
    """
    Strictly validate a single OCR-extracted fixed deposit record.
    Returns (is_valid, normalized_record, error_messages).
    """
    ref_today = today or kl_today()
    errors: List[str] = []

    # 1. Bank code
    raw_bank = item.get("bank_code")
    bank_code = str(raw_bank).strip().upper() if raw_bank is not None else ""
    if not bank_code or bank_code in INVALID_BANK_CODES or not bank_code.isalpha() or not (2 <= len(bank_code) <= 10):
        errors.append(f"银行代码无效或缺失 ({raw_bank!r})")

    # 2. Account tail (only last 4 digits; fallback to account_full if returned)
    raw_account = item.get("account_tail")
    if raw_account is None or str(raw_account).strip() == "":
        raw_account = item.get("account_full")
    account_tail = normalize_account_tail(raw_account)
    if not account_tail:
        errors.append("缺少有效的 4 位账号尾号")

    # 3. Principal amount > 0
    raw_principal = item.get("principal")
    if raw_principal is None:
        raw_principal = item.get("principal_amount")
    principal_val: Optional[float] = None
    if raw_principal is None or str(raw_principal).strip() == "":
        errors.append("本金金额缺失")
    else:
        cleaned_p = re.sub(r"^(RM|MYR|\$)\s*", "", str(raw_principal).strip(), flags=re.IGNORECASE).replace(",", "")
        try:
            parsed_p = float(cleaned_p)
            if not math.isfinite(parsed_p) or parsed_p <= 0:
                errors.append(f"本金金额必须大于 0 ({raw_principal!r})")
            else:
                principal_val = round(parsed_p, 2)
        except ValueError:
            errors.append(f"本金金额格式无效 ({raw_principal!r})")

    # 4. Interest rate in reasonable FD range (0 < rate <= 25)
    raw_rate = item.get("interest_rate")
    rate_val: Optional[float] = None
    if raw_rate is None or str(raw_rate).strip() == "":
        errors.append("年利率缺失")
    else:
        cleaned_r = str(raw_rate).replace("%", "").strip()
        try:
            parsed_r = float(cleaned_r)
            if not math.isfinite(parsed_r) or parsed_r <= 0 or parsed_r > 25:
                errors.append(f"年利率不在合理范围 (0% ~ 25%): {raw_rate!r}")
            else:
                rate_val = round(parsed_r, 2)
        except ValueError:
            errors.append(f"年利率格式无效 ({raw_rate!r})")

    # 5. Maturity date: valid YYYY-MM-DD and not in the past
    raw_date = item.get("maturity_date")
    maturity_str = ""
    if raw_date is None or str(raw_date).strip() == "":
        errors.append("到期日缺失")
    else:
        parsed_d = parse_iso_date(raw_date)
        if parsed_d is None:
            errors.append(f"到期日格式无效 ({raw_date!r}，应为 YYYY-MM-DD)")
        else:
            maturity_str = parsed_d.strftime("%Y-%m-%d")
            if parsed_d < ref_today:
                errors.append(f"到期日 {maturity_str} 早于今天 ({ref_today.strftime('%Y-%m-%d')})")

    # Optional fields: placement_date, tenure_months, owner
    placement_date = None
    if item.get("placement_date"):
        parsed_pd = parse_iso_date(item.get("placement_date"))
        if parsed_pd:
            placement_date = parsed_pd.strftime("%Y-%m-%d")

    tenure_months = None
    if item.get("tenure_months") is not None and str(item.get("tenure_months")).strip() != "":
        try:
            tm = int(item.get("tenure_months"))
            if 1 <= tm <= 120:
                tenure_months = tm
        except (ValueError, TypeError):
            pass

    owner = str(item.get("owner")).strip() if item.get("owner") else "未指定"

    normalized = {
        "bank_code": bank_code or str(raw_bank or "缺失"),
        "account_tail": account_tail or str(raw_account or "缺失"),
        "principal_amount": principal_val if principal_val is not None else raw_principal,
        "interest_rate": rate_val if rate_val is not None else raw_rate,
        "maturity_date": maturity_str or str(raw_date or "缺失"),
        "placement_date": placement_date,
        "tenure_months": tenure_months,
        "owner": owner,
        "currency": "MYR",
    }
    return len(errors) == 0, normalized, errors


def _to_rounded_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        cleaned = re.sub(r"^(RM|MYR|\$)\s*", "", str(value).strip(), flags=re.IGNORECASE).replace(",", "")
        val = float(cleaned)
        if not math.isfinite(val):
            return None
        return round(val, 2)
    except ValueError:
        return None


def is_duplicate_deposit(candidate: Dict[str, Any], active_deposits: List[Dict[str, Any]]) -> bool:
    """
    Check if a candidate deposit duplicates any existing ACTIVE deposit
    by matching (bank_code, account_tail last 4 digits, maturity_date, principal_amount).
    """
    cand_bank = str(candidate.get("bank_code", "")).strip().upper()
    cand_tail = extract_account_tail_digits(candidate.get("account_tail") or candidate.get("account_full"))
    cand_date = str(candidate.get("maturity_date", "")).strip()
    cand_principal = _to_rounded_float(
        candidate.get("principal_amount") if "principal_amount" in candidate else candidate.get("principal")
    )

    if not (cand_bank and cand_tail and cand_date and cand_principal is not None):
        return False

    for dep in active_deposits:
        dep_bank = str(dep.get("bank_code", "")).strip().upper()
        dep_tail = extract_account_tail_digits(dep.get("account_tail"))
        dep_date = str(dep.get("maturity_date", "")).strip()
        dep_principal = _to_rounded_float(dep.get("principal_amount"))

        if (
            dep_bank == cand_bank
            and dep_tail == cand_tail
            and dep_date == cand_date
            and dep_principal is not None
            and dep_principal == cand_principal
        ):
            return True

    return False


def format_ocr_preview_card(
    record: Dict[str, Any],
    index: int,
    total: int,
    errors: List[str],
    is_duplicate: bool,
) -> str:
    """Format a preview card for one OCR-extracted deposit."""
    principal_raw = record.get("principal_amount")
    principal_num = _to_rounded_float(principal_raw)
    principal_disp = f"RM {principal_num:,.2f}" if principal_num is not None else str(principal_raw)

    lines = [
        f"📄 存单识别预览 ({index}/{total})",
        f"👤 持有人: {record.get('owner') or '未指定'}",
        f"🏦 银行: {record.get('bank_code', '缺失')}",
        f"🔢 账号尾号: {record.get('account_tail', '缺失')}",
        f"💰 本金: {principal_disp}",
        f"📈 利率: {record.get('interest_rate', '缺失')}%",
        f"📅 到期日: {record.get('maturity_date', '缺失')}",
    ]
    if record.get("placement_date"):
        lines.append(f"🗓️ 存入日: {record['placement_date']}")
    if record.get("tenure_months"):
        lines.append(f"⏱️ 期限: {record['tenure_months']} 个月")

    if errors:
        lines.append("")
        lines.append("🔴 校验未通过，禁止入库：")
        for err in errors:
            lines.append(f"  • {err}")
    elif is_duplicate:
        lines.append("")
        lines.append("⚠️ 疑似重复存单：与现有 ACTIVE 存单的银行+账号尾号+到期日+金额完全一致，确认时将自动跳过。")
    else:
        lines.append("")
        lines.append("请核对以上信息，点击下方按钮确认入库或取消。")

    return "\n".join(lines)


def format_nl_preview(
    intent: str,
    deposit: Dict[str, Any],
    updates: Optional[Dict[str, Any]] = None,
) -> str:
    """Format confirmation preview message for natural language update or archive."""
    bank = deposit.get("bank_code", "UNK")
    tail = deposit.get("account_tail", "****")
    owner = deposit.get("owner") or "未指定"
    maturity = deposit.get("maturity_date", "N/A")
    dep_id = deposit.get("deposit_id", "")

    if intent == "archive":
        card = format_deposit_card(deposit)
        return (
            f"⚠️ 请确认归档操作：\n\n"
            f"{card}\n\n"
            f"变更内容：\n"
            f"  • 状态: ACTIVE → CLOSED（归档）\n\n"
            f"确认后将从有效存单中移除。"
        )

    lines = [
        f"✏️ 请确认修改操作：",
        f"目标存单: 🏦 {bank} ({tail}) | 👤 {owner} | 到期日 {maturity} | ID: {dep_id[:8]}",
        "",
        "变更明细：",
    ]
    for field, new_val in (updates or {}).items():
        label = FIELD_LABELS.get(field, field)
        old_val = deposit.get(field, "无")
        lines.append(f"  • {label}: {old_val} → {new_val}")
    lines.append("")
    lines.append("请点击下方按钮确认执行或取消。")
    return "\n".join(lines)


def add_months(base_date: date, months: int) -> date:
    """Add calendar months to a date, clamping day to end-of-month."""
    month_idx = base_date.month - 1 + months
    year = base_date.year + month_idx // 12
    month = month_idx % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(base_date.day, last_day))


def infer_tenure_months(deposit: Dict[str, Any]) -> Optional[int]:
    """Infer deposit tenure in months from tenure_months or placement_date/maturity_date."""
    raw_tenure = deposit.get("tenure_months")
    if raw_tenure is not None and str(raw_tenure).strip() != "":
        try:
            tm = int(raw_tenure)
            if tm > 0:
                return tm
        except (ValueError, TypeError):
            pass

    start = parse_iso_date(deposit.get("placement_date"))
    end = parse_iso_date(deposit.get("maturity_date"))
    if start and end and end > start:
        approx = round((end - start).days / 30.4375)
        if approx >= 1:
            return int(approx)
    return None


def suggest_renewal_maturity_date(
    deposit: Dict[str, Any],
    today: Optional[date] = None,
) -> Tuple[str, str]:
    """
    Suggest a new maturity date for renewing a deposit based on original tenure.
    Returns (suggested_date_yyyy_mm_dd, explanation_string).
    """
    ref_today = today or kl_today()
    old_maturity = parse_iso_date(deposit.get("maturity_date"))
    base_date = old_maturity if (old_maturity and old_maturity >= ref_today) else (old_maturity or ref_today)
    if base_date < ref_today:
        base_date = ref_today

    tenure = infer_tenure_months(deposit)
    if tenure:
        suggested = add_months(base_date, tenure)
        reason = f"按原期限 {tenure} 个月推算"
    else:
        suggested = add_months(base_date, 12)
        reason = "原存单未记录期限，默认按 12 个月推算"

    return suggested.strftime("%Y-%m-%d"), reason


def format_renewal_confirm_card(
    old_deposit: Dict[str, Any],
    new_rate: str,
    new_maturity_date: str,
    new_placement_date: str,
) -> str:
    """Format confirmation card before creating renewed deposit and archiving old one."""
    owner = old_deposit.get("owner") or "未指定"
    bank = old_deposit.get("bank_code", "UNK")
    tail = old_deposit.get("account_tail", "****")
    principal = format_rm(old_deposit.get("principal_amount", 0.0))
    instruction = old_deposit.get("maturity_instruction") or "未定"
    old_rate = old_deposit.get("interest_rate", "N/A")
    old_maturity = old_deposit.get("maturity_date", "N/A")

    return (
        "🔄 请确认续存操作：\n\n"
        "【新存单】\n"
        f"  👤 持有人: {owner}\n"
        f"  🏦 银行: {bank}\n"
        f"  🔢 账号尾号: {tail}\n"
        f"  💰 本金: {principal}\n"
        f"  📈 新利率: {new_rate}% (原 {old_rate}%)\n"
        f"  🗓️ 起息/存入日: {new_placement_date}\n"
        f"  📅 新到期日: {new_maturity_date} (原 {old_maturity})\n"
        f"  📌 到期指示: {instruction}\n\n"
        "【旧存单处理】\n"
        f"  • 原存单 ({bank} {tail} / {old_maturity}) 将自动归档为 CLOSED，新存单关联 renewed_from_id。\n\n"
        "请点击下方按钮确认或取消："
    )


def evaluate_deposit_reminder(
    deposit: Dict[str, Any],
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Evaluate whether an ACTIVE deposit should trigger a reminder today.

    Rules:
    - Stages: 30, 14, 7, 1, 0 days remaining.
    - Pick the current applicable stage (smallest stage s in [0,1,7,14,30] with days_left <= s).
    - Each stage is sent at most once (recorded in notified_stages).
    - If downtime caused missed stages, only the current stage is sent once (no burst of old stages).
    - If overdue (days_left < 0) and still ACTIVE: send once immediately, then repeat every 7 days.
    - If snoozed_until is set and today < snoozed_until: suppress reminders.
    """
    ref_today = today or kl_today()
    maturity = parse_iso_date(deposit.get("maturity_date"))
    if maturity is None:
        return {
            "should_send": False,
            "stage": None,
            "days_left": None,
            "reason": "invalid_date",
            "updates": {},
        }

    days_left = (maturity - ref_today).days

    snoozed_until = parse_iso_date(deposit.get("snoozed_until"))
    if snoozed_until is not None and ref_today < snoozed_until:
        return {
            "should_send": False,
            "stage": None,
            "days_left": days_left,
            "reason": f"snoozed_until_{snoozed_until.strftime('%Y-%m-%d')}",
            "updates": {},
        }

    notified = [str(x) for x in (deposit.get("notified_stages") or [])]

    if days_left >= 0:
        current_stage: Optional[str] = None
        for stage_days in REMINDER_STAGES:
            if days_left <= stage_days:
                current_stage = str(stage_days)
                break

        if current_stage is None:
            return {
                "should_send": False,
                "stage": None,
                "days_left": days_left,
                "reason": "not_due_yet",
                "updates": {},
            }

        if current_stage in notified:
            return {
                "should_send": False,
                "stage": current_stage,
                "days_left": days_left,
                "reason": "already_notified",
                "updates": {},
            }

        updated_stages = notified + [current_stage]
        return {
            "should_send": True,
            "stage": current_stage,
            "days_left": days_left,
            "reason": "stage_due",
            "updates": {"notified_stages": updated_stages},
        }

    # Overdue (days_left < 0)
    today_str = ref_today.strftime("%Y-%m-%d")
    last_overdue = parse_iso_date(deposit.get("last_overdue_notified_at"))
    if last_overdue is None:
        updated_stages = notified if "overdue" in notified else notified + ["overdue"]
        return {
            "should_send": True,
            "stage": "overdue",
            "days_left": days_left,
            "reason": "overdue_first",
            "updates": {
                "notified_stages": updated_stages,
                "last_overdue_notified_at": today_str,
            },
        }

    days_since_last = (ref_today - last_overdue).days
    if days_since_last >= OVERDUE_REPEAT_DAYS:
        return {
            "should_send": True,
            "stage": "overdue",
            "days_left": days_left,
            "reason": "overdue_repeat_7d",
            "updates": {
                "last_overdue_notified_at": today_str,
            },
        }

    return {
        "should_send": False,
        "stage": "overdue",
        "days_left": days_left,
        "reason": "overdue_cooldown",
        "updates": {},
    }


def format_health_report(
    heartbeat: Optional[Dict[str, Any]],
    active_count: int,
    now: Optional[datetime] = None,
) -> str:
    """Format /health status report including 25-hour stale scheduler heartbeat warning."""
    ref_now = now or kl_now()
    lines = [
        "🩺 系统健康状态 (System Health)",
        "",
        "🤖 Bot 状态: 🟢 运行正常",
        f"📋 ACTIVE 存单数: {active_count}",
    ]

    if not heartbeat or not heartbeat.get("last_run_at"):
        lines.append("⏰ Scheduler 上次运行: 无记录")
        lines.append("")
        lines.append("⚠️ 警告：未检测到 Scheduler 心跳记录（超过 25 小时未运行或尚未启动），请检查 scheduler 服务！")
        return "\n".join(lines)

    last_run_str = str(heartbeat["last_run_at"])
    try:
        last_dt = datetime.fromisoformat(last_run_str)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=KL_TZ)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=KL_TZ)
        elapsed_hours = (ref_now - last_dt).total_seconds() / 3600.0
        lines.append(f"⏰ Scheduler 上次运行: {last_run_str} (距今 {elapsed_hours:.1f} 小时)")
        if elapsed_hours > HEARTBEAT_WARN_HOURS:
            lines.append("")
            lines.append(f"⚠️ 警告：Scheduler 心跳已超过 25 小时未更新 ({elapsed_hours:.1f}h)，请立即检查 scheduler 容器！")
        else:
            lines.append("🟢 Scheduler 状态: 心跳正常")
    except ValueError:
        lines.append(f"⏰ Scheduler 上次运行: {last_run_str} (时间格式异常)")
        lines.append("")
        lines.append("⚠️ 警告：无法解析 Scheduler 心跳时间，请检查 scheduler 服务！")

    return "\n".join(lines)


def parse_gemini_nl_response(raw_text: str) -> Dict[str, Any]:
    """Parse JSON output from Gemini NL prompt."""
    text = raw_text.strip()
    if "```json" in text:
        text = text.split("```json")[1].split("```")[0].strip()
    elif "```" in text:
        text = text.split("```")[1].strip()

    text = re.sub(r',\s*\}', '}', text)
    text = re.sub(r',\s*\]', ']', text)

    start_idx = -1
    for i, c in enumerate(text):
        if c in '{[':
            start_idx = i
            break

    if start_idx != -1:
        try:
            decoder = json.JSONDecoder(strict=False)
            result, _ = decoder.raw_decode(text[start_idx:])
            if isinstance(result, dict):
                return result
        except Exception:
            pass

    try:
        data = json.loads(text, strict=False)
        if isinstance(data, dict):
            return data
    except Exception:
        pass

    return {"intent": "unknown", "message": "无法解析指令。"}


def match_deposit_heuristically(query: str, deposits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Heuristic matcher for finding deposits based on text query."""
    query_lower = query.lower()
    matches = []

    account_digits = re.findall(r'\b\d{4}\b', query)

    for dep in deposits:
        dep_tail = dep.get('account_tail', '').replace('*', '')
        bank = dep.get('bank_code', '').lower()
        owner = (dep.get('owner') or '').lower()

        tail_matched = any(d in dep_tail for d in account_digits) if account_digits else False
        bank_matched = bool(bank and (bank in query_lower))
        owner_matched = bool(owner and owner != '未指定' and (owner in query_lower))

        if tail_matched or bank_matched or owner_matched:
            matches.append(dep)

    return matches


def build_nl_prompt(user_text: str, active_deposits: List[Dict[str, Any]]) -> str:
    """Generate prompt for Gemini to understand user's editing intent."""
    deposits_summary = []
    for dep in active_deposits:
        deposits_summary.append({
            "deposit_id": dep.get("deposit_id"),
            "owner": dep.get("owner") or "未指定",
            "bank_code": dep.get("bank_code"),
            "account_tail": dep.get("account_tail"),
            "principal_amount": dep.get("principal_amount"),
            "interest_rate": dep.get("interest_rate"),
            "maturity_date": dep.get("maturity_date"),
            "maturity_instruction": dep.get("maturity_instruction") or "未定",
            "notes": dep.get("notes") or "",
        })

    return f"""
You are an intelligent assistant managing Fixed Deposit records for a family.
The user sent a message asking to update, archive, or query their deposits.

Current Active Fixed Deposits:
{json.dumps(deposits_summary, indent=2, ensure_ascii=False)}

User message:
"{user_text}"

Analyze the user's intent:
1. Identify if the intent is "update" (modifying amount, rate, date, bank, owner, maturity_instruction, notes), "archive" (closing, maturing, or deleting a deposit), "query" (asking about deposits), or "unknown".
2. Match the specific deposit from the list above based on owner, bank code, account number/tail, amount, or date mentioned in the user message.
3. If intent is "update", specify the fields to update in the "updates" object with standardized keys:
   - "principal_amount": numeric float string (e.g. "60000.0")
   - "interest_rate": numeric float string (e.g. "4.15")
   - "maturity_date": "YYYY-MM-DD"
   - "bank_code": uppercase bank code (e.g. "MBB")
   - "owner": owner label (e.g. "爸爸", "妈妈", "自己", "其他")
   - "maturity_instruction": one of "本息续存", "本金续存", "转入户口", "未定"
   - "notes": short note string
4. If multiple deposits match and it is ambiguous, set "deposit_id": null and explain the ambiguity in "message".
5. Return ONLY a valid JSON object matching this schema:
{{
  "intent": "update" | "archive" | "query" | "unknown",
  "deposit_id": "deposit-id-string" or null,
  "updates": {{
    "principal_amount": "...",
    "interest_rate": "...",
    "maturity_date": "...",
    "bank_code": "...",
    "owner": "...",
    "maturity_instruction": "...",
    "notes": "..."
  }},
  "message": "A polite, friendly explanation in Chinese of what was changed or clarifying questions if ambiguous."
}}
"""
