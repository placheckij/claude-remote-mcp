"""The lines `agent-bridge check` prints, and the texts in them that setup reads back."""

import enum
from dataclasses import dataclass


class Mark(enum.StrEnum):
    OK = "ok  "
    FAIL = "FAIL"
    NOTE = "--  "


@dataclass(frozen=True)
class CheckLine:
    mark: Mark
    label: str
    reason: str = ""

    @property
    def text(self) -> str:
        return f"{self.mark}  {self.label}{f' ({self.reason})' if self.reason else ''}"


# Setup looks for these in check's output.
SERVICE_ANSWERS = "agent-bridge answers"
GATEWAY_AT = "the gateway at"
HAS_THIS_HOST = "has this host"


def start(mark: Mark, label: str) -> str:
    """How a line of `mark` whose label starts with `label` starts."""
    return f"{mark}  {label}"
