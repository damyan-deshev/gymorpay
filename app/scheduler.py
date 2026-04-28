from __future__ import annotations

import asyncio
import logging

from app.services import GymOrPayService

logger = logging.getLogger(__name__)


async def scheduler_loop(service: GymOrPayService, poll_seconds: int) -> None:
    while True:
        try:
            result = service.enforce_once()
            if result.get("failed_days") or any(p.get("status") == "FAILED" for p in result.get("penalties", [])):
                logger.warning("Enforcement tick result: %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduler tick failed")
        await asyncio.sleep(max(1, poll_seconds))
