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

## Reminders fired at the wrong hour and could be lost

- **Symptom:** The "09:00" reminder fired at 17:00 MYT. Deposits were only announced on exactly day 0, 3 or 7, so container downtime or an overdue deposit meant no reminder at all.
- **Root cause:** The image had no `TZ`/tzdata, so it ran on UTC. Matching used exact date equality, and nothing ran at startup.
- **Fix:** The Dockerfile installs `tzdata`, compose sets `TZ` (default `Asia/Kuala_Lumpur`). `main.check_maturing_deposits` sends one digest of every ACTIVE deposit with `maturity_date <= today + REMINDER_WINDOW_DAYS` (overdue included) via `DynamoDBHandler.get_active_deposits_maturing_by`, and also runs once at startup. Tests: `tests/test_main.py`, `tests/test_notifier.py::TestBuildDigest`.
- **Prevention:** Time-based jobs need an explicit timezone. Reminder queries use ranges (`<=`), never exact-date matches, so missed runs catch up.

## One failed check silently killed all future reminders

- **Symptom:** After a DynamoDB or Telegram error, no more reminders were sent while the container stayed "up".
- **Root cause:** An exception in the job propagated out of `schedule.run_pending()` and ended `main.py`. `run.sh` started it in the background with no supervision.
- **Fix:** `main.safe_check_maturing_deposits` catches and logs. `run.sh` was replaced by separate compose services (`dashboard`, `bot`, `scheduler`), each with `restart: unless-stopped`. Test: `tests/test_main.py::test_safe_check_swallows_exceptions`.
- **Prevention:** Scheduled jobs catch, log and continue. One container runs one process, so Docker can see and restart crashes.

## Telegram alerts failed on special characters and HTTP 200 was trusted

- **Symptom:** An alert could fail with "can't parse entities", and an `ok: false` response was not detected.
- **Root cause:** Values were sent unescaped with `parse_mode=Markdown`, and only the HTTP status was checked.
- **Fix:** `notifier.build_digest` uses HTML with `html.escape` on every field. `send_telegram_alert` checks the `ok` field in the response body and sets a timeout. Tests: `tests/test_notifier.py`.
- **Prevention:** Escape all interpolated values for the chosen parse mode, and validate the API's response body, not just the status code.

## Bot froze while Gemini or DynamoDB was working

- **Symptom:** The bot stopped responding to every message, including buttons and `/cancel`, while one photo or text command was being processed.
- **Root cause:** The sync `model.generate_content` and boto3 calls ran directly inside async handlers and blocked the event loop.
- **Fix:** `telegram_bot.run_blocking` (`asyncio.to_thread`) wraps every DB and Gemini call in handlers. Tests: `tests/test_telegram_bot.py::TestEventLoopNotBlocked`.
- **Prevention:** Never call blocking I/O directly in an `async def` handler. Wrap it in `run_blocking`.

## Telegram Markdown broke on account tails and AI text

- **Symptom:** Messages failed with "can't parse entities". Cards contain `****1234`, and Gemini's replies can contain `_` / `*`.
- **Root cause:** Legacy `parse_mode="Markdown"` was used with unescaped dynamic content.
- **Fix:** All bot messages use `parse_mode="HTML"`. `format_deposit_card` and Gemini's `message` are `html.escape`d. Tests: `test_no_markdown_parse_mode_left`, `test_format_deposit_card_escapes_html`.
- **Prevention:** HTML parse mode only. Escape every interpolated value. Never reintroduce `"Markdown"`, which the regression test greps for.

## Active deposit list silently truncated

- **Symptom:** With enough data, `/list` and the dashboard could miss deposits.
- **Root cause:** `get_all_active_deposits` used a full-table `scan` and ignored `LastEvaluatedKey` (1 MB page limit).
- **Fix:** `DynamoDBHandler._query_all` queries `MaturityDateIndex` for `status=ACTIVE` and follows pagination. It is shared with `get_active_deposits_maturing_by`. Test: `tests/test_db.py::test_get_all_active_deposits_queries_index_with_pagination`.
- **Prevention:** Every DynamoDB query or scan goes through `_query_all`, never a bare single call.
