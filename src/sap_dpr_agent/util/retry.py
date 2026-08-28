"""A small retry helper used for the flaky boundaries: COM and the network."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")
log = logging.getLogger(__name__)


def retry(
    func: Callable[[], T],
    *,
    attempts: int = 3,
    delay: float = 2.0,
    backoff: float = 2.0,
    exceptions: tuple[type[BaseException], ...] = (Exception,),
    description: str = "operation",
    sleeper: Callable[[float], None] = time.sleep,
) -> T:
    """Call ``func`` up to ``attempts`` times with exponential backoff."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    wait = delay
    last: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            return func()
        except exceptions as exc:
            last = exc
            if attempt == attempts:
                break
            log.warning(
                "%s failed (attempt %d/%d): %s -- retrying in %.1fs",
                description,
                attempt,
                attempts,
                exc,
                wait,
            )
            sleeper(wait)
            wait *= backoff
    assert last is not None
    raise last
