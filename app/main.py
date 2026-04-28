from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.bunq_client import BunqClient, BunqConfig
from app.config import get_settings
from app.process_lock import ProcessLock, ProcessLockError
from app.rate_limiter import SlidingWindowRateLimiter
from app.scheduler import scheduler_loop
from app.services import GymOrPayService
from app.state_machine import StateMachine
from app.storage import SQLiteStore
from app.vlm_client import VLMClient


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


def _build_service() -> GymOrPayService:
    settings = get_settings()

    settings.database_file.parent.mkdir(parents=True, exist_ok=True)
    settings.evidence_path.mkdir(parents=True, exist_ok=True)

    store = SQLiteStore(str(settings.database_file))
    store.init_db()

    state_machine = StateMachine(
        store=store,
        timezone_name=settings.app_timezone,
        deadline_local_time=settings.deadline_local_time,
    )

    vlm_client = VLMClient(
        api_base_url=settings.vlm_api_base_url,
        api_key=settings.vlm_api_key,
        model=settings.vlm_model,
        timeout_seconds=settings.vlm_timeout_seconds,
        disabled=settings.vlm_disabled,
    )

    bunq_client = BunqClient(
        BunqConfig(
            enabled=settings.bunq_enabled,
            api_base_url=settings.bunq_api_base_url,
            api_key=settings.bunq_api_key,
            private_key_file=settings.bunq_private_key_file,
            public_key_file=settings.bunq_public_key_file,
            device_description=settings.bunq_device_description,
            permitted_ip=settings.bunq_permitted_ip,
            user_id=settings.bunq_user_id,
            monetary_account_id=settings.bunq_monetary_account_id,
            penalty_amount_eur=settings.penalty_amount_eur,
            counterparty_iban=settings.penalty_counterparty_iban,
            counterparty_name=settings.penalty_counterparty_name,
            description_prefix=settings.penalty_description_prefix,
            timeout_seconds=settings.request_timeout_seconds,
        )
    )

    return GymOrPayService(
        checkin_token=settings.checkin_token,
        max_file_bytes=settings.checkin_max_file_mb * 1024 * 1024,
        evidence_root=settings.evidence_path,
        store=store,
        state_machine=state_machine,
        vlm_client=vlm_client,
        bunq_client=bunq_client,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    process_lock: Optional[ProcessLock] = None
    if settings.single_process_enforce:
        process_lock = ProcessLock(settings.process_lock_file)
        try:
            process_lock.acquire()
        except ProcessLockError as exc:
            logger.error("single-process lock failed: %s", exc)
            raise RuntimeError("SINGLE_PROCESS_ENFORCE active and another process holds the lock") from exc

    service = _build_service()
    app.state.service = service
    app.state.rate_limiter = SlidingWindowRateLimiter()
    app.state.process_lock = process_lock

    service.enforce_once()
    poll_seconds = settings.scheduler_poll_seconds
    task = asyncio.create_task(scheduler_loop(service, poll_seconds))
    app.state.scheduler_task = task

    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        service.bunq_client.close()
        if process_lock is not None:
            process_lock.release()


class MobileDeviceRegisterRequest(BaseModel):
    device_id: str = Field(min_length=8, max_length=128)
    key_id: str = Field(min_length=1, max_length=128)
    public_key_pem: str = Field(min_length=64, max_length=10000)
    pairing_token: str = Field(min_length=4, max_length=256)


class MobileChallengeRequest(BaseModel):
    device_id: str = Field(min_length=8, max_length=128)
    key_id: str = Field(min_length=1, max_length=128)
    app_version: Optional[str] = None


app = FastAPI(title="GymOrPay", lifespan=lifespan)


@app.middleware("http")
async def enforce_https(request: Request, call_next):
    settings = get_settings()
    if settings.require_https:
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        scheme = forwarded_proto or request.url.scheme
        if scheme != "https":
            return JSONResponse(
                status_code=426,
                content={"detail": "HTTPS required"},
            )
    return await call_next(request)


def _rate_limit_or_429(request: Request, *, key: str, limit: int, window_seconds: int, code: str):
    limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
    allowed, retry_after = limiter.allow(key=key, limit=limit, window_seconds=window_seconds)
    if allowed:
        return
    raise HTTPException(
        status_code=429,
        detail=code,
        headers={"Retry-After": str(retry_after)},
    )


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/api/state/today")
def api_state_today(request: Request) -> dict:
    service: GymOrPayService = request.app.state.service
    return service.get_today_state()


@app.get("/api/state/history")
def api_state_history(request: Request, days: int = 14) -> list[dict]:
    service: GymOrPayService = request.app.state.service
    return service.get_history(days=days)


@app.post("/api/v1/mobile/device/register")
def mobile_device_register(request: Request, payload: MobileDeviceRegisterRequest):
    service: GymOrPayService = request.app.state.service
    settings = get_settings()

    try:
        return service.register_mobile_device(
            device_id=payload.device_id,
            key_id=payload.key_id,
            public_key_pem=payload.public_key_pem,
            pairing_token=payload.pairing_token,
            expected_pairing_token=settings.mobile_pairing_token,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/mobile/checkin/challenge")
def mobile_checkin_challenge(request: Request, payload: MobileChallengeRequest):
    service: GymOrPayService = request.app.state.service
    settings = get_settings()

    source_ip = request.client.host if request.client else "unknown"
    _rate_limit_or_429(
        request,
        key=f"challenge:{source_ip}:{payload.device_id}",
        limit=settings.mobile_challenge_rate_limit_count,
        window_seconds=settings.mobile_challenge_rate_limit_window_seconds,
        code="RATE_LIMITED_CHALLENGE",
    )

    try:
        return service.issue_mobile_challenge(
            device_id=payload.device_id,
            key_id=payload.key_id,
            ttl_seconds=settings.mobile_challenge_ttl_seconds,
            max_timestamp_drift_seconds=settings.mobile_max_timestamp_drift_seconds,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.post("/api/v1/mobile/checkin/submit")
async def mobile_checkin_submit(
    request: Request,
    metadata: str = Form(...),
    signature: str = Form(...),
    image: UploadFile = File(...),
):
    service: GymOrPayService = request.app.state.service
    settings = get_settings()

    source_ip = request.client.host if request.client else "unknown"
    _rate_limit_or_429(
        request,
        key=f"submit:{source_ip}",
        limit=settings.mobile_submit_rate_limit_count,
        window_seconds=settings.mobile_submit_rate_limit_window_seconds,
        code="RATE_LIMITED_SUBMIT",
    )

    try:
        metadata_obj = json.loads(metadata)
        if not isinstance(metadata_obj, dict):
            raise ValueError("metadata must be an object")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"bad metadata json: {type(exc).__name__}") from exc

    device_for_limit = str(metadata_obj.get("device_id", "unknown"))
    _rate_limit_or_429(
        request,
        key=f"submit_device:{source_ip}:{device_for_limit}",
        limit=settings.mobile_submit_rate_limit_count,
        window_seconds=settings.mobile_submit_rate_limit_window_seconds,
        code="RATE_LIMITED_SUBMIT",
    )

    image_bytes = await image.read()
    status_code, payload = service.submit_mobile_signed_checkin(
        metadata=metadata_obj,
        signature_b64url=signature,
        image_bytes=image_bytes,
        filename=image.filename or "capture.jpg",
        mime_type=image.content_type or "image/jpeg",
        max_timestamp_drift_seconds=settings.mobile_max_timestamp_drift_seconds,
    )
    return JSONResponse(status_code=status_code, content=payload)
