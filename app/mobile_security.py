from __future__ import annotations

import base64
import hashlib
from typing import Any, Dict

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


class MobileSignatureError(ValueError):
    pass


_CANONICAL_KEYS = (
    "v",
    "device_id",
    "key_id",
    "challenge_id",
    "nonce",
    "captured_at_unix_ms",
    "image_sha256",
    "submission_id",
)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_signing_string(metadata: Dict[str, Any]) -> str:
    missing = [k for k in _CANONICAL_KEYS if k not in metadata]
    if missing:
        raise MobileSignatureError(f"metadata missing required keys: {', '.join(missing)}")

    try:
        v = int(metadata["v"])
    except Exception as exc:
        raise MobileSignatureError("metadata.v must be an integer") from exc
    if v != 1:
        raise MobileSignatureError("metadata.v must equal 1")

    image_sha = str(metadata["image_sha256"]).lower()
    if len(image_sha) != 64 or any(c not in "0123456789abcdef" for c in image_sha):
        raise MobileSignatureError("metadata.image_sha256 must be a lowercase hex sha256")

    lines = [
        "v=1",
        f"device_id={str(metadata['device_id'])}",
        f"key_id={str(metadata['key_id'])}",
        f"challenge_id={str(metadata['challenge_id'])}",
        f"nonce={str(metadata['nonce'])}",
        f"captured_at_unix_ms={int(metadata['captured_at_unix_ms'])}",
        f"image_sha256={image_sha}",
        f"submission_id={str(metadata['submission_id'])}",
    ]
    return "\n".join(lines)


def _decode_b64url(signature_b64url: str) -> bytes:
    data = signature_b64url.strip()
    padding = "=" * ((4 - len(data) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(data + padding)
    except Exception as exc:
        raise MobileSignatureError("invalid base64url signature") from exc


def verify_signature(public_key_pem: str, canonical: str, signature_b64url: str) -> None:
    try:
        public_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
    except Exception as exc:
        raise MobileSignatureError("invalid registered public key") from exc

    if not isinstance(public_key, ec.EllipticCurvePublicKey):
        raise MobileSignatureError("registered key must be EC public key")

    signature = _decode_b64url(signature_b64url)
    try:
        public_key.verify(signature, canonical.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise MobileSignatureError("signature verification failed") from exc
