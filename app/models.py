from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict


@dataclass(frozen=True)
class ValidationOutcome:
    holding_weight: bool
    gym_environment: bool
    screen_rephoto: bool
    confidence: float
    reason: str
    raw_response: Dict[str, Any]

    @property
    def accepted(self) -> bool:
        return self.holding_weight and self.gym_environment and (not self.screen_rephoto)
