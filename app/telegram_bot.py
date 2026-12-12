import os
import html
import asyncio
import mimetypes
import google.generativeai as genai
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)
from db import DynamoDBHandler
from bot_helpers import (
    is_authorized,
    format_deposit_card,
    format_deposit_list,
    validate_field_update,
    parse_gemini_nl_response,
    build_nl_prompt,
    match_deposit_heuristically,
    parse_gemini_deposit_list,
    validate_extracted_deposit,
)

# Initialize Gemini
gemini_api_key = os.getenv("GEMINI_API_KEY")
if gemini_api_key:
    genai.configure(api_key=gemini_api_key)
    generation_config = {
        "temperature": 0.1,
        "top_p": 1,
        "top_k": 1,
        "max_output_tokens": 8192,
        "response_mime_type": "application/json",
    }
    model = genai.GenerativeModel(
        model_name=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
        generation_config=generation_config,
    )
else:
    model = None

db = DynamoDBHandler()
HTML = "HTML"

async def run_blocking(func, *args, **kwargs):
    """Run a blocking call (boto3 / Gemini) in a worker thread so the bot's event loop stays responsive."""
    return await asyncio.to_thread(func, *args, **kwargs)

def build_deposit_list_keyboard(deposits: list) -> list:
    """One [edit, archive] row per deposit plus a refresh row."""
    keyboard = []
    for i, dep in enumerate(deposits):
        dep_id = dep.get('deposit_id', '')
        bank = dep.get('bank_code', 'FD')
        tail = dep.get('account_tail', '')[-4:]
        label = f"#{i+1} {bank}" + (f" ({tail})" if tail else "")
        keyboard.append([
            InlineKeyboardButton(f"✏️ 修改 {label}", callback_data=f"edit:{dep_id}"),
            InlineKeyboardButton(f"🗑️ 归档 {label}", callback_data=f"arch:{dep_id}")
        ])
    keyboard.append([InlineKeyboardButton("🔄 刷新列表", callback_data="refresh_list")])
    return keyboard

async def check_auth(update: Update) -> bool:
    """Validate that the incoming update is from the authorized user/chat."""
    allowed_chat_id = os.getenv("CHAT_ID")
    chat_id = update.effective_chat.id if update.effective_chat else None
    if not is_authorized(chat_id, allowed_chat_id):
        if update.effective_message:
            await update.effective_message.reply_text("⛔ 您没有访问此机器人的权限 (Unauthorized access)。")
        return False
    return True

