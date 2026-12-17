"""Send one sample inquiry to the configured model. Writes nothing to Sheets or Slack.

Run: uv run python -m scripts.check_model
"""

import asyncio

from openai import AsyncOpenAI

from app.config import get_settings
from app.schemas import InboundLead
from app.services.extractor import ExtractionError, LeadExtractor


async def main() -> None:
    settings = get_settings()
    lead = InboundLead(
        sender_name="Priya Shah",
        sender_email="priya@acme.example",
        raw_message="We need an AI support agent within 2 weeks. Budget is around $5,000.",
        source="check",
    )
    async with AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        base_url=settings.llm_base_url,
        timeout=settings.openai_timeout_seconds,
    ) as client:
        try:
            result = await LeadExtractor(client, settings.openai_model).extract(lead)
        except ExtractionError as exc:
            raise SystemExit(f"FAILED: {exc} ({exc.__cause__})") from exc
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
