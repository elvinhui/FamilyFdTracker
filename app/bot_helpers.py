import math
import re
import json
from datetime import date, datetime
from typing import Optional, Tuple, Dict, Any, List, Set


INVALID_BANK_CODES = {"UNK", "UNKNOWN", "NA", "N/A", "NONE", "NULL", "TBD"}

FIELD_LABELS = {
    "principal_amount": "本金金额",
    "interest_rate": "年利率 (%)",
    "maturity_date": "到期日",
    "bank_code": "银行代码",
    "account_tail": "账号尾号",
}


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


def format_deposit_card(deposit: Dict[str, Any], index: Optional[int] = None) -> str:
    """Format a single Fixed Deposit record as a readable card."""
    prefix = f"{index}. " if index is not None else ""
    bank_code = deposit.get('bank_code', 'UNK')
    account_tail = deposit.get('account_tail', '****')

    try:
        principal = float(deposit.get('principal_amount', 0.0))
        principal_str = f"${principal:,.2f}"
    except (ValueError, TypeError):
        principal_str = f"${deposit.get('principal_amount', '0.00')}"

    rate = deposit.get('interest_rate', '0.00')
    maturity_date = deposit.get('maturity_date', 'N/A')

    return (
        f"{prefix}🏦 {bank_code}\n"
        f"   🔢 账号: {account_tail}\n"
        f"   💰 本金: {principal_str}\n"
        f"   📈 利率: {rate}%\n"
        f"   📅 到期日: {maturity_date}"
    )


def format_deposit_list(deposits: List[Dict[str, Any]]) -> str:
    """Format a list of deposits."""
    if not deposits:
        return "ℹ️ 当前没有正在生效的存单记录 (No active deposits)。"

    cards = [format_deposit_card(dep, index=i + 1) for i, dep in enumerate(deposits)]
    return "📋 当前有效定期存款列表 (Active FDs):\n\n" + "\n\n".join(cards)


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

    elif field in ("maturity_date", "date"):
        cleaned_date = cleaned.replace("/", "-").replace(".", "-").strip()
        try:
            parsed = datetime.strptime(cleaned_date, "%Y-%m-%d")
            return True, parsed.strftime("%Y-%m-%d"), ""
        except ValueError:
            return False, None, "❌ 日期格式无效，请按照 YYYY-MM-DD 格式输入 (例如: 2026-12-31)。"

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
- "maturity_date" must be in "YYYY-MM-DD" format.

Return ONLY a valid JSON ARRAY of objects matching the schema below. Do NOT include comments or markdown formatting:
[
  {
    "bank_code": "MBB",
    "account_tail": "1234",
    "principal": 50000.00,
    "interest_rate": 3.85,
    "maturity_date": "2026-12-31"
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
    ref_today = today or datetime.now().date()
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
        cleaned_d = str(raw_date).strip().replace("/", "-").replace(".", "-")
        try:
            parsed_d = datetime.strptime(cleaned_d, "%Y-%m-%d").date()
            maturity_str = parsed_d.strftime("%Y-%m-%d")
            if parsed_d < ref_today:
                errors.append(f"到期日 {maturity_str} 早于今天 ({ref_today.strftime('%Y-%m-%d')})")
        except ValueError:
            errors.append(f"到期日格式无效 ({raw_date!r}，应为 YYYY-MM-DD)")

    normalized = {
        "bank_code": bank_code or str(raw_bank or "缺失"),
        "account_tail": account_tail or str(raw_account or "缺失"),
        "principal_amount": principal_val if principal_val is not None else raw_principal,
        "interest_rate": rate_val if rate_val is not None else raw_rate,
        "maturity_date": maturity_str or str(raw_date or "缺失"),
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
    cand_principal = _to_rounded_float(candidate.get("principal_amount") if "principal_amount" in candidate else candidate.get("principal"))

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
    principal_disp = f"${principal_num:,.2f}" if principal_num is not None else str(principal_raw)

    lines = [
        f"📄 存单识别预览 ({index}/{total})",
        f"🏦 银行: {record.get('bank_code', '缺失')}",
        f"🔢 账号尾号: {record.get('account_tail', '缺失')}",
        f"💰 本金: {principal_disp}",
        f"📈 利率: {record.get('interest_rate', '缺失')}%",
        f"📅 到期日: {record.get('maturity_date', '缺失')}",
    ]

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
        f"目标存单: 🏦 {bank} ({tail}) | 到期日 {maturity} | ID: {dep_id[:8]}",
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


def parse_gemini_nl_response(raw_text: str) -> Dict[str, Any]:
    """Parse JSON output from Gemini NL prompt."""
    text = raw_text.strip()
    if "```json" in text:
        text = text.split("```json")[1].split("```")[0].strip()
    elif "```" in text:
        text = text.split("```")[1].strip()

    # Clean up trailing commas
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

    # 1. Match account tail digits (e.g. 1234)
    account_digits = re.findall(r'\b\d{4}\b', query)

    for dep in deposits:
        dep_tail = dep.get('account_tail', '').replace('*', '')
        bank = dep.get('bank_code', '').lower()

        tail_matched = any(d in dep_tail for d in account_digits) if account_digits else False
        bank_matched = bank and (bank in query_lower)

        if tail_matched or bank_matched:
            matches.append(dep)

    return matches


def build_nl_prompt(user_text: str, active_deposits: List[Dict[str, Any]]) -> str:
    """Generate prompt for Gemini to understand user's editing intent."""
    deposits_summary = []
    for dep in active_deposits:
        deposits_summary.append({
            "deposit_id": dep.get("deposit_id"),
            "bank_code": dep.get("bank_code"),
            "account_tail": dep.get("account_tail"),
            "principal_amount": dep.get("principal_amount"),
            "interest_rate": dep.get("interest_rate"),
            "maturity_date": dep.get("maturity_date")
        })

    return f"""
You are an intelligent assistant managing Fixed Deposit records for a family.
The user sent a message asking to update, archive, or query their deposits.

Current Active Fixed Deposits:
{json.dumps(deposits_summary, indent=2, ensure_ascii=False)}

User message:
"{user_text}"

Analyze the user's intent:
1. Identify if the intent is "update" (modifying amount, rate, date, bank), "archive" (closing, maturing, or deleting a deposit), "query" (asking about deposits), or "unknown".
2. Match the specific deposit from the list above based on bank code, account number/tail, amount, or date mentioned in the user message.
3. If intent is "update", specify the fields to update in the "updates" object with standardized keys:
   - "principal_amount": numeric float string (e.g. "60000.0")
   - "interest_rate": numeric float string (e.g. "4.15")
   - "maturity_date": "YYYY-MM-DD"
   - "bank_code": uppercase bank code (e.g. "MBB")
4. If multiple deposits match and it is ambiguous, set "deposit_id": null and explain the ambiguity in "message".
5. Return ONLY a valid JSON object matching this schema:
{{
  "intent": "update" | "archive" | "query" | "unknown",
  "deposit_id": "deposit-id-string" or null,
  "updates": {{
    "principal_amount": "...",
    "interest_rate": "...",
    "maturity_date": "...",
    "bank_code": "..."
  }},
  "message": "A polite, friendly explanation in Chinese of what was changed or clarifying questions if ambiguous."
}}
"""