def build_archive_confirmation(deposit: dict):
    """Build the archive confirmation text + keyboard shared by button and AI flows."""
    dep_id = deposit.get('deposit_id', '')
    card = format_deposit_card(deposit)
    keyboard = [
        [
            InlineKeyboardButton("✅ 确认归档/结清", callback_data=f"confirm_arch:{dep_id}"),
            InlineKeyboardButton("❌ 取消", callback_data="cancel_action")
        ]
    ]
    text = f"⚠️ 确认归档存单？\n\n{card}\n\n归档后将从有效列表中移除（历史记录仍保留）。"
    return text, InlineKeyboardMarkup(keyboard)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    await update.message.reply_text(
        "🏦 <b>欢迎使用家庭定期存款管理机器人 (Family FD Tracker)</b>\n\n"
        "您可以随时进行以下操作：\n"
        "📸 <b>新增存单</b>：直接发送存单照片或 PDF 文件，AI 识别后预览，确认后录入。\n"
        "📋 <b>按键查看/修改</b>：发送 /list 或 /manage，查看所有存单并点击按键进行修改或归档。\n"
        "💬 <b>AI 自然语言修改</b>：直接发文字指令，例如：\n"
        "   • <i>“把刚才 MBB 的金额改成 60,000”</i>\n"
        "   • <i>“把 PBB 尾号 5678 的利率改成 4.05%”</i>\n"
        "   • <i>“MBB 1234 已经结清了，帮我归档”</i>\n"
        "❓ <b>查看帮助</b>：发送 /help",
        parse_mode=HTML
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    await update.message.reply_text(
        "📖 <b>使用指南 (Help Guide)</b>:\n\n"
        "1️⃣ <b>发送照片或 PDF</b>：自动识别银行代码、金额、利率、到期日，预览确认后录入系统。\n"
        "2️⃣ <b>/list 或 /manage</b>：列出当前有效存单，每张存单附带 <code>[✏️ 修改]</code> 和 <code>[🗑️ 归档]</code> 按钮。\n"
        "3️⃣ <b>自然语言修改</b>：直接发送文字给机器人，例如：\n"
        "   - <i>“把 MBB 的金额改成 55000”</i>\n"
        "   - <i>“把 2025-12-31 到期的那笔年利率改成 4.1%”</i>\n"
        "   - <i>“把 PBB 存单结清归档”</i>\n"
        "4️⃣ <b>/cancel</b>：取消当前正在进行的按键修改操作。",
        parse_mode=HTML
    )

async def list_deposits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    deposits = await run_blocking(db.get_all_active_deposits)
    if not deposits:
        await update.message.reply_text("ℹ️ 当前没有生效的存单记录 (No active deposits)。")
        return

    reply_markup = InlineKeyboardMarkup(build_deposit_list_keyboard(deposits))
    await update.message.reply_text(format_deposit_list(deposits), reply_markup=reply_markup, parse_mode=HTML)

async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    context.user_data.pop('pending_edit', None)
    await update.message.reply_text("⏹️ 已取消当前修改操作。")

async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not is_authorized(query.message.chat_id, os.getenv("CHAT_ID")):
        await query.edit_message_text("⛔ 您没有权限进行此操作。")
        return

    data = query.data

    if data == "refresh_list":
        deposits = await run_blocking(db.get_all_active_deposits)
        reply_markup = InlineKeyboardMarkup(build_deposit_list_keyboard(deposits))
        await query.edit_message_text(format_deposit_list(deposits), reply_markup=reply_markup, parse_mode=HTML)
        return

    elif data.startswith("edit:"):
        dep_id = data.split(":", 1)[1]
        deposit = await run_blocking(db.get_deposit_by_id, dep_id)
        if not deposit:
            await query.edit_message_text("❌ 未找到该存单记录，可能已被删除或归档。")
            return

        card = format_deposit_card(deposit)
        msg = f"✏️ <b>正在修改存单</b>:\n\n{card}\n\n请选择要修改的具体项目："
        keyboard = [
            [
                InlineKeyboardButton("💰 本金金额", callback_data=f"fld:{dep_id}:principal_amount"),
                InlineKeyboardButton("📈 年利率", callback_data=f"fld:{dep_id}:interest_rate")
            ],
            [
                InlineKeyboardButton("📅 到期日期", callback_data=f"fld:{dep_id}:maturity_date"),
                InlineKeyboardButton("🏦 银行代码", callback_data=f"fld:{dep_id}:bank_code")
            ],
            [
                InlineKeyboardButton("🔢 账号尾号", callback_data=f"fld:{dep_id}:account_tail"),
                InlineKeyboardButton("❌ 取消操作", callback_data="cancel_action")
            ]
        ]
        await query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=HTML)
        return

    elif data.startswith("fld:"):
        _, dep_id, field = data.split(":", 2)
        deposit = await run_blocking(db.get_deposit_by_id, dep_id)
        if not deposit:
            await query.edit_message_text("❌ 未找到该存单记录。")
            return

        field_names = {
            "principal_amount": "本金金额 (例如: 65000 或 65000.50)",
            "interest_rate": "年利率 (例如: 3.95)",
            "maturity_date": "到期日 (格式: YYYY-MM-DD，例如: 2026-12-31)",
            "bank_code": "银行代号 (例如: MBB, PBB, CIMB)",
            "account_tail": "账号尾号 (例如: 1234)"
        }
        field_desc = field_names.get(field, field)
        context.user_data['pending_edit'] = {
            'deposit_id': dep_id,
            'field': field
        }
        keyboard = [[InlineKeyboardButton("❌ 取消修改", callback_data="cancel_action")]]
        await query.message.reply_text(
            f"✍️ 请直接在对话框回复新的 <b>{html.escape(field_desc)}</b>：",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=HTML
        )
        return

    elif data.startswith("arch:"):
        dep_id = data.split(":", 1)[1]
        deposit = await run_blocking(db.get_deposit_by_id, dep_id)
        if not deposit:
            await query.edit_message_text("❌ 未找到该存单记录。")
            return

        text, reply_markup = build_archive_confirmation(deposit)
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=HTML)
        return

    elif data.startswith("confirm_arch:"):
        dep_id = data.split(":", 1)[1]
        success = await run_blocking(db.archive_deposit, dep_id)
        if success:
            await query.edit_message_text("✅ 存单已成功归档并标记为已结清！(Archived successfully)")
        else:
            await query.edit_message_text("❌ 归档失败，请稍后重试。")
        return

    elif data == "confirm_import":
        pending = context.user_data.pop('pending_import', None)
        if not pending:
            await query.edit_message_text("⚠️ 没有待确认的录入记录（可能已过期或已处理），请重新发送存单。")
            return
        await query.edit_message_text(await run_blocking(save_pending_import, pending))
        return

    elif data == "cancel_action":
        context.user_data.pop('pending_edit', None)
        context.user_data.pop('pending_import', None)
        await query.edit_message_text("⏹️ 已取消操作。")
        return

