from __future__ import annotations

import base64
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


class BunqError(RuntimeError):
    pass


@dataclass
class BunqConfig:
    enabled: bool
    api_base_url: str
    api_key: Optional[str]
    private_key_file: Optional[Path]
    public_key_file: Optional[Path]
    device_description: str
    permitted_ip: Optional[str]
    user_id: Optional[int]
    monetary_account_id: Optional[int]
    penalty_amount_eur: str
    counterparty_iban: Optional[str]
    counterparty_name: Optional[str]
    description_prefix: str
    timeout_seconds: int


class BunqClient:
    def __init__(self, cfg: BunqConfig) -> None:
        self.cfg = cfg
        self._http = httpx.Client(timeout=cfg.timeout_seconds)
        self._private_key = None
        self._public_key_pem = None
        self._installation_token: Optional[str] = None
        self._session_token: Optional[str] = None
        self._user_id: Optional[int] = cfg.user_id

        if self.cfg.enabled:
            self._load_keys()
            self._validate_required_fields()

    def close(self) -> None:
        self._http.close()

    def _validate_required_fields(self) -> None:
        missing = []
        if not self.cfg.api_key:
            missing.append("BUNQ_API_KEY")
        if not self.cfg.private_key_file:
            missing.append("BUNQ_PRIVATE_KEY_PATH")
        if not self.cfg.public_key_file:
            missing.append("BUNQ_PUBLIC_KEY_PATH")
        if not self.cfg.monetary_account_id:
            missing.append("BUNQ_MONETARY_ACCOUNT_ID")
        if not self.cfg.counterparty_iban:
            missing.append("PENALTY_COUNTERPARTY_IBAN")
        if not self.cfg.counterparty_name:
            missing.append("PENALTY_COUNTERPARTY_NAME")
        if missing:
            raise BunqError(f"Bunq config missing required fields: {', '.join(missing)}")

    def _load_keys(self) -> None:
        if not self.cfg.private_key_file or not self.cfg.public_key_file:
            raise BunqError("Bunq key paths are missing")

        private_pem = self.cfg.private_key_file.read_bytes()
        public_pem = self.cfg.public_key_file.read_text(encoding="utf-8")

        self._private_key = serialization.load_pem_private_key(private_pem, password=None)
        self._public_key_pem = public_pem

    def _base_url(self) -> str:
        base = self.cfg.api_base_url.rstrip("/")
        return base if base.endswith("/v1") else f"{base}/v1"

    def _url(self, path: str) -> str:
        clean = path if path.startswith("/") else f"/{path}"
        return f"{self._base_url()}{clean}"

    def _sign_body(self, body: bytes) -> str:
        if self._private_key is None:
            raise BunqError("Private key is not loaded")
        signature = self._private_key.sign(body, padding.PKCS1v15(), hashes.SHA256())
        return base64.b64encode(signature).decode("ascii")

    @staticmethod
    def _extract_response_item(payload: Dict[str, Any], key: str) -> Optional[Dict[str, Any]]:
        for item in payload.get("Response", []):
            if key in item:
                return item[key]
        return None

    @staticmethod
    def _extract_errors(payload: Dict[str, Any]) -> list[str]:
        errors: list[str] = []
        for item in payload.get("Response", []):
            if "Error" in item:
                for e in item.get("Error", []):
                    if isinstance(e, dict) and "error_description" in e:
                        errors.append(str(e["error_description"]))
        return errors

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth_token: Optional[str],
        body: Optional[Dict[str, Any]] = None,
        sign: bool = False,
        request_id: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        retry_auth: bool = True,
    ) -> Dict[str, Any]:
        body_json = ""
        headers: Dict[str, str] = {
            "Cache-Control": "no-cache",
            "User-Agent": "GymOrPay/1.0",
            "Content-Type": "application/json",
        }
        if auth_token:
            headers["X-Bunq-Client-Authentication"] = auth_token
        if request_id:
            headers["X-Bunq-Client-Request-Id"] = request_id

        if body is not None:
            body_json = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        if sign:
            headers["X-Bunq-Client-Signature"] = self._sign_body(body_json.encode("utf-8"))

        response = self._http.request(
            method=method,
            url=self._url(path),
            content=body_json.encode("utf-8") if body is not None else None,
            headers=headers,
            params=params,
        )

        if response.status_code == 401 and retry_auth and auth_token and auth_token == self._session_token:
            self._session_token = None
            self._bootstrap_session()
            return self._request(
                method,
                path,
                auth_token=self._session_token,
                body=body,
                sign=sign,
                request_id=request_id,
                params=params,
                retry_auth=False,
            )

        try:
            payload = response.json()
        except Exception as exc:
            raise BunqError(f"Bunq returned non-JSON response ({response.status_code}): {exc}") from exc

        if response.status_code >= 400:
            errors = self._extract_errors(payload)
            detail = errors[0] if errors else f"HTTP {response.status_code}"
            raise BunqError(detail)

        errors = self._extract_errors(payload)
        if errors:
            raise BunqError(errors[0])

        return payload

    def _bootstrap_session(self) -> None:
        if not self.cfg.enabled:
            raise BunqError("Bunq integration disabled")

        installation = self._request(
            "POST",
            "/installation",
            auth_token=None,
            body={"client_public_key": self._public_key_pem},
            sign=False,
            request_id=str(uuid.uuid4()),
            retry_auth=False,
        )
        token_obj = self._extract_response_item(installation, "Token")
        if not token_obj or "token" not in token_obj:
            raise BunqError("Failed to parse installation token")
        self._installation_token = str(token_obj["token"])

        device_body: Dict[str, Any] = {
            "description": self.cfg.device_description,
            "secret": self.cfg.api_key,
        }
        if self.cfg.permitted_ip:
            device_body["permitted_ips"] = [self.cfg.permitted_ip]

        self._request(
            "POST",
            "/device-server",
            auth_token=self._installation_token,
            body=device_body,
            sign=True,
            request_id=str(uuid.uuid4()),
            retry_auth=False,
        )

        session = self._request(
            "POST",
            "/session-server",
            auth_token=self._installation_token,
            body={"secret": self.cfg.api_key},
            sign=True,
            request_id=str(uuid.uuid4()),
            retry_auth=False,
        )

        session_token_obj = self._extract_response_item(session, "Token")
        if not session_token_obj or "token" not in session_token_obj:
            raise BunqError("Failed to parse session token")
        self._session_token = str(session_token_obj["token"])

        if self._user_id is None:
            for item in session.get("Response", []):
                for key, val in item.items():
                    if key.startswith("User") and isinstance(val, dict) and "id" in val:
                        self._user_id = int(val["id"])
                        break
                if self._user_id is not None:
                    break
        if self._user_id is None:
            raise BunqError("Could not resolve Bunq user id; set BUNQ_USER_ID explicitly")

    def _ensure_session(self) -> None:
        if not self.cfg.enabled:
            raise BunqError("BUNQ_DISABLED")
        if self._session_token is None:
            self._bootstrap_session()

    def find_payment_by_reference(self, reference: str) -> Optional[str]:
        self._ensure_session()
        assert self._user_id is not None
        assert self.cfg.monetary_account_id is not None

        payload = self._request(
            "GET",
            f"/user/{self._user_id}/monetary-account/{self.cfg.monetary_account_id}/payment",
            auth_token=self._session_token,
            params={"count": 200},
            sign=False,
            request_id=str(uuid.uuid4()),
        )

        for item in payload.get("Response", []):
            payment = item.get("Payment")
            if not isinstance(payment, dict):
                continue
            description = str(payment.get("description", ""))
            if reference in description:
                return str(payment.get("id"))
        return None

    def create_penalty_payment(self, *, day: str, reference: str) -> str:
        self._ensure_session()
        assert self._user_id is not None
        assert self.cfg.monetary_account_id is not None

        existing = self.find_payment_by_reference(reference)
        if existing:
            return existing

        try:
            amount = Decimal(self.cfg.penalty_amount_eur)
        except (InvalidOperation, TypeError) as exc:
            raise BunqError("Invalid PENALTY_AMOUNT_EUR") from exc

        description = f"{self.cfg.description_prefix} {day} [{reference}]"
        payload = {
            "amount": {
                "value": f"{amount:.2f}",
                "currency": "EUR",
            },
            "counterparty_alias": {
                "type": "IBAN",
                "value": self.cfg.counterparty_iban,
                "name": self.cfg.counterparty_name,
            },
            "description": description,
        }

        try:
            create = self._request(
                "POST",
                f"/user/{self._user_id}/monetary-account/{self.cfg.monetary_account_id}/payment",
                auth_token=self._session_token,
                body=payload,
                sign=True,
                request_id=reference,
            )
            id_obj = self._extract_response_item(create, "Id")
            if id_obj and "id" in id_obj:
                return str(id_obj["id"])
        except BunqError:
            # Reconciliation fallback handles unknown commit state after retries/timeouts.
            pass

        existing_after = self.find_payment_by_reference(reference)
        if existing_after:
            return existing_after

        raise BunqError("Penalty payment could not be confirmed")
