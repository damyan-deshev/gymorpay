from __future__ import annotations

import hmac
import json
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from app.bunq_client import BunqClient
from app.mobile_security import MobileSignatureError, canonical_signing_string, sha256_hex, verify_signature
from app.models import ValidationOutcome
from app.state_machine import StateMachine
from app.storage import SQLiteStore
from app.vlm_client import VLMClient

logger = logging.getLogger(__name__)


class GymOrPayService:
    def __init__(
        self,
        *,
        checkin_token: str,
        max_file_bytes: int,
        evidence_root: Path,
        store: SQLiteStore,
        state_machine: StateMachine,
        vlm_client: VLMClient,
        bunq_client: BunqClient,
    ) -> None:
        self.checkin_token = checkin_token
        self.max_file_bytes = max_file_bytes
        self.evidence_root = evidence_root
        self.store = store
        self.state_machine = state_machine
        self.vlm_client = vlm_client
        self.bunq_client = bunq_client

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

    def ensure_today(self) -> Dict[str, Any]:
        return self.state_machine.ensure_today()

    def get_today_state(self) -> Dict[str, Any]:
        return self.state_machine.get_today_state()

    def get_history(self, days: int = 14) -> list[Dict[str, Any]]:
        return self.store.list_recent_days(limit=days)

    def _save_evidence(self, image_bytes: bytes, filename: str) -> tuple[str, str]:
        now = self._now_utc()
        day = now.date().isoformat()
        folder = self.evidence_root / day
        folder.mkdir(parents=True, exist_ok=True)

        ext = ".jpg"
        lower = filename.lower()
        if lower.endswith(".png"):
            ext = ".png"
        elif lower.endswith(".webp"):
            ext = ".webp"

        sha = sha256_hex(image_bytes)
        rel = Path(day) / f"{now.strftime('%H%M%S')}_{sha[:12]}{ext}"
        full = self.evidence_root / rel
        full.write_bytes(image_bytes)
        return str(rel), sha

    def _process_checkin(self, *, image_bytes: bytes, filename: str, mime_type: str) -> Dict[str, Any]:
        if len(image_bytes) == 0:
            raise ValueError("empty file")
        if len(image_bytes) > self.max_file_bytes:
            raise ValueError("file too large")

        evidence_rel, image_sha = self._save_evidence(image_bytes, filename)
        outcome: ValidationOutcome = self.vlm_client.validate(image_bytes, mime_type)

        now = self._now_utc()
        checkin_result = self.state_machine.submit_checkin(
            now_utc=now,
            evidence_path=evidence_rel,
            image_sha256=image_sha,
            vlm_json=json.dumps(outcome.raw_response, ensure_ascii=True),
            holding_weight=outcome.holding_weight,
            gym_environment=outcome.gym_environment,
            screen_rephoto=outcome.screen_rephoto,
            vlm_accepted=outcome.accepted,
            reason=outcome.reason,
        )

        return {
            "accepted": checkin_result["accepted"],
            "reason": checkin_result["reason"],
            "event_id": checkin_result["event_id"],
            "state": checkin_result["state"],
            "vlm": {
                "holding_weight": outcome.holding_weight,
                "gym_environment": outcome.gym_environment,
                "screen_rephoto": outcome.screen_rephoto,
                "confidence": outcome.confidence,
                "reason": outcome.reason,
            },
        }

    def submit_checkin(self, *, image_bytes: bytes, filename: str, mime_type: str, checkin_token: str) -> Dict[str, Any]:
        if not hmac.compare_digest(checkin_token or "", self.checkin_token or ""):
            raise PermissionError("invalid checkin token")
        return self._process_checkin(image_bytes=image_bytes, filename=filename, mime_type=mime_type)

    def register_mobile_device(
        self,
        *,
        device_id: str,
        key_id: str,
        public_key_pem: str,
        pairing_token: str,
        expected_pairing_token: str,
    ) -> Dict[str, Any]:
        if not hmac.compare_digest(pairing_token or "", expected_pairing_token or ""):
            raise PermissionError("invalid pairing token")

        if not device_id.strip() or not key_id.strip() or "BEGIN PUBLIC KEY" not in public_key_pem:
            raise ValueError("invalid registration payload")

        row = self.store.upsert_registered_device(
            device_id=device_id.strip(),
            key_id=key_id.strip(),
            public_key_pem=public_key_pem.strip(),
        )
        return {
            "status": "REGISTERED",
            "device_id": row["device_id"],
            "key_id": row["key_id"],
        }

    def issue_mobile_challenge(
        self,
        *,
        device_id: str,
        key_id: str,
        ttl_seconds: int,
        max_timestamp_drift_seconds: int,
    ) -> Dict[str, Any]:
        dev = self.store.get_registered_device(device_id.strip())
        if not dev or dev["status"] != "ACTIVE" or dev["key_id"] != key_id.strip():
            raise PermissionError("device not registered")

        now = self._now_utc()
        expires = now + timedelta(seconds=max(1, ttl_seconds))

        challenge_id = f"ch_{uuid.uuid4().hex}"
        nonce = secrets.token_urlsafe(24)
        self.store.create_challenge(
            challenge_id=challenge_id,
            device_id=device_id.strip(),
            key_id=key_id.strip(),
            nonce=nonce,
            issued_utc=now.isoformat(),
            expires_utc=expires.isoformat(),
        )

        return {
            "challenge_id": challenge_id,
            "nonce": nonce,
            "issued_at_unix_ms": int(now.timestamp() * 1000),
            "expires_at_unix_ms": int(expires.timestamp() * 1000),
            "server_time_unix_ms": int(now.timestamp() * 1000),
            "max_timestamp_drift_sec": int(max(1, max_timestamp_drift_seconds)),
        }

    def _load_submission_cache(self, submission_id: str) -> Optional[tuple[int, Dict[str, Any]]]:
        row = self.store.get_submission(submission_id)
        if not row:
            return None
        try:
            payload = json.loads(row["response_json"])
        except Exception:
            payload = {"error": "CORRUPT_SUBMISSION_CACHE"}
        return int(row["http_status"]), payload

    def _store_submission_cache(
        self,
        *,
        submission_id: str,
        device_id: str,
        challenge_id: str,
        http_status: int,
        payload: Dict[str, Any],
    ) -> None:
        try:
            self.store.save_submission_response(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=http_status,
                response_json=json.dumps(payload, ensure_ascii=True),
                received_utc=self._now_utc().isoformat(),
            )
        except Exception:
            # Cache persistence should not replace the primary API result.
            pass

    @staticmethod
    def _error(code: str, detail: str) -> Dict[str, Any]:
        return {"accepted": False, "error": code, "detail": detail}

    @staticmethod
    def _log_mobile_submission(
        *,
        submission_id: str,
        device_id: str,
        challenge_id: str,
        http_status: int,
        accepted: Optional[bool],
        reason: Optional[str],
        error: Optional[str],
        vlm_reason: Optional[str],
    ) -> None:
        logger.info(
            "mobile_submit submission_id=%s device_id=%s challenge_id=%s status=%s accepted=%s reason=%s error=%s vlm=%s",
            submission_id,
            device_id,
            challenge_id,
            http_status,
            accepted,
            reason,
            error,
            vlm_reason,
        )

    def submit_mobile_signed_checkin(
        self,
        *,
        metadata: Dict[str, Any],
        signature_b64url: str,
        image_bytes: bytes,
        filename: str,
        mime_type: str,
        max_timestamp_drift_seconds: int,
    ) -> tuple[int, Dict[str, Any]]:
        try:
            submission_id = str(metadata.get("submission_id", "")).strip()
            device_id = str(metadata.get("device_id", "")).strip()
            key_id = str(metadata.get("key_id", "")).strip()
            challenge_id = str(metadata.get("challenge_id", "")).strip()
            nonce = str(metadata.get("nonce", "")).strip()
        except Exception:
            payload = self._error("BAD_METADATA", "invalid metadata")
            self._log_mobile_submission(
                submission_id="unknown",
                device_id="unknown",
                challenge_id="unknown",
                http_status=400,
                accepted=False,
                reason=None,
                error=payload["error"],
                vlm_reason=None,
            )
            return 400, payload

        if not submission_id:
            payload = self._error("BAD_METADATA", "missing submission_id")
            self._log_mobile_submission(
                submission_id="missing",
                device_id=device_id or "unknown",
                challenge_id=challenge_id or "unknown",
                http_status=400,
                accepted=False,
                reason=None,
                error=payload["error"],
                vlm_reason=None,
            )
            return 400, payload

        def _final(status: int, payload: Dict[str, Any]) -> tuple[int, Dict[str, Any]]:
            accepted = payload.get("accepted") if isinstance(payload, dict) else None
            reason = payload.get("reason") if isinstance(payload, dict) else None
            error = payload.get("error") if isinstance(payload, dict) else None
            vlm_reason = None
            if isinstance(payload, dict):
                vlm = payload.get("vlm")
                if isinstance(vlm, dict):
                    vlm_reason = vlm.get("reason")
            self._log_mobile_submission(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=status,
                accepted=bool(accepted) if accepted is not None else None,
                reason=str(reason) if reason is not None else None,
                error=str(error) if error is not None else None,
                vlm_reason=str(vlm_reason) if vlm_reason is not None else None,
            )
            return status, payload

        cached = self._load_submission_cache(submission_id)
        if cached:
            status, payload = cached
            return _final(status, payload)

        if len(image_bytes) == 0:
            payload = self._error("EMPTY_IMAGE", "image payload is empty")
            return _final(400, payload)
        if len(image_bytes) > self.max_file_bytes:
            payload = self._error("FILE_TOO_LARGE", "image exceeds max size")
            return _final(413, payload)

        dev = self.store.get_registered_device(device_id)
        if not dev or dev["status"] != "ACTIVE" or dev["key_id"] != key_id:
            payload = self._error("UNAUTHORIZED_DEVICE", "device/key is not registered")
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=401,
                payload=payload,
            )
            return _final(401, payload)

        image_sha = sha256_hex(image_bytes)
        if image_sha != str(metadata.get("image_sha256", "")).lower().strip():
            payload = self._error("HASH_MISMATCH", "image hash does not match metadata")
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=422,
                payload=payload,
            )
            return _final(422, payload)

        try:
            canonical = canonical_signing_string(metadata)
            verify_signature(str(dev["public_key_pem"]), canonical, signature_b64url)
        except MobileSignatureError as exc:
            payload = self._error("BAD_SIGNATURE", str(exc))
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=401,
                payload=payload,
            )
            return _final(401, payload)

        try:
            captured_at_unix_ms = int(metadata.get("captured_at_unix_ms"))
        except Exception:
            payload = self._error("BAD_METADATA", "captured_at_unix_ms must be integer")
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=400,
                payload=payload,
            )
            return _final(400, payload)

        now = self._now_utc()
        drift = abs(int(now.timestamp() * 1000) - captured_at_unix_ms)
        if drift > max(1, max_timestamp_drift_seconds) * 1000:
            payload = self._error("TIMESTAMP_DRIFT_EXCEEDED", "capture timestamp drift exceeds policy")
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=422,
                payload=payload,
            )
            return _final(422, payload)

        challenge_status = self.store.consume_challenge(
            challenge_id=challenge_id,
            device_id=device_id,
            key_id=key_id,
            nonce=nonce,
            now_utc=now.isoformat(),
        )
        if challenge_status != "OK":
            code_map = {
                "CHALLENGE_INVALID": (401, "CHALLENGE_INVALID"),
                "CHALLENGE_ALREADY_USED": (409, "CHALLENGE_ALREADY_USED"),
                "CHALLENGE_EXPIRED": (408, "CHALLENGE_EXPIRED"),
            }
            http_status, err = code_map.get(challenge_status, (401, "CHALLENGE_INVALID"))
            payload = self._error(err, challenge_status)
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=http_status,
                payload=payload,
            )
            return _final(http_status, payload)

        try:
            result = self._process_checkin(image_bytes=image_bytes, filename=filename, mime_type=mime_type)
        except ValueError as exc:
            payload = self._error("BAD_IMAGE", str(exc))
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=400,
                payload=payload,
            )
            return _final(400, payload)
        except Exception as exc:
            payload = self._error("CHECKIN_FAILED", type(exc).__name__)
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=500,
                payload=payload,
            )
            return _final(500, payload)

        if result.get("accepted"):
            self._store_submission_cache(
                submission_id=submission_id,
                device_id=device_id,
                challenge_id=challenge_id,
                http_status=200,
                payload=result,
            )
            return _final(200, result)

        result["error"] = "VLM_REJECTED"
        self._store_submission_cache(
            submission_id=submission_id,
            device_id=device_id,
            challenge_id=challenge_id,
            http_status=422,
            payload=result,
        )
        return _final(422, result)

    def enforce_once(self) -> Dict[str, Any]:
        now = self._now_utc()
        self.ensure_today()
        failed_days = self.state_machine.enforce_deadlines(now)

        penalty_results = []
        queue = self.store.list_penalty_queue()
        for row in queue:
            day = row["day"]
            penalty_results.append(self.execute_penalty_for_day(day))

        return {
            "failed_days": failed_days,
            "penalties": penalty_results,
        }

    def execute_penalty_for_day(self, day: str) -> Dict[str, Any]:
        row = self.store.mark_penalty_inflight(day)
        if not row:
            return {"day": day, "status": "SKIPPED"}

        reference = row["penalty_reference"]

        try:
            existing = self.bunq_client.find_payment_by_reference(reference)
            payment_id = existing or self.bunq_client.create_penalty_payment(day=day, reference=reference)
            self.store.confirm_penalty(day, payment_id)
            return {"day": day, "status": "CONFIRMED", "payment_id": payment_id}
        except Exception as exc:
            self.store.fail_penalty(day, str(exc))
            return {"day": day, "status": "FAILED", "error": str(exc)}
