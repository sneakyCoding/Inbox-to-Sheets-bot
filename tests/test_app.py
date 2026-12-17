"""End-to-end tests. OpenAI, Google Sheets and Slack are faked; no network is used."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import gspread
import httpx
import pytest
import requests
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app import config, main
from app.services import sheets as sheets_module
from app.services.extractor import LeadExtractor
from app.services.notifier import Notifier

LEAD = {
    "sender_name": "Priya Shah",
    "sender_email": "Priya@Example.com",
    "subject": "Need a chatbot",
    "raw_message": '=IMPORTXML("http://evil.test") We need a support bot. Budget $5,000.',
    "source": "website",
}
OUTPUT = {
    "full_name": "Priya Shah",
    "company_name": None,
    "estimated_budget": 5000,
    "service_needed": "Support chatbot <!channel>",
    "urgency": "High",
    "intent_score": 85,
    "summary_sentences": ["Priya needs a support bot.", "The budget is $5,000."],
    "reply_sentences": ["Thank you.", "We can help.", "Could we talk this week?"],
}


def api_error(code: int) -> gspread.exceptions.APIError:
    response = requests.Response()
    response.status_code = code
    error = {"code": code, "message": "x", "status": "x"}
    response._content = json.dumps({"error": error}).encode()
    return gspread.exceptions.APIError(response)


class FakeWorksheet:
    def __init__(self):
        self.rows: list[list] = []
        self.failures: list[Exception] = []
        self.lose_response = False
        self.append_options: dict = {}

    def row_values(self, _):
        return self.rows[0] if self.rows else []

    def update(self, values, **_):
        self.rows[:1] = values

    def get(self, _):
        if self.failures:
            raise self.failures.pop(0)
        return [row[1:3] for row in self.rows]

    def append_row(self, row, **options):
        self.append_options = options
        self.rows.append(row)
        if self.lose_response:
            self.lose_response = False
            raise requests.Timeout()


class FakeAPIs:
    """Mock HTTP transport behaving like OpenAI and Slack."""

    def __init__(self):
        self.openai_requests: list[dict] = []
        self.openai_statuses: list[int] = []
        self.slack_posts: list[dict] = []
        self.slack_status = 200
        self.output = dict(OUTPUT)

    def openai(self, request):
        self.openai_requests.append(json.loads(request.content))
        code = self.openai_statuses.pop(0) if self.openai_statuses else 200
        if code != 200:
            return httpx.Response(code, json={"error": {}}, headers={"retry-after-ms": "1"})
        message = {"role": "assistant", "content": json.dumps(self.output)}
        return httpx.Response(200, json={
            "id": "c", "object": "chat.completion", "created": 0, "model": "gpt-4o-mini",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        })

    def slack(self, request):
        self.slack_posts.append(json.loads(request.content))
        return httpx.Response(self.slack_status)


@pytest.fixture
def env(monkeypatch):
    creds = {"client_email": "a@b.c", "private_key": "k", "token_uri": "https://x"}
    values = {
        "OPENAI_API_KEY": "sk-test",
        "GOOGLE_SHEETS_CREDENTIALS_JSON": json.dumps(creds),
        "SPREADSHEET_ID": "sheet",
        "SLACK_WEBHOOK_URL": "",
        "WEBHOOK_SECRET": "",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


@pytest.fixture
def harness(env):
    worksheet, apis = FakeWorksheet(), FakeAPIs()
    spreadsheet = type("S", (), {"worksheet": lambda self, _: worksheet})()
    client = type("C", (), {
        "set_timeout": lambda self, _: None,
        "open_by_key": lambda self, _: spreadsheet,
    })()
    env.setattr(sheets_module.gspread, "service_account_from_dict", lambda *a, **k: client)

    with TestClient(main.app) as http:
        state = main.app.state
        state.sheets._retry_delay = 0
        openai_client = AsyncOpenAI(
            api_key="sk-test",
            max_retries=2,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(apis.openai)),
        )
        state.extractor = LeadExtractor(openai_client, "gpt-4o-mini")

        def use_slack():
            state.notifier = Notifier(
                httpx.AsyncClient(transport=httpx.MockTransport(apis.slack)),
                "https://hooks.slack.test/secret", max_retries=2, retry_delay=0,
            )

        yield type("H", (), {
            "http": http, "sheet": worksheet, "apis": apis, "use_slack": staticmethod(use_slack),
        })


def post(harness, **overrides):
    return harness.http.post("/webhooks/inbound-lead", json={**LEAD, **overrides})


def test_health(harness):
    assert harness.http.get("/health").json()["status"] == "ok"


def test_creates_then_deduplicates_case_insensitively(harness):
    first = post(harness)
    assert first.status_code == 201
    assert first.json()["notification"] == "console"
    assert len(harness.sheet.rows) == 2
    assert harness.sheet.rows[1][2] == "priya@example.com"
    assert harness.sheet.append_options["value_input_option"] == "RAW"

    second = post(harness, sender_email="PRIYA@example.com")
    assert (second.status_code, second.json()["status"]) == (200, "duplicate")
    assert len(harness.sheet.rows) == 2
    assert len(harness.apis.openai_requests) == 1


def test_sends_strict_schema(harness):
    post(harness)
    schema = harness.apis.openai_requests[0]["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert set(schema["schema"]["required"]) == set(schema["schema"]["properties"])
    assert schema["schema"]["additionalProperties"] is False


def test_concurrent_duplicates_write_one_row(harness):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: post(harness).status_code, range(8)))
    assert sorted(codes) == [200] * 7 + [201]
    assert len(harness.sheet.rows) == 2


@pytest.mark.parametrize("bad", [
    {"sender_email": "nope"}, {"raw_message": "  "}, {"extra": "field"},
    {"raw_message": "x" * 20_001},
])
def test_rejects_invalid_payloads(harness, bad):
    assert post(harness, **bad).status_code == 422


def test_secret_enforced(harness):
    main.app.state.settings.webhook_secret = config.SecretStr("s3cret")
    assert post(harness).status_code == 401
    ok = harness.http.post(
        "/webhooks/inbound-lead", json=LEAD, headers={"X-Webhook-Secret": "s3cret"}
    )
    assert ok.status_code == 201


def test_openai_retries_twice_then_503(harness):
    harness.apis.openai_statuses = [500, 500, 500, 500]
    response = post(harness)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"
    assert len(harness.apis.openai_requests) == 3


def test_openai_auth_error_is_502_without_retry(harness):
    harness.apis.openai_statuses = [401]
    assert post(harness).status_code == 502
    assert len(harness.apis.openai_requests) == 1


def test_invalid_model_output_is_502(harness):
    harness.apis.output["intent_score"] = 400
    assert post(harness).status_code == 502


def test_sheets_transient_recovers(harness):
    harness.sheet.failures = [api_error(429), api_error(503)]
    assert post(harness).status_code == 201


def test_sheets_exhausted_is_503_and_permanent_is_502(harness):
    harness.sheet.failures = [api_error(503)] * 3
    assert post(harness).status_code == 503
    harness.sheet.failures = [api_error(400)]
    assert post(harness).status_code == 502


def test_lost_append_response_does_not_duplicate(harness):
    harness.use_slack()
    harness.sheet.lose_response = True
    response = post(harness)
    assert (response.status_code, response.json()["status"]) == (201, "created")
    assert len(harness.sheet.rows) == 2
    assert len(harness.apis.slack_posts) == 1


def test_wrong_headers_are_not_overwritten(harness):
    harness.sheet.rows = [["Name", "Phone"]]
    assert post(harness).status_code == 502
    assert harness.sheet.rows == [["Name", "Phone"]]


def test_slack_escapes_mentions(harness):
    harness.use_slack()
    assert post(harness).json()["notification"] == "slack"
    text = harness.apis.slack_posts[0]["text"]
    assert "<!channel>" not in text and "&lt;!channel&gt;" in text


def test_slack_failure_still_saves_lead(harness):
    harness.use_slack()
    harness.apis.slack_status = 500
    response = post(harness)
    assert (response.status_code, response.json()["notification"]) == (201, "failed")
    assert len(harness.apis.slack_posts) == 3
    assert len(harness.sheet.rows) == 2


def test_event_loop_not_blocked_by_sheets():
    import time

    from app.services.sheets import SheetsService

    async def scenario():
        service = SheetsService({}, "s", "Leads", timeout=1, max_retries=0)
        service._find = lambda _: time.sleep(0.2)
        task = asyncio.create_task(service.email_exists("a@b.co"))
        ticks = 0
        while not task.done():
            await asyncio.sleep(0.01)
            ticks += 1
        service.close()
        return ticks

    assert asyncio.run(scenario()) > 5


def test_demo_page_is_off_by_default(harness):
    assert harness.http.get("/").status_code == 404
    main.app.state.settings.demo_page = True
    assert "Lead Capture Bot" in harness.http.get("/").text


def test_base_url_blank_means_openai(env):
    env.setenv("LLM_BASE_URL", "  ")
    assert config.Settings().llm_base_url is None
