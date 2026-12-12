import re
import html
import json
from datetime import datetime
from typing import Optional, Tuple, Dict, Any, List

MIN_ACCOUNT_DIGITS = 4

def is_authorized(chat_id: Any, allowed_chat_id: Optional[Any]) -> bool:
    """Check if the user's chat_id matches the configured allowed chat ID.

    Fails closed: if no CHAT_ID is configured, nobody is authorized.
    """
    if allowed_chat_id is None:
        return False
    allowed_str = str(allowed_chat_id).strip()
    if not allowed_str:
        return False
    return str(chat_id).strip() == allowed_str

def format_deposit_card(deposit: Dict[str, Any], index: Optional[int] = None) -> str:
    """Format a single Fixed Deposit record as a readable card (HTML-escaped for parse_mode=HTML)."""
    prefix = f"{index}. " if index is not None else ""
    bank_code = html.escape(str(deposit.get('bank_code', 'UNK')))
    account_tail = html.escape(str(deposit.get('account_tail', '****')))

    try:
        principal = float(deposit.get('principal_amount', 0.0))
        principal_str = f"${principal:,.2f}"
    except (ValueError, TypeError):
        principal_str = html.escape(f"${deposit.get('principal_amount', '0.00')}")

    rate = html.escape(str(deposit.get('interest_rate', '0.00')))
    maturity_date = html.escape(str(deposit.get('maturity_date', 'N/A')))

    return (
        f"{prefix}🏦 {bank_code}\n"
        f"   🔢 账号: {account_tail}\n"
        f"   💰 本金: {principal_str}\n"
        f"   📈 利率: {rate}%\n"
        f"   📅 到期日: {maturity_date}"
    )

def format_deposit_list(deposits: List[Dict[str, Any]]) -> str:
    """Format a list of deposits (HTML)."""
    if not deposits:
        return "ℹ️ 当前没有正在生效的存单记录 (No active deposits)。"

    cards = [format_deposit_card(dep, index=i + 1) for i, dep in enumerate(deposits)]
    return "📋 <b>当前有效定期存款列表 (Active FDs)</b>:\n\n" + "\n\n".join(cards)

def validate_field_update(field: str, value_str: str) -> Tuple[bool, Any, str]:
    """
    Validate and format user input for a specific field.
    Returns (is_valid, formatted_value, error_message).
    """
    cleaned = value_str.strip()
    if not cleaned:
        return False, None, "输入不能为空 (Input cannot be empty)。"

    if field in ("principal_amount", "principal"):
        cleaned_num = cleaned.replace("$", "").replace(",", "").strip()
        try:
            val = float(cleaned_num)
            if val <= 0:
                return False, None, "❌ 本金金额必须大于 0。"
            return True, str(round(val, 2)), ""
        except ValueError:
            return False, None, "❌ 请输入有效的数字金额 (例如: 50000 或 50000.50)。"

    elif field in ("interest_rate", "rate"):
        cleaned_rate = cleaned.replace("%", "").strip()
        try:
            val = float(cleaned_rate)
            if val < 0 or val > 100:
                return False, None, "❌ 年利率必须在 0% 到 100% 之间。"
            return True, str(round(val, 2)), ""
        except ValueError:
            return False, None, "❌ 请输入有效的利率数值 (例如: 3.85)。"

    elif field in ("maturity_date", "date"):
        cleaned_date = cleaned.replace("/", "-").replace(".", "-").strip()
        try:
            parsed = datetime.strptime(cleaned_date, "%Y-%m-%d")
            return True, parsed.strftime("%Y-%m-%d"), ""
        except ValueError:
            return False, None, "❌ 日期格式无效，请按照 YYYY-MM-DD 格式输入 (例如: 2025-12-31)。"

    elif field in ("bank_code", "bank"):
        code = cleaned.upper()
        if not code.isalpha() or len(code) < 2 or len(code) > 6:
            return False, None, "❌ 银行代码需为 2-6 位纯字母 (例如: MBB, PBB, CIMB, HLB)。"
        return True, code, ""

    elif field in ("account_tail", "account"):
        digits = re.sub(r'\D', '', cleaned)
        if len(digits) >= 4:
            return True, f"****{digits[-4:]}", ""
        return True, cleaned, ""

    return False, None, f"未知字段: {field}"

def _decode_gemini_json(raw_text: str) -> Any:
    """Best-effort decode of a JSON value from Gemini output. Returns None on failure."""
    text = raw_text.strip()
    if "```json" in text:
        text = text.split("```json")[1].split("```")[0].strip()
    elif "```" in text:
        text = text.split("```")[1].strip()

    # Clean up trailing commas
    text = re.sub(r',\s*\}', '}', text)
    text = re.sub(r',\s*\]', ']', text)

    start_idx = next((i for i, c in enumerate(text) if c in '{['), -1)
    if start_idx != -1:
        try:
            result, _ = json.JSONDecoder(strict=False).raw_decode(text[start_idx:])
            return result
        except ValueError:
            pass

    try:
        return json.loads(text, strict=False)
    except ValueError:
        return None

def parse_gemini_nl_response(raw_text: str) -> Dict[str, Any]:
    """Parse JSON output from Gemini NL prompt."""
    data = _decode_gemini_json(raw_text)
    if isinstance(data, dict):
        return data
    return {"intent": "unknown", "message": "无法解析指令。"}

def parse_gemini_deposit_list(raw_text: str) -> List[Any]:
    """Parse Gemini's document-extraction output into a list of raw records."""
    data = _decode_gemini_json(raw_text)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return data
    return []

def validate_extracted_deposit(item: Any) -> Tuple[bool, Optional[Dict[str, Any]], List[str]]:
    """
    Validate one AI-extracted deposit record. Missing or invalid fields are
    reported as errors, never replaced with placeholder defaults.
    Returns (is_valid, clean_record, errors).
    """
    if not isinstance(item, dict):
        return False, None, ["记录格式无效"]

    errors = []
    clean = {}
    field_map = (
        ("bank_code", "bank_code", "银行代码"),
        ("principal", "principal_amount", "本金"),
        ("interest_rate", "interest_rate", "利率"),
        ("maturity_date", "maturity_date", "到期日"),
    )
    for key, validator_field, label in field_map:
        raw = item.get(key)
        if raw is None or str(raw).strip() == "":
            errors.append(f"缺少{label}")
            continue
        ok, value, _ = validate_field_update(validator_field, str(raw))
        if not ok:
            errors.append(f"{label}无效: {raw}")
            continue
        clean[key] = float(value) if key in ("principal", "interest_rate") else value

    account_digits = re.sub(r'\D', '', str(item.get("account_full") or ""))
    if len(account_digits) < MIN_ACCOUNT_DIGITS:
        errors.append("缺少账号或账号少于 4 位数字")
    else:
        clean["account_full"] = account_digits

    if errors:
        return False, None, errors
    return True, clean, []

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
