# Inbox-to-Sheet Lead Capture Bot

`POST` a raw inquiry. The bot extracts structured lead data with OpenAI, scores intent, drafts
a reply, appends a row to Google Sheets (one row per email) and alerts Slack.

```
webhook -> validate -> duplicate? -> OpenAI -> re-check + append -> Slack / console
                          `-> 200 "duplicate" (no LLM call)
```

> **Model deadline:** OpenAI shuts down `gpt-4o-mini` on **14 January 2027**
> ([deprecations](https://developers.openai.com/api/docs/deprecations)). Before then, set
> `OPENAI_MODEL=gpt-6-luna` (the listed replacement), send a few real inquiries through it and
> compare the scores and replies. No code change is needed.

## Setup

1. **Google:** create a Google Cloud project, enable the **Google Sheets API**, create a
   service account and download a JSON key.
2. **Sheet:** create a spreadsheet and **share it with the service account's `client_email`
   as Editor**. The `Leads` tab and its header row are created on first use.
3. **Configure:** `cp .env.example .env` and fill it in. To put the key file on one line:
   ```bash
   python -c "import json,sys;print(json.dumps(json.load(open(sys.argv[1]))))" key.json
   ```
4. **Run** (Python 3.11+, [uv](https://docs.astral.sh/uv/)):
   ```bash
   uv sync
   uv run uvicorn app.main:app --port 8000 --workers 1
   ```

## Free demo

See [DEMO.md](DEMO.md) to run it at no cost with a Gemini free-tier key and a demo web page.

## Configuration

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `OPENAI_API_KEY` | yes | | OpenAI key |
| `GOOGLE_SHEETS_CREDENTIALS_JSON` | yes | | Service account key JSON |
| `SPREADSHEET_ID` | yes | | Target spreadsheet |
| `SLACK_WEBHOOK_URL` | no | blank | Blank prints alerts to the console |
| `WEBHOOK_SECRET` | no | blank | Requires the `X-Webhook-Secret` header when set |
| `OPENAI_MODEL` | no | `gpt-4o-mini` | Any model with structured outputs |
| `LLM_BASE_URL` | no | blank | OpenAI-compatible endpoint; blank means OpenAI |
| `DEMO_PAGE` | no | `false` | Serves a demo form at `/` |
| `WORKSHEET_NAME` | no | `Leads` | Tab name |
| `MAX_RETRIES` | no | `2` | 0 to 2 |
| `LOG_LEVEL` | no | `INFO` | Console alerts are logged at INFO |

## Test with curl

```bash
# Health
curl -s http://localhost:8000/health

# New lead (201). Add -H "X-Webhook-Secret: $WEBHOOK_SECRET" if you set one.
curl -i -X POST http://localhost:8000/webhooks/inbound-lead \
  -H "Content-Type: application/json" \
  -d '{
    "sender_name": "Priya Shah",
    "sender_email": "priya@acme.example",
    "subject": "AI support agent for our store",
    "raw_message": "Hi, I run Acme Retail. We need an AI agent to answer order queries before our January sale, ideally live in 2 weeks. Budget is around $5,000.",
    "source": "website_form"
  }'

# Run the same command again: 200 {"status":"duplicate", ...}

# Invalid email (422)
curl -i -X POST http://localhost:8000/webhooks/inbound-lead \
  -H "Content-Type: application/json" \
  -d '{"sender_name":"X","sender_email":"not-an-email","raw_message":"hi","source":"test"}'
```

Interactive API docs are at `http://localhost:8000/docs`.

## Responses

| Status | Meaning | Caller should |
|---|---|---|
| 201 | Lead saved. `notification` is `slack`, `console` or `failed` | done |
| 200 | Email already in the sheet; nothing written | done |
| 401 | Wrong or missing webhook secret | fix the header |
| 422 | Invalid payload (unknown fields are rejected) | fix the payload |
| 502 | Permanent upstream failure (bad key, sheet not shared, refusal) | check logs |
| 503 | Temporary upstream failure after retries | retry after `Retry-After` |

## Behaviour and limits

- **One process only.** The duplicate check is atomic inside one process. Sheets has no unique
  constraint, so with several workers or replicas two simultaneous requests can both write.
  To scale out, move the uniqueness check to a database or Redis lock.
- **One row per email, ever.** A returning customer's second inquiry is reported as
  `duplicate` and is not stored or alerted.
- **Failed Slack alerts are not queued.** The lead is saved, the alert is printed to the log
  and the response says `"notification": "failed"`.
- **Drafts are never sent.** `drafted_reply` is for a person to review. Inquiry text is
  untrusted and can try to steer the model.
- **Personal data.** The sheet and console alerts hold names, emails and messages. Restrict
  access to both.
- **Request time.** With retries, a slow upstream can hold a request for more than a minute.
  Set the sender's webhook timeout accordingly; redelivery is safe.
- **Retries.** `MAX_RETRIES` bounds the bot's own retries. `google-auth` also retries a failed
  connection while fetching its access token, inside each Sheets attempt.
- **Budgets** are stored as the number the sender stated, with no currency conversion.

## Development

```bash
uv run pytest
uv run ruff check .
```

The tests fake OpenAI, Google Sheets and Slack, so they need no keys or network.
