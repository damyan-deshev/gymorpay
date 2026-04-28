from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.mobile_security import canonical_signing_string, sha256_hex
from app.models import ValidationOutcome
from app.services import GymOrPayService
from app.state_machine import StateMachine
from app.storage import SQLiteStore


class AcceptVLM:
    def validate(self, image_bytes: bytes, mime_type: str) -> ValidationOutcome:
        return ValidationOutcome(
            holding_weight=True,
            gym_environment=True,
            screen_rephoto=False,
            confidence=0.99,
            reason="VALID_CHECKIN",
            raw_response={"ok": True},
        )


class FakeBunq:
    def close(self) -> None:
        return None

    def find_payment_by_reference(self, reference: str):
        return None

    def create_penalty_payment(self, *, day: str, reference: str) -> str:
        return f"pay-{day}"


def _make_service(tmp_path: Path) -> GymOrPayService:
    db = tmp_path / "mobile.db"
    store = SQLiteStore(str(db))
    store.init_db()

    machine = StateMachine(store=store, timezone_name="UTC", deadline_local_time="23:59")

    return GymOrPayService(
        checkin_token="unused",
        max_file_bytes=4 * 1024 * 1024,
        evidence_root=tmp_path / "evidence",
        store=store,
        state_machine=machine,
        vlm_client=AcceptVLM(),
        bunq_client=FakeBunq(),
    )


def _keypair() -> tuple[ec.EllipticCurvePrivateKey, str]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_key, public_pem


def _sign(private_key: ec.EllipticCurvePrivateKey, metadata: dict[str, Any]) -> str:
    canonical = canonical_signing_string(metadata)
    sig = private_key.sign(canonical.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")


def test_mobile_submission_success_and_idempotent_cache(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    private_key, public_key_pem = _keypair()

    register = service.register_mobile_device(
        device_id="device-1",
        key_id="key-1",
        public_key_pem=public_key_pem,
        pairing_token="pair",
        expected_pairing_token="pair",
    )
    assert register["status"] == "REGISTERED"

    challenge = service.issue_mobile_challenge(
        device_id="device-1",
        key_id="key-1",
        ttl_seconds=60,
        max_timestamp_drift_seconds=60,
    )

    image = b"live-image-bytes"
    metadata = {
        "v": 1,
        "device_id": "device-1",
        "key_id": "key-1",
        "challenge_id": challenge["challenge_id"],
        "nonce": challenge["nonce"],
        "captured_at_unix_ms": int(datetime.now(timezone.utc).timestamp() * 1000),
        "image_sha256": sha256_hex(image),
        "submission_id": f"sub_{uuid4().hex}",
    }
    signature = _sign(private_key, metadata)

    status1, body1 = service.submit_mobile_signed_checkin(
        metadata=metadata,
        signature_b64url=signature,
        image_bytes=image,
        filename="capture.jpg",
        mime_type="image/jpeg",
        max_timestamp_drift_seconds=60,
    )
    assert status1 == 200
    assert body1["accepted"] is True

    status2, body2 = service.submit_mobile_signed_checkin(
        metadata=metadata,
        signature_b64url=signature,
        image_bytes=image,
        filename="capture.jpg",
        mime_type="image/jpeg",
        max_timestamp_drift_seconds=60,
    )
    assert status2 == 200
    assert body2["event_id"] == body1["event_id"]


def test_mobile_challenge_single_use(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    private_key, public_key_pem = _keypair()

    service.register_mobile_device(
        device_id="device-2",
        key_id="key-2",
        public_key_pem=public_key_pem,
        pairing_token="pair",
        expected_pairing_token="pair",
    )
    challenge = service.issue_mobile_challenge(
        device_id="device-2",
        key_id="key-2",
        ttl_seconds=60,
        max_timestamp_drift_seconds=60,
    )

    image = b"payload"
    base_metadata = {
        "v": 1,
        "device_id": "device-2",
        "key_id": "key-2",
        "challenge_id": challenge["challenge_id"],
        "nonce": challenge["nonce"],
        "captured_at_unix_ms": int(datetime.now(timezone.utc).timestamp() * 1000),
        "image_sha256": sha256_hex(image),
    }

    metadata1 = {**base_metadata, "submission_id": f"sub_{uuid4().hex}"}
    status1, body1 = service.submit_mobile_signed_checkin(
        metadata=metadata1,
        signature_b64url=_sign(private_key, metadata1),
        image_bytes=image,
        filename="capture.jpg",
        mime_type="image/jpeg",
        max_timestamp_drift_seconds=60,
    )
    assert status1 == 200
    assert body1["accepted"] is True

    metadata2 = {**base_metadata, "submission_id": f"sub_{uuid4().hex}"}
    status2, body2 = service.submit_mobile_signed_checkin(
        metadata=metadata2,
        signature_b64url=_sign(private_key, metadata2),
        image_bytes=image,
        filename="capture.jpg",
        mime_type="image/jpeg",
        max_timestamp_drift_seconds=60,
    )
    assert status2 == 409
    assert body2["error"] == "CHALLENGE_ALREADY_USED"


def test_mobile_timestamp_drift_rejected(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    private_key, public_key_pem = _keypair()

    service.register_mobile_device(
        device_id="device-3",
        key_id="key-3",
        public_key_pem=public_key_pem,
        pairing_token="pair",
        expected_pairing_token="pair",
    )
    challenge = service.issue_mobile_challenge(
        device_id="device-3",
        key_id="key-3",
        ttl_seconds=60,
        max_timestamp_drift_seconds=60,
    )

    image = b"payload"
    metadata = {
        "v": 1,
        "device_id": "device-3",
        "key_id": "key-3",
        "challenge_id": challenge["challenge_id"],
        "nonce": challenge["nonce"],
        "captured_at_unix_ms": int(datetime.now(timezone.utc).timestamp() * 1000) - 120_000,
        "image_sha256": sha256_hex(image),
        "submission_id": f"sub_{uuid4().hex}",
    }

    status, body = service.submit_mobile_signed_checkin(
        metadata=metadata,
        signature_b64url=_sign(private_key, metadata),
        image_bytes=image,
        filename="capture.jpg",
        mime_type="image/jpeg",
        max_timestamp_drift_seconds=60,
    )

    assert status == 422
    assert body["error"] == "TIMESTAMP_DRIFT_EXCEEDED"
