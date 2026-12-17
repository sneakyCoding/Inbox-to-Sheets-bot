"""Slack webhook notification with a console fallback."""

import logging
from typing import Literal

import httpx

from app.retry import retry_async
from app.schemas import LeadRecord, Urgency

logger = logging.getLogger("lead_alerts")

NotificationResult = Literal["slack", "console", "failed"]
ICONS = {Urgency.HIGH: "🔴", Urgency.MEDIUM: "🟡", Urgency.LOW: "🟢"}


def _escape(text: str) -> str:
    """Stop lead-controlled text from creating mentions such as <!channel> or disguised links."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_alert(record: LeadRecord) -> str:
    lead, ext = record.inbound, record.extraction
    budget = "not stated" if ext.estimated_budget is None else f"{ext.estimated_budget:,.0f}"
    return "\n".join(
        [
            f"{ICONS[ext.urgency]} New lead: {ext.full_name} ({ext.company_name or 'no company'})",
            f"Email: {lead.email_key} | Source: {lead.source}",
            f"Service: {ext.service_needed}",
            f"Budget: {budget} | Urgency: {ext.urgency.value} | Intent: {ext.intent_score}/100",
            f"Summary: {ext.summary}",
            f"Draft reply (review before sending): {ext.drafted_reply}",
        ]
    )


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    # Only errors raised before the request was sent: retrying a read timeout could
    # post the same alert twice.
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


class Notifier:
    def __init__(
        self,
        client: httpx.AsyncClient,
        webhook_url: str | None,
        *,
        max_retries: int,
        retry_delay: float = 1.0,
    ) -> None:
        self._client = client
        self._webhook_url = webhook_url
        self._max_retries = max_retries
        self._retry_delay = retry_delay

    async def notify(self, record: LeadRecord) -> NotificationResult:
        """Never raises: the lead is already saved, so an alert failure must not fail it."""
        alert = format_alert(record)
        url = self._webhook_url
        if url is None:
            logger.info("\n%s", alert)
            return "console"

        async def send() -> None:
            response = await self._client.post(url, json={"text": _escape(alert)})
            response.raise_for_status()

        try:
            await retry_async(
                send,
                is_transient=_is_transient,
                max_retries=self._max_retries,
                label="Slack notification",
                base_delay=self._retry_delay,
            )
            return "slack"
        except Exception as exc:
            logger.error(
                "Slack delivery failed (%s). Alert follows:\n%s", type(exc).__name__, alert
            )
            return "failed"
