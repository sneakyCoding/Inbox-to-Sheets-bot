"""A small async retry helper with exponential backoff and jitter."""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")
logger = logging.getLogger(__name__)


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    is_transient: Callable[[Exception], bool],
    max_retries: int,
    label: str,
    base_delay: float = 1.0,
) -> T:
    """Run `operation`, retrying transient failures up to `max_retries` more times."""
    attempt = 0
    while True:
        try:
            return await operation()
        except Exception as exc:
            if attempt >= max_retries or not is_transient(exc):
                raise
            delay = base_delay * 2**attempt + random.uniform(0, base_delay / 4)
            attempt += 1
            # Log only the exception type: messages can contain URLs with secrets.
            logger.warning(
                "%s failed (%s); retry %d/%d in %.1fs",
                label, type(exc).__name__, attempt, max_retries, delay,
            )
            await asyncio.sleep(delay)
