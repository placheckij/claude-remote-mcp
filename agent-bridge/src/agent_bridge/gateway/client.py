"""The gateway's enrollment routes, one request per call."""

from enum import StrEnum
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError, field_validator

# Enrolling waits for the gateway to ask this bridge's /info.
TIMEOUT = httpx.Timeout(20, connect=5)


class GatewayErrorCode(StrEnum):
    """The gateway's codes (lan/enrollment.py) that the bridge acts on."""

    NAME_TAKEN = "name_taken"
    NOT_ENROLLED = "not_enrolled"
    UNAUTHORIZED = "unauthorized"


# The codes for a host the gateway has no record of with this token.
NOT_KNOWN = (GatewayErrorCode.NOT_ENROLLED, GatewayErrorCode.UNAUTHORIZED)


class GatewayError(Exception):
    """The gateway refused, with its message and status. `code` is its string as sent."""

    def __init__(
        self, message: str, status: int | None = None, code: str | None = None
    ):
        super().__init__(message)
        self.status = status
        self.code = code


class GatewayUnreachable(GatewayError):
    pass


class Joined(BaseModel):
    """What the gateway answers to enrolling, renaming and the address report."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: StrictStr
    gateway_id: StrictStr
    api_version: int | None = None

    @field_validator("api_version", mode="plain")
    @classmethod
    def _an_int(cls, value: Any) -> int:
        # Absent is fine, null is not; a bool is an int, as isinstance has it.
        if not isinstance(value, int):
            raise ValueError("api_version must be an int")
        return value


class GatewayClient:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token

    async def enroll(
        self, secret: str, bridge_id: str, bridge_url: str | None, name: str | None
    ) -> Joined:
        body = {
            "secret": secret,
            "bridge_id": bridge_id,
            "url": bridge_url,
            "token": self.token,
            "name": name,
        }
        return self._joined(
            await self._request("POST", "/enroll", json=body, auth=False)
        )

    async def report_address(self, bridge_id: str, bridge_url: str | None) -> Joined:
        reply = await self._request(
            "PUT", f"/bridges/{bridge_id}/address", json={"url": bridge_url}
        )
        return self._joined(reply)

    async def rename(self, bridge_id: str, name: str) -> Joined:
        reply = await self._request(
            "PUT", f"/bridges/{bridge_id}/name", json={"name": name}
        )
        return self._joined(reply)

    async def unenroll(self, bridge_id: str) -> None:
        await self._request("DELETE", f"/bridges/{bridge_id}")

    def _joined(self, reply: object) -> Joined:
        """Anything but a gateway's {name, gateway_id, api_version} isn't its answer."""
        try:
            return Joined.model_validate(reply)
        except ValidationError:
            raise GatewayError(
                f"{self.url} answered, but not as an mcp-gateway"
            ) from None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        auth: bool = True,
    ) -> Any:
        base = self.url
        headers = (
            {"Authorization": f"Bearer {self.token}"} if auth and self.token else {}
        )
        try:
            async with httpx.AsyncClient(base_url=base, timeout=TIMEOUT) as client:
                response = await client.request(
                    method, path, json=json, headers=headers
                )
        except httpx.TransportError as error:
            raise GatewayUnreachable(
                f"no answer from the gateway at {base} ({type(error).__name__})"
            ) from None
        if response.is_success:
            try:
                return response.json() if response.content else None
            except ValueError:
                raise GatewayError(
                    f"{base} answered, but not as an mcp-gateway", response.status_code
                ) from None
        try:
            problem = response.json()["error"]
            message, code = str(problem["message"]), str(problem["code"])
        except (ValueError, KeyError, TypeError):
            message, code = (
                f"the gateway at {base} answered HTTP {response.status_code}",
                None,
            )
        raise GatewayError(message, response.status_code, code)
