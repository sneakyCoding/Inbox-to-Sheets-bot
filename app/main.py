"""FastAPI entry point."""

import asyncio
import logging
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from weakref import WeakValueDictionary

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from openai import AsyncOpenAI

from app.config import Settings, get_settings
from app.schemas import HealthResponse, InboundLead, LeadRecord, LeadResponse
from app.services.extractor import ExtractionError, LeadExtractor
from app.services.notifier import Notifier
from app.services.sheets import SheetsError, SheetsService

logger = logging.getLogger(__name__)
DEMO_HTML = Path(__file__).parent / "static" / "demo.html"


def configure_logging(level: str) -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger().setLevel(level.upper())
    # httpx logs full request URLs at INFO, which would leak the Slack webhook secret.
    logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.webhook_secret is None:
        logger.warning("WEBHOOK_SECRET is blank: the webhook accepts unauthenticated requests")

    openai_client = AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        base_url=settings.llm_base_url,
        timeout=settings.openai_timeout_seconds,
        max_retries=settings.max_retries,
    )
    http_client = httpx.AsyncClient(timeout=settings.slack_timeout_seconds)
    sheets = SheetsService(
        settings.google_credentials,
        settings.spreadsheet_id,
        settings.worksheet_name,
        timeout=settings.sheets_timeout_seconds,
        max_retries=settings.max_retries,
    )
    slack_url = settings.slack_webhook_url
    app.state.settings = settings
    app.state.extractor = LeadExtractor(openai_client, settings.openai_model)
    app.state.sheets = sheets
    app.state.notifier = Notifier(
        http_client,
        slack_url.get_secret_value() if slack_url else None,
        max_retries=settings.max_retries,
    )
    # One lock per email, discarded automatically once no request is using it.
    app.state.email_locks = WeakValueDictionary()
    try:
        yield
    finally:
        sheets.close()
        await http_client.aclose()
        await openai_client.close()


app = FastAPI(title="Inbox-to-Sheet Lead Capture Bot", version="1.0.0", lifespan=lifespan)


def verify_secret(
    request: Request, x_webhook_secret: Annotated[str | None, Header()] = None
) -> None:
    settings: Settings = request.app.state.settings
    expected = settings.webhook_secret
    if expected is None:
        return
    provided = (x_webhook_secret or "").encode()
    if not secrets.compare_digest(provided, expected.get_secret_value().encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing webhook secret")


def _upstream_error(exc: ExtractionError | SheetsError) -> JSONResponse:
    if exc.transient:
        return JSONResponse(
            {"detail": str(exc)},
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={"Retry-After": "30"},
        )
    return JSONResponse({"detail": str(exc)}, status_code=status.HTTP_502_BAD_GATEWAY)


@app.exception_handler(ExtractionError)
async def extraction_error_handler(_: Request, exc: ExtractionError) -> JSONResponse:
    return _upstream_error(exc)


@app.exception_handler(SheetsError)
async def sheets_error_handler(_: Request, exc: SheetsError) -> JSONResponse:
    return _upstream_error(exc)


@app.get("/", include_in_schema=False)
async def demo_page(request: Request) -> FileResponse:
    """A form for showing the bot to people. Off unless DEMO_PAGE=true."""
    if not request.app.state.settings.demo_page:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return FileResponse(DEMO_HTML)


@app.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    """Liveness check. Deliberately calls no external service."""
    settings: Settings = request.app.state.settings
    return HealthResponse(
        model=settings.openai_model,
        slack_enabled=settings.slack_webhook_url is not None,
        auth_enabled=settings.webhook_secret is not None,
    )


@app.post(
    "/webhooks/inbound-lead",
    response_model=LeadResponse,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Duplicate email; nothing written"}},
    dependencies=[Depends(verify_secret)],
)
async def inbound_lead(lead: InboundLead, request: Request, response: Response) -> LeadResponse:
    state = request.app.state
    email = lead.email_key

    def duplicate() -> LeadResponse:
        response.status_code = status.HTTP_200_OK
        return LeadResponse(status="duplicate", sender_email=email)

    # Serialise same-email requests so a double delivery does not pay for two LLM calls.
    lock = state.email_locks.setdefault(email, asyncio.Lock())
    async with lock:
        if await state.sheets.email_exists(email):
            return duplicate()

        record = LeadRecord(
            lead_id=uuid.uuid4().hex,
            received_at=datetime.now(UTC),
            inbound=lead,
            extraction=await state.extractor.extract(lead),
        )
        if not await state.sheets.append_if_absent(record):
            return duplicate()

        notification = await state.notifier.notify(record)

    return LeadResponse(
        status="created",
        sender_email=email,
        lead_id=record.lead_id,
        lead=record.extraction,
        notification=notification,
    )