async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    user_text = update.message.text.strip()

    # Case A: User is in active inline-button edit flow
    if 'pending_edit' in context.user_data:
        pending = context.user_data['pending_edit']
        dep_id = pending['deposit_id']
        field = pending['field']

        is_valid, parsed_val, err_msg = validate_field_update(field, user_text)
        if not is_valid:
            await update.message.reply_text(f"{err_msg}\n请重新输入，或发送 /cancel 取消。")
            return

        # Apply update
        success = await run_blocking(db.update_deposit, dep_id, {field: parsed_val})
        context.user_data.pop('pending_edit', None)
        if success:
            updated = await run_blocking(db.get_deposit_by_id, dep_id)
            card = format_deposit_card(updated) if updated else ""
            await update.message.reply_text(f"✅ <b>修改成功！</b>\n\n{card}", parse_mode=HTML)
        else:
            await update.message.reply_text("❌ 更新数据库时出错，请重试。")
        return

    # Case B: Natural Language handling via Gemini
    active_deposits = await run_blocking(db.get_all_active_deposits)
    if not active_deposits:
        await update.message.reply_text(
            "ℹ️ 当前没有生效的存单记录。\n您可以发送存单照片/PDF进行添加，或发送 /help 查看说明。"
        )
        return

    if not model:
        await update.message.reply_text("⚠️ 服务器未配置 GEMINI_API_KEY，无法解析自然语言。请发送 /list 使用按键操作。")
        return

    await update.message.reply_text("🤖 正在理解您的指令... ⏳")

    try:
        prompt = build_nl_prompt(user_text, active_deposits)
        response = await run_blocking(model.generate_content, prompt)
        parsed = parse_gemini_nl_response(response.text)
        intent = parsed.get("intent")
        dep_id = parsed.get("deposit_id")
        updates = parsed.get("updates", {})
        reply_msg = html.escape(str(parsed.get("message") or ""))

        active_by_id = {d.get('deposit_id'): d for d in active_deposits}
        if intent in ("update", "archive") and dep_id and dep_id not in active_by_id:
            print(f"⚠️ Gemini returned unknown deposit_id: {dep_id}")
            await update.message.reply_text("⚠️ 未找到 AI 指定的存单，请发送 /list 使用按键操作。")
            return

        if intent == "update" and dep_id and updates:
            # Clean and validate updates
            validated_updates = {}
            for f, v in updates.items():
                ok, val, _ = validate_field_update(f, str(v))
                if ok:
                    validated_updates[f] = val

            if not validated_updates:
                await update.message.reply_text("⚠️ 解析到了修改意图，但修改内容无效，请换个说法或发送 /list 使用按键修改。")
            elif await run_blocking(db.update_deposit, dep_id, validated_updates):
                updated_dep = await run_blocking(db.get_deposit_by_id, dep_id)
                card = format_deposit_card(updated_dep) if updated_dep else ""
                msg = f"✅ {reply_msg or '修改成功！'}\n\n{card}"
                await update.message.reply_text(msg, parse_mode=HTML)
            else:
                await update.message.reply_text("❌ 修改失败，数据库未更新，请稍后重试或发送 /list 使用按键修改。")

        elif intent == "archive" and dep_id:
            text, reply_markup = build_archive_confirmation(active_by_id[dep_id])
            await update.message.reply_text(text, reply_markup=reply_markup, parse_mode=HTML)

        elif intent == "query" or not dep_id:
            matches = match_deposit_heuristically(user_text, active_deposits)
            if len(matches) > 1 and not dep_id:
                cards = [format_deposit_card(d, index=i+1) for i, d in enumerate(matches)]
                await update.message.reply_text(
                    "🔍 找到多张可能匹配的存单：\n\n" + "\n\n".join(cards) + "\n\n建议发送 /list 使用按键进行精确修改。",
                    parse_mode=HTML
                )
            else:
                await update.message.reply_text(
                    reply_msg or "未能明确匹配具体的存单，您可以发送 /list 使用按键操作。", parse_mode=HTML
                )

        else:
            await update.message.reply_text(
                reply_msg or "未能理解您的指令，您可以发送 /list 查看存单列表并使用按键修改。", parse_mode=HTML
            )

    except Exception as e:
        print(f"❌ Error handling natural language: {e}")
        await update.message.reply_text("❌ 处理指令时出错，请稍后重试。\n您可以发送 /list 使用按键修改。")

EXTRACTION_PROMPT = """
Extract ALL fixed deposit records from this document. The document might be a table, a formal letter, a receipt, or any other format. Dynamically identify and extract all distinct fixed deposit placements you can find.

Return ONLY a valid JSON ARRAY of objects matching the keys below. Do NOT include any comments (//), trailing commas, or markdown formatting.
[
  {
    "bank_code": "MBB",
    "account_full": "1234567890",
    "principal": 50000.00,
    "interest_rate": 3.85,
    "maturity_date": "2024-12-31"
  }
]
(Note: bank_code should be a 3-4 letter shortcode for the bank. principal and interest_rate should be numbers, not strings).
"""

