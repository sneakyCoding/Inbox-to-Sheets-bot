# Free demo

| Piece | Free option |
|---|---|
| AI model | Gemini API free tier, `gemini-3.1-flash-lite` |
| Storage | Google Sheets |
| Alerts | A free Slack workspace, or the console |
| Hosting | Your laptop (screen share), or a Render free web service for a link |

**Use made-up leads only.** Google uses free-tier content to improve its products.

## 1. Get the keys

1. Create a Gemini API key at https://aistudio.google.com. Do not enable billing.
2. Set up the Google service account and sheet (see README, "Setup").
3. Optional: add a Slack incoming webhook. A Slack alert arriving live is a good demo moment.

## 2. Run it on your laptop

```bash
cp .env.example .env
```

In `.env`:

```bash
OPENAI_API_KEY=your-gemini-key
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
OPENAI_MODEL=gemini-3.1-flash-lite
DEMO_PAGE=true
```

```bash
uv sync
uv run python -m scripts.check_model          # must print a JSON lead
uv run uvicorn app.main:app --port 8000
```

Open http://localhost:8000

## 3. Get a link to send (optional)

1. Push this folder to a GitHub repository. `.env` is ignored by git; keep it that way.
2. In Render choose **New > Blueprint** and pick the repository. `render.yaml` does the setup.
3. Enter the secret values when asked. **Set `WEBHOOK_SECRET`**: it is the demo password, and
   without it anyone with the link can write to your sheet.

A free Render service sleeps after 15 idle minutes and takes about a minute to wake, so open
the page a few minutes before a call.

## Two-minute script

1. Show the messy message and the empty sheet.
2. Click **Capture lead**. Point out budget, urgency, intent score and the draft reply.
3. Switch to the sheet, then Slack.
4. Click again with the same email: duplicate, nothing added.

## Limits

The free tier caps requests per minute and per day, and Google changes the caps. Check yours in
AI Studio. Over the cap, the page shows a 503.
