import os
import uuid
import asyncio
import tempfile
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
    build_nl_prompt,
    match_deposit_heuristically,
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
    try:
        model = genai.GenerativeModel(model_name="gemini-2.5-flash", generation_config=generation_config)
    except Exception:
        model = genai.GenerativeModel(model_name="gemini-1.5-flash", generation_config=generation_config)
else:
    model = None

db = DynamoDBHandler()


def _extract_auth_ids(update: Update):
    chat_id = None
    user_id = None
    if update.callback_query:
        query = update.callback_query
        if query.message:
            chat_id = query.message.chat_id
        if query.from_user:
            user_id = query.from_user.id
    if chat_id is None and update.effective_chat:
        chat_id = update.effective_chat.id
    if user_id is None and update.effective_user:
        user_id = update.effective_user.id
    return chat_id, user_id


async def check_auth(update: Update) -> bool:
    """Fail-closed authorization check using ALLOWED_USER_IDS (preferred) or legacy CHAT_ID."""
    allowed_chat_id = os.getenv("CHAT_ID")
    allowed_user_ids = os.getenv("ALLOWED_USER_IDS")
    chat_id, user_id = _extract_auth_ids(update)

    if not is_authorized(
        chat_id,
        allowed_chat_id,
        user_id=user_id,
        allowed_user_ids=allowed_user_ids,
    ):
        if update.callback_query:
            await update.callback_query.edit_message_text("⛔ 您没有权限进行此操作 (Unauthorized access)。")
        elif update.effective_message:
            await update.effective_message.reply_text("⛔ 您没有访问此机器人的权限 (Unauthorized access)。")
        return False
    return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    await update.message.reply_text(
        "🏦 欢迎使用家庭定期存款管理机器人 (Family FD Tracker)\n\n"
        "您可以随时进行以下操作：\n"
        "📸 新增存单：直接发送存单照片或 PDF 文件，AI 识别后会发送预览卡片，确认后才入库。\n"
        "📋 按键查看/修改：发送 /list 或 /manage，查看所有存单并点击按键进行修改或归档。\n"
        "💬 AI 自然语言修改：直接发文字指令（会先发变更预览供确认），例如：\n"
        "   • “把刚才 MBB 的金额改成 60,000”\n"
        "   • “把 PBB 尾号 5678 的利率改成 4.05%”\n"
        "   • “MBB 1234 已经结清了，帮我归档”\n"
        "❓ 查看帮助：发送 /help"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    await update.message.reply_text(
        "📖 使用指南 (Help Guide):\n\n"
        "1️⃣ 发送照片或 PDF：自动识别银行代码、账号尾号、金额、利率、到期日，发送预览卡片确认后入库。\n"
        "2️⃣ /list 或 /manage：列出当前有效存单，每张存单附带 [✏️ 修改] 和 [🗑️ 归档] 按钮。\n"
        "3️⃣ 自然语言修改：直接发送文字给机器人，确认变更预览后执行，例如：\n"
        "   - “把 MBB 的金额改成 55000”\n"
        "   - “把 2026-12-31 到期的那笔年利率改成 4.1%”\n"
        "   - “把 PBB 存单结清归档”\n"
        "4️⃣ /cancel：取消当前正在进行的修改或确认操作。"
    )


async def list_deposits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    deposits = db.get_all_active_deposits()
    if not deposits:
        await update.message.reply_text("ℹ️ 当前没有生效的存单记录 (No active deposits)。")
        return

    text = format_deposit_list(deposits)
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
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(text, reply_markup=reply_markup)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    context.user_data.pop('pending_edit', None)
    context.user_data.pop('pending_ocr', None)
    context.user_data.pop('pending_nl', None)
    await update.message.reply_text("⏹️ 已取消当前操作。")


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not await check_auth(update):
        return

    data = query.data or ""

    if data == "refresh_list":
        deposits = db.get_all_active_deposits()
        text = format_deposit_list(deposits)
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
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
        return

    elif data.startswith("ocr_ok:"):
        token = data.split(":", 1)[1]
        pending_ocr = context.user_data.get('pending_ocr', {})
        entry = pending_ocr.pop(token, None)
        if not entry:
            await query.edit_message_text("⚠️ 该 OCR 确认已失效或已处理，请重新发送存单。")
            return

        record = entry.get("record", {})
        is_valid, normalized, errors = validate_ocr_record(record)
        if not is_valid:
            err_lines = "\n".join(f"  • {e}" for e in errors)
            await query.edit_message_text(f"🔴 校验未通过，禁止入库：\n{err_lines}")
            return

        active_deposits = db.get_all_active_deposits()
        if entry.get("is_duplicate") or is_duplicate_deposit(normalized, active_deposits):
            await query.edit_message_text("⏭️ 该存单与现有 ACTIVE 存单重复（银行+账号尾号+到期日+金额一致），已跳过入库。")
            return

        try:
            dep_id = db.add_deposit(
                bank_code=normalized["bank_code"],
                account_full=normalized["account_tail"],
                principal=float(normalized["principal_amount"]),
                interest_rate=float(normalized["interest_rate"]),
                maturity_date=normalized["maturity_date"],
            )
            if not dep_id:
                await query.edit_message_text("❌ 写入数据库失败，未返回存单 ID，请稍后重试。")
                return
            card = format_deposit_card({
                "deposit_id": dep_id,
                "bank_code": normalized["bank_code"],
                "account_tail": normalized["account_tail"],
                "principal_amount": str(normalized["principal_amount"]),
                "interest_rate": str(normalized["interest_rate"]),
                "maturity_date": normalized["maturity_date"],
            })
            await query.edit_message_text(f"✅ 存单已确认并成功入库！\n\n{card}")
        except Exception as e:
            await query.edit_message_text(f"❌ 写入数据库失败: {str(e)}")
        return

    elif data.startswith("ocr_cancel:"):
        token = data.split(":", 1)[1]
        context.user_data.get('pending_ocr', {}).pop(token, None)
        await query.edit_message_text("⏹️ 已取消该存单入库。")
        return

    elif data.startswith("nl_ok:"):
        token = data.split(":", 1)[1]
        pending_nl = context.user_data.get('pending_nl', {})
        entry = pending_nl.pop(token, None)
        if not entry:
            await query.edit_message_text("⚠️ 该确认已失效或已处理，请重新发送指令。")
            return

        intent = entry.get("intent")
        dep_id = entry.get("deposit_id")
        deposit = db.get_deposit_by_id(dep_id)
        if not deposit:
            await query.edit_message_text("❌ 无法在当前有效存单中匹配该记录（可能已归档或不存在），未执行操作。")
            return

        if intent == "update":
            updates = entry.get("updates", {})
            success = db.update_deposit(dep_id, updates)
            if success:
                updated_dep = db.get_deposit_by_id(dep_id)
                card = format_deposit_card(updated_dep) if updated_dep else ""
                await query.edit_message_text(f"✅ 修改成功！\n\n{card}")
            else:
                await query.edit_message_text("❌ 修改失败，数据库更新未成功，请稍后重试。")
            return

        elif intent == "archive":
            success = db.archive_deposit(dep_id)
            if success:
                await query.edit_message_text("✅ 存单已成功归档并标记为已结清！")
            else:
                await query.edit_message_text("❌ 归档失败，数据库操作未成功，请稍后重试。")
            return

        await query.edit_message_text("❌ 未知待确认操作。")
        return

    elif data.startswith("nl_cancel:"):
        token = data.split(":", 1)[1]
        context.user_data.get('pending_nl', {}).pop(token, None)
        await query.edit_message_text("⏹️ 已取消该修改/归档操作。")
        return

    elif data.startswith("edit:"):
        dep_id = data.split(":", 1)[1]
        deposit = db.get_deposit_by_id(dep_id)
        if not deposit:
            await query.edit_message_text("❌ 未找到该存单记录，可能已被删除或归档。")
            return

        card = format_deposit_card(deposit)
        msg = f"✏️ 正在修改存单:\n\n{card}\n\n请选择要修改的具体项目："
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
        await query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(keyboard))
        return

    elif data.startswith("fld:"):
        _, dep_id, field = data.split(":", 2)
        deposit = db.get_deposit_by_id(dep_id)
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
            f"✍️ 请直接在对话框回复新的 {field_desc}：",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    elif data.startswith("arch:"):
        dep_id = data.split(":", 1)[1]
        deposit = db.get_deposit_by_id(dep_id)
        if not deposit:
            await query.edit_message_text("❌ 未找到该存单记录。")
            return

        card = format_deposit_card(deposit)
        keyboard = [
            [
                InlineKeyboardButton("✅ 确认归档/结清", callback_data=f"confirm_arch:{dep_id}"),
                InlineKeyboardButton("❌ 取消", callback_data="cancel_action")
            ]
        ]
        await query.edit_message_text(
            f"⚠️ 确认归档存单？\n\n{card}\n\n归档后将从有效列表中移除（历史记录仍保留）。",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    elif data.startswith("confirm_arch:"):
        dep_id = data.split(":", 1)[1]
        success = db.archive_deposit(dep_id)
        if success:
            await query.edit_message_text("✅ 存单已成功归档并标记为已结清！(Archived successfully)")
        else:
            await query.edit_message_text("❌ 归档失败，请稍后重试。")
        return

    elif data == "cancel_action":
        context.user_data.pop('pending_edit', None)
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

        success = db.update_deposit(dep_id, {field: parsed_val})
        context.user_data.pop('pending_edit', None)
        if success:
            updated = db.get_deposit_by_id(dep_id)
            card = format_deposit_card(updated) if updated else ""
            await update.message.reply_text(f"✅ 修改成功！\n\n{card}")
        else:
            await update.message.reply_text("❌ 更新数据库时出错，请重试。")
        return

    # Case B: Natural Language handling via Gemini (preview + confirm required)
    active_deposits = db.get_all_active_deposits()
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
        response = await asyncio.to_thread(model.generate_content, prompt)
        parsed = parse_gemini_nl_response(response.text)
        intent = parsed.get("intent")
        dep_id = parsed.get("deposit_id")
        updates = parsed.get("updates") or {}
        reply_msg = parsed.get("message", "")

        active_by_id = {d.get("deposit_id"): d for d in active_deposits if d.get("deposit_id")}

        if intent in ("update", "archive"):
            if not dep_id:
                matches = match_deposit_heuristically(user_text, active_deposits)
                if len(matches) > 1:
                    cards = [format_deposit_card(d, index=i + 1) for i, d in enumerate(matches)]
                    await update.message.reply_text(
                        "🔍 找到多张可能匹配的存单：\n\n" + "\n\n".join(cards) + "\n\n建议发送 /list 使用按键进行精确修改。"
                    )
                else:
                    await update.message.reply_text(reply_msg or "❌ 无法明确匹配到具体的有效存单，请发送 /list 使用按键操作。")
                return

            if dep_id not in active_by_id:
                await update.message.reply_text(
                    "❌ 无法匹配该存单：解析出的存单 ID 不在当前有效 (ACTIVE) 列表中，未执行任何更改。请发送 /list 查看有效存单。"
                )
                return

            target_dep = active_by_id[dep_id]

            if intent == "update":
                validated_updates = {}
                invalid_fields = []
                for f, v in updates.items():
                    ok, val, err = validate_field_update(f, str(v))
                    if ok:
                        validated_updates[f] = val
                    else:
                        invalid_fields.append(f"{f}: {err}")

                if not validated_updates:
                    detail = "\n".join(invalid_fields) if invalid_fields else str(updates)
                    await update.message.reply_text(f"⚠️ 解析到了修改意图，但修改内容无效：\n{detail}")
                    return

                token = uuid.uuid4().hex[:8]
                context.user_data.setdefault('pending_nl', {})[token] = {
                    'intent': 'update',
                    'deposit_id': dep_id,
                    'updates': validated_updates,
                }
                preview_text = format_nl_preview("update", target_dep, validated_updates)
                keyboard = [[
                    InlineKeyboardButton("✅ 确认", callback_data=f"nl_ok:{token}"),
                    InlineKeyboardButton("❌ 取消", callback_data=f"nl_cancel:{token}"),
                ]]
                await update.message.reply_text(preview_text, reply_markup=InlineKeyboardMarkup(keyboard))
                return

            if intent == "archive":
                token = uuid.uuid4().hex[:8]
                context.user_data.setdefault('pending_nl', {})[token] = {
                    'intent': 'archive',
                    'deposit_id': dep_id,
                }
                preview_text = format_nl_preview("archive", target_dep)
                keyboard = [[
                    InlineKeyboardButton("✅ 确认", callback_data=f"nl_ok:{token}"),
                    InlineKeyboardButton("❌ 取消", callback_data=f"nl_cancel:{token}"),
                ]]
                await update.message.reply_text(preview_text, reply_markup=InlineKeyboardMarkup(keyboard))
                return

        elif intent == "query" or not dep_id:
            matches = match_deposit_heuristically(user_text, active_deposits)
            if len(matches) > 1 and not dep_id:
                cards = [format_deposit_card(d, index=i + 1) for i, d in enumerate(matches)]
                await update.message.reply_text(
                    "🔍 找到多张可能匹配的存单：\n\n" + "\n\n".join(cards) + "\n\n建议发送 /list 使用按键进行精确修改。"
                )
            else:
                await update.message.reply_text(reply_msg or "未能明确匹配具体的存单，您可以发送 /list 使用按键操作。")

        else:
            await update.message.reply_text(reply_msg or "未能理解您的指令，您可以发送 /list 查看存单列表并使用按键修改。")

    except Exception as e:
        print(f"Error handling natural language: {e}")
        await update.message.reply_text(f"❌ 处理指令时出错: {str(e)}\n您可以发送 /list 使用按键修改。")


async def process_document_or_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, file_obj, file_name: str, suffix: str):
    if not await check_auth(update):
        return

    if not model:
        await update.message.reply_text("Error: GEMINI_API_KEY is not configured on the server.")
        return

    await update.message.reply_text("📄 正在识别存单内容，请稍候 ⏳...")

    temp_file_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_file:
            temp_file_path = temp_file.name

        await file_obj.download_to_drive(temp_file_path)

        with open(temp_file_path, "rb") as f:
            file_data = f.read()

        mime_type = "application/pdf" if temp_file_path.lower().endswith(".pdf") else "image/jpeg"
        if suffix.lower() == ".png":
            mime_type = "image/png"

        prompt = build_ocr_prompt()
        response = await asyncio.to_thread(
            model.generate_content,
            [
                {"mime_type": mime_type, "data": file_data},
                prompt,
            ],
        )

        result = parse_gemini_ocr_response(response.text)
        if not result:
            await update.message.reply_text("❌ 未能从文件中识别出任何定期存款记录。")
            return

        active_deposits = db.get_all_active_deposits()
        pending_ocr = context.user_data.setdefault('pending_ocr', {})
        total = len(result)

        for idx, item in enumerate(result, start=1):
            is_valid, normalized, errors = validate_ocr_record(item)
            dup = is_duplicate_deposit(normalized, active_deposits) if is_valid else False
            preview_text = format_ocr_preview_card(normalized, idx, total, errors, dup)

            if not is_valid:
                await update.message.reply_text(preview_text)
            else:
                token = uuid.uuid4().hex[:8]
                pending_ocr[token] = {
                    "record": normalized,
                    "is_duplicate": dup,
                }
                keyboard = [[
                    InlineKeyboardButton("✅ 确认入库", callback_data=f"ocr_ok:{token}"),
                    InlineKeyboardButton("❌ 取消", callback_data=f"ocr_cancel:{token}"),
                ]]
                await update.message.reply_text(preview_text, reply_markup=InlineKeyboardMarkup(keyboard))

    except Exception as e:
        await update.message.reply_text(f"❌ 处理文件时出错: {str(e)}")
    finally:
        if temp_file_path and os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path)
            except OSError:
                pass


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    photo_file = await update.message.photo[-1].get_file()
    await process_document_or_photo(update, context, photo_file, "FD_Receipt_Photo", ".jpg")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_auth(update):
        return
    document = update.message.document
    if document.mime_type not in ['application/pdf', 'image/jpeg', 'image/png']:
        await update.message.reply_text("❌ 请发送 PDF 或图片文件 (JPEG/PNG)。")
        return

    doc_file = await document.get_file()
    suffix = mimetypes.guess_extension(document.mime_type) or ".pdf"
    await process_document_or_photo(update, context, doc_file, document.file_name or "FD_Receipt_Doc", suffix)


def main():
    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        print("ERROR: BOT_TOKEN is not set. Telegram bot will not start.")
        return

    if not is_auth_configured(os.getenv("CHAT_ID"), os.getenv("ALLOWED_USER_IDS")):
        print("ERROR: Neither ALLOWED_USER_IDS nor CHAT_ID is configured! All requests will be rejected (fail-closed).")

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
