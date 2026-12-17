"""Async-safe Google Sheets appender with duplicate-email protection.

gspread is synchronous and its HTTP session is not thread-safe, so every call runs on one
dedicated worker thread. The duplicate check and the append happen in a single job on that
thread, so two requests in the same process can never interleave between them.
"""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

import gspread
import requests
from google.auth.exceptions import TransportError

from app.retry import retry_async
from app.schemas import LeadRecord

T = TypeVar("T")
logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
# lead_id and sender_email must stay in columns B and C: the duplicate check reads B:C.
HEADERS = [
    "received_at", "lead_id", "sender_email", "sender_name", "full_name", "company_name",
    "estimated_budget", "service_needed", "urgency", "intent_score", "summary",
    "drafted_reply", "subject", "raw_message", "source",
]
TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}


class SheetsError(Exception):
    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, gspread.exceptions.APIError):
        return exc.response.status_code in TRANSIENT_STATUSES
    return isinstance(exc, (requests.ConnectionError, requests.Timeout, TransportError))


def _to_row(record: LeadRecord) -> list[Any]:
    lead, ext = record.inbound, record.extraction
    return [
        record.received_at.isoformat(timespec="seconds"),
        record.lead_id,
        lead.email_key,
        lead.sender_name,
        ext.full_name,
        ext.company_name or "",
        "" if ext.estimated_budget is None else ext.estimated_budget,
        ext.service_needed,
        ext.urgency.value,
        ext.intent_score,
        ext.summary,
        ext.drafted_reply,
        lead.subject,
        lead.raw_message,
        lead.source,
    ]


class SheetsService:
    def __init__(
        self,
        credentials: dict[str, Any],
        spreadsheet_id: str,
        worksheet_name: str,
        *,
        timeout: float,
        max_retries: int,
        retry_delay: float = 1.0,
    ) -> None:
        self._credentials = credentials
        self._spreadsheet_id = spreadsheet_id
        self._worksheet_name = worksheet_name
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._worksheet: gspread.Worksheet | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sheets")

    async def email_exists(self, email: str) -> bool:
        return await self._run(lambda: self._find(email) is not None, "Sheets lookup")

    async def append_if_absent(self, record: LeadRecord) -> bool:
        """Append the lead. Returns False if its email is already in the sheet.

        Safe to retry: if an earlier attempt wrote the row but the response was lost, the
        matching lead_id shows the row is ours and it is reported as appended.
        """

        def job() -> bool:
            existing_id = self._find(record.inbound.email_key)
            if existing_id is not None:
                return existing_id == record.lead_id
            # RAW stores text literally, so "=IMPORTXML(...)" in a message never executes.
            self._get_worksheet().append_row(
                _to_row(record), value_input_option="RAW", table_range="A1"
            )
            return True

        return await self._run(job, "Sheets append")

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)

    async def _run(self, job: Callable[[], T], label: str) -> T:
        loop = asyncio.get_running_loop()
        try:
            return await retry_async(
                lambda: loop.run_in_executor(self._executor, job),
                is_transient=_is_transient,
                max_retries=self._max_retries,
                label=label,
                base_delay=self._retry_delay,
            )
        except SheetsError:
            raise
        except Exception as exc:
            logger.error("%s failed: %s", label, type(exc).__name__)
            raise SheetsError(f"{label} failed", transient=_is_transient(exc)) from exc

    def _find(self, email: str) -> str | None:
        """Return the lead_id of the row holding this email, or None."""
        wanted = email.strip().lower()
        for row in self._get_worksheet().get("B:C"):
            if len(row) > 1 and str(row[1]).strip().lower() == wanted:
                return str(row[0])
        return None

    def _get_worksheet(self) -> gspread.Worksheet:
        """Connect lazily, then make sure the tab and header row exist."""
        if self._worksheet is not None:
            return self._worksheet

        client = gspread.service_account_from_dict(self._credentials, scopes=SCOPES)
        client.set_timeout(self._timeout)
        spreadsheet = client.open_by_key(self._spreadsheet_id)
        try:
            worksheet = spreadsheet.worksheet(self._worksheet_name)
        except gspread.WorksheetNotFound:
            worksheet = spreadsheet.add_worksheet(
                title=self._worksheet_name, rows=1000, cols=len(HEADERS)
            )

        header = worksheet.row_values(1)
        if not header:
            worksheet.update(values=[HEADERS], range_name="A1", value_input_option="RAW")
        elif header[: len(HEADERS)] != HEADERS:
            raise SheetsError(
                f"Worksheet '{self._worksheet_name}' has unexpected headers; "
                "use an empty tab or set WORKSHEET_NAME"
            )
        self._worksheet = worksheet
        return worksheet
