from __future__ import annotations

import base64
import json
import re
from typing import Any, Dict

import httpx

from app.models import ValidationOutcome


SYSTEM_PROMPT = (
    "You are a strict gym attendance verifier. "
    "Return only JSON with fields: holding_weight, gym_environment, screen_rephoto, confidence, reason. "
    "holding_weight is true only if a person is physically holding a real 3D free weight (dumbbell, kettlebell, plate). "
    "gym_environment is true only if the background is a plausible gym. "
    "screen_rephoto is true if this looks like a photo of another screen/device."
)


class VLMClient:
    def __init__(self, *, api_base_url: str, api_key: str | None, model: str, timeout_seconds: int, disabled: bool = False) -> None:
        self.api_base_url = api_base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.disabled = disabled

    @staticmethod
    def _extract_json(raw: str) -> Dict[str, Any]:
        raw = raw.strip()
        if raw.startswith("{"):
            return json.loads(raw)

        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            raise ValueError("No JSON object found in model output")
        return json.loads(match.group(0))

    def validate(self, image_bytes: bytes, mime_type: str) -> ValidationOutcome:
        if self.disabled:
            return ValidationOutcome(
                holding_weight=False,
                gym_environment=False,
                screen_rephoto=False,
                confidence=0.0,
                reason="VLM_DISABLED_DEFAULT_DENY",
                raw_response={"error": "VLM disabled"},
            )

        if not self.api_key:
            return ValidationOutcome(
                holding_weight=False,
                gym_environment=False,
                screen_rephoto=False,
                confidence=0.0,
                reason="VLM_API_KEY_MISSING",
                raw_response={"error": "missing api key"},
            )

        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{mime_type};base64,{b64}"

        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Evaluate this check-in image and return JSON only. "
                                "Schema: {\"holding_weight\":bool,\"gym_environment\":bool,\"screen_rephoto\":bool,"
                                "\"confidence\":number,\"reason\":string}."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
        }

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        url = f"{self.api_base_url}/chat/completions"

        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(url, json=payload, headers=headers)
                response.raise_for_status()
                body = response.json()
        except Exception as exc:
            return ValidationOutcome(
                holding_weight=False,
                gym_environment=False,
                screen_rephoto=False,
                confidence=0.0,
                reason=f"VLM_API_ERROR:{type(exc).__name__}",
                raw_response={"error": str(exc)},
            )

        raw_content = body["choices"][0]["message"]["content"]
        if isinstance(raw_content, list):
            # Compatibility for providers that emit segmented content.
            raw_content = " ".join(str(part.get("text", "")) for part in raw_content if isinstance(part, dict))

        try:
            parsed = self._extract_json(str(raw_content))
        except Exception as exc:
            return ValidationOutcome(
                holding_weight=False,
                gym_environment=False,
                screen_rephoto=False,
                confidence=0.0,
                reason=f"VLM_PARSE_ERROR:{type(exc).__name__}",
                raw_response={"raw_content": raw_content},
            )

        holding_weight = bool(parsed.get("holding_weight", False))
        gym_environment = bool(parsed.get("gym_environment", False))
        screen_rephoto = bool(parsed.get("screen_rephoto", False))
        confidence_raw = parsed.get("confidence", 0.0)
        try:
            confidence = float(confidence_raw)
        except Exception:
            confidence = 0.0

        reason = str(parsed.get("reason", ""))[:160]
        if screen_rephoto:
            reason = "SCREEN_REPHOTO_DETECTED"
        elif not holding_weight:
            reason = "NO_HELD_WEIGHT"
        elif not gym_environment:
            reason = "NOT_GYM_ENVIRONMENT"
        elif not reason:
            reason = "VALID_CHECKIN"

        return ValidationOutcome(
            holding_weight=holding_weight,
            gym_environment=gym_environment,
            screen_rephoto=screen_rephoto,
            confidence=confidence,
            reason=reason,
            raw_response=parsed,
        )