def format_import_preview(valid_records: list, rejected: list) -> str:
    """Build the preview text shown before AI-extracted records are saved."""
    lines = [f"🔍 识别到 {len(valid_records)} 笔有效存单，请核对后确认录入：\n"]
    for i, rec in enumerate(valid_records, start=1):
        preview = {
            'bank_code': rec['bank_code'],
            'account_tail': db.mask_account(rec['account_full']),
            'principal_amount': rec['principal'],
            'interest_rate': rec['interest_rate'],
            'maturity_date': rec['maturity_date'],
        }
        lines.append(format_deposit_card(preview, index=i))
    if rejected:
        lines.append(f"\n⚠️ 以下 {len(rejected)} 笔信息不完整，已跳过：")
        for i, errors in enumerate(rejected, start=1):
            lines.append(f"   {i}. {html.escape('；'.join(errors))}")
    return "\n".join(lines)

def save_pending_import(records: list) -> str:
    """Save confirmed records one by one; report successes and failures."""
    saved, failed = [], []
    for rec in records:
        try:
            db.add_deposit(**rec)
            saved.append(rec)
        except Exception as e:
            print(f"❌ Failed to save deposit {rec.get('bank_code')}: {e}")
            failed.append(rec)
    msg = f"✅ 已成功录入 {len(saved)} 笔存单。"
    if failed:
        names = "、".join(f"{r.get('bank_code')} {db.mask_account(r.get('account_full', ''))}" for r in failed)
        msg += f"\n❌ {len(failed)} 笔录入失败：{names}，请重新发送。"
    return msg

async def process_document_or_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, file_obj, file_name: str, suffix: str):
    if not await check_auth(update):
        return

    if not model:
        await update.message.reply_text("Error: GEMINI_API_KEY is not configured on the server.")
        return

    await update.message.reply_text("Processing your document... Please wait ⏳")

    try:
        file_data = bytes(await file_obj.download_as_bytearray())
        mime_type = {".pdf": "application/pdf", ".png": "image/png"}.get(suffix, "image/jpeg")

        response = await run_blocking(model.generate_content, [
            {"mime_type": mime_type, "data": file_data},
            EXTRACTION_PROMPT
        ])

        valid_records, rejected = [], []
        for item in parse_gemini_deposit_list(response.text):
            ok, clean, errors = validate_extracted_deposit(item)
            if ok:
                valid_records.append(clean)
            else:
                rejected.append(errors)

        if not valid_records:
            detail = f"\n{len(rejected)} 笔记录信息不完整。" if rejected else ""
            await update.message.reply_text(f"❌ 未识别到完整的定期存款记录，未录入任何数据。{detail}")
            return

        context.user_data['pending_import'] = valid_records
        keyboard = [[
            InlineKeyboardButton(f"✅ 确认录入 {len(valid_records)} 笔", callback_data="confirm_import"),
            InlineKeyboardButton("❌ 取消", callback_data="cancel_action")
        ]]
        await update.message.reply_text(
            format_import_preview(valid_records, rejected),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=HTML
        )

    except Exception as e:
        print(f"❌ Failed to process document {file_name}: {e}")
        await update.message.reply_text("❌ 存单识别失败，请稍后重试或换一张更清晰的图片。")

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    photo_file = await update.message.photo[-1].get_file()
    await process_document_or_photo(update, context, photo_file, "FD_Receipt_Photo", ".jpg")

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    document = update.message.document
    if document.mime_type not in ['application/pdf', 'image/jpeg', 'image/png']:
        await update.message.reply_text("❌ Please send a PDF or an image file.")
        return
    
    doc_file = await document.get_file()
    suffix = mimetypes.guess_extension(document.mime_type) or ".pdf"
    await process_document_or_photo(update, context, doc_file, document.file_name or "FD_Receipt_Doc", suffix)

def main():
    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        print("BOT_TOKEN is not set. Telegram bot will not start.")
        return
    if not (os.getenv("CHAT_ID") or "").strip():
        print("⚠️ CHAT_ID is not set: the bot will reject every user until it is configured.")

    application = ApplicationBuilder().token(bot_token).build()
    
    application.add_handler(CommandHandler('start', start))
    application.add_handler(CommandHandler('help', help_command))
    application.add_handler(CommandHandler('list', list_deposits))
    application.add_handler(CommandHandler('manage', list_deposits))
    application.add_handler(CommandHandler('cancel', cancel_command))
    application.add_handler(CallbackQueryHandler(handle_callback_query))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    application.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))
    
    print("Telegram bot started polling...")
    application.run_polling()

if __name__ == '__main__':
    main()
