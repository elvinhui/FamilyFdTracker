# Pitfalls (FamilyFdTracker)

Repo-specific mistakes and their fixes. Read before changing code here.

## Bot open to everyone when CHAT_ID is unset

- **Symptom:** With `CHAT_ID` empty or missing, any Telegram user could list, edit and archive deposits.
- **Root cause:** `is_authorized` treated a missing allow-list as "allow all" (fail open).
- **Fix:** `app/bot_helpers.py::is_authorized` now returns `False` when `CHAT_ID` is unset/blank; `telegram_bot.main` warns at startup. Test: `tests/test_bot_helpers.py::test_is_authorized`.
- **Prevention:** Auth checks must fail closed. A missing config value means "deny", never "allow".

## Streamlit port bypassed Caddy basic_auth

- **Symptom:** Dashboard reachable on `:8501` with no login, skipping Caddy.
- **Root cause:** `docker-compose.yml` published `8501:8501` on the host.
- **Fix:** Removed the `ports` mapping for `app`; Caddy reaches `app:8501` over `secure_net`.
- **Prevention:** Only the reverse proxy publishes host ports. Never publish an app port that the proxy is supposed to protect.

## update_item silently created partial records

- **Symptom:** An AI-hallucinated `deposit_id` produced a new ACTIVE item with only the updated fields.
- **Root cause:** DynamoDB `update_item` upserts when the key does not exist; the NL flow passed Gemini's id straight through.
- **Fix:** `DynamoDBHandler.update_deposit` adds `ConditionExpression='attribute_exists(deposit_id)'`; `handle_text_message` rejects ids not in the active list. Tests: `tests/test_db.py::test_update_deposit_requires_existing_item`, `tests/test_telegram_bot.py::test_update_with_unknown_deposit_id_is_rejected`.
- **Prevention:** Every `update_item` needs an existence condition. Never trust IDs returned by an LLM. Check them against data you loaded.

## AI archive skipped confirmation and success was reported blindly

- **Symptom:** A natural-language message archived a deposit immediately; failed writes still replied ✅.
- **Root cause:** The NL path called `archive_deposit`/`update_deposit` directly and ignored their return values.
- **Fix:** The NL archive now shows the same confirm keyboard as the button flow (`build_archive_confirmation`); a failed update replies ❌. Tests: `test_archive_requires_confirmation`, `test_update_failure_is_reported`.
- **Prevention:** Destructive actions from AI intent always need a human confirm step. Always check DB write results before replying success.

## Archive (status change) could lose the record

- **Symptom:** If the `put_item` after `delete_item` failed, the deposit vanished.
- **Root cause:** `status` is the sort key, so changing it is delete + put, and these were two separate calls.
- **Fix:** `DynamoDBHandler.update_status` uses `transact_write_items` (Delete + Put with conditions) and returns `False` on failure. Tests: `tests/test_db.py::test_archive_deposit_is_atomic`, `test_archive_deposit_transaction_failure_returns_false`.
- **Prevention:** Any multi-step write that must succeed together goes in a DynamoDB transaction.

## Document import saved placeholder data without review

- **Symptom:** Missing fields were saved as `UNK` / `0000` / `1970-01-01`; a bad value mid-batch left a partial import.
- **Root cause:** Gemini output went straight to `add_deposit` with `.get(..., default)` and no validation.
- **Fix:** `validate_extracted_deposit` rejects incomplete records. `process_document_or_photo` shows a preview and stores `pending_import`, and nothing is saved until `confirm_import`. The temp file is gone (download straight to bytes). Tests: `tests/test_bot_helpers.py::test_validate_extracted_deposit_*`, `tests/test_telegram_bot.py::TestDocumentImportPreview`.
- **Prevention:** Never substitute defaults for missing financial data. AI-extracted records need validation plus user confirmation before they are written.
