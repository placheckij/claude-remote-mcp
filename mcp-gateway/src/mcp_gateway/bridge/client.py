"""Client for the agent-bridge HTTP API over the LAN: each answer comes back as its model."""

from collections.abc import Callable
from typing import Any, TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from mcp_gateway.bridge.errors import BridgeError, BridgeTimeout
from mcp_gateway.bridge.models import (
    Agent,
    AgentDetails,
    Approval,
    Info,
    Output,
    PromptResult,
    RenamedAgent,
    StartedAgent,
)
from mcp_gateway.infra.time_budget import START_TIMEOUT_S, WAIT_MARGIN_S
from mcp_gateway.infra.wording import invalid

# A sleeping agent host drops packets instead of refusing them, so connecting gets its own
# short timeout; otherwise a prompt's long read timeout would also apply to connecting and
# claude.ai would give up before the user hears that the host is down.
CONNECT_TIMEOUT_S = 5.0
DEFAULT_TIMEOUT_S = 30.0
# /info answers at once; it only runs `herdr --version`.
INFO_TIMEOUT_S = 5

UNUSABLE = "The agent host's answer couldn't be used; update its agent-bridge."

M = TypeVar("M", bound=BaseModel)


class AgentBridge:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    @classmethod
    def connect(cls, url: str, token: str) -> "AgentBridge":
        return cls(
            httpx.AsyncClient(
                base_url=url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=httpx.Timeout(DEFAULT_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
            )
        )

    async def _request(
        self, method: str, path: str, *, timeout: float | None = None, **kwargs
    ) -> Any:
        try:
            response = await self.client.request(
                method,
                path,
                timeout=httpx.Timeout(
                    timeout or DEFAULT_TIMEOUT_S, connect=CONNECT_TIMEOUT_S
                ),
                **kwargs,
            )
        except httpx.ReadTimeout as error:
            raise BridgeTimeout("The agent host didn't answer in time.") from error
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise BridgeError(
                f"The agent host is not reachable ({type(error).__name__}). It may be asleep or offline."
            ) from error
        except httpx.TransportError as error:
            raise BridgeError(
                f"The agent host is not reachable ({type(error).__name__})."
            ) from error
        if response.is_success:
            try:
                return response.json() if response.content else None
            except ValueError:
                raise BridgeError(
                    "The agent host answered with something other than JSON."
                ) from None
        raise BridgeError(
            _message(response),
            response.status_code,
            _code(response),
            _approval(response),
        )

    async def info(self) -> Info:
        """What the agent host says about itself."""
        try:
            info = await self._request("GET", "/info", timeout=INFO_TIMEOUT_S)
        except BridgeError as error:
            if error.status == 404:
                raise BridgeError(
                    "The agent host has no /info: update its agent-bridge.", 404
                ) from error
            raise
        # The gateway decides by api_version whether to call the host at all.
        if not isinstance(info, dict) or type(info.get("api_version")) is not int:
            raise BridgeError("The agent host answered /info without an API version.")
        return _parsed(Info, info)

    async def find_project(
        self, name: str, timeout: float = INFO_TIMEOUT_S
    ) -> str | None:
        """The folder a project name resolves to on this host, or None if it has none."""
        try:
            found = await self._request(
                "GET", f"/projects/{quote(name, safe='')}", timeout=timeout
            )
        except BridgeError as error:
            if error.status == 404:
                return None
            raise
        if not isinstance(found, dict) or not isinstance(found.get("cwd"), str):
            raise BridgeError("The agent host answered /projects without a folder.")
        return found["cwd"]

    async def list_agents(self) -> list[Agent]:
        agents = await self._request("GET", "/agents")
        if not isinstance(agents, list):
            raise BridgeError(
                "The agent host answered /agents with something other than a list of agents."
            )
        return [_parsed(Agent, agent) for agent in agents]

    async def get_agent(self, agent_id: str) -> AgentDetails:
        agent = await self._request("GET", f"/agents/{agent_id}")
        return _parsed(AgentDetails, agent)

    async def read_output(
        self, agent_id: str, lines: int, source: str | None = None
    ) -> Output:
        params: dict[str, str | int] = {"lines": lines}
        if source is not None:
            params["source"] = source
        output = await self._request("GET", f"/agents/{agent_id}/output", params=params)
        return _parsed(Output, output)

    async def prompt(
        self,
        agent_id: str,
        text: str,
        timeout_s: int,
        lines: int,
        sender: str | None = None,
        message_type: str | None = None,
    ) -> PromptResult:
        """`sender`: the sending agent's id, as the user sees it; None for the owner.
        `message_type`: "emergency_broadcast" to have it queued whoever sends it."""
        body = {"text": text, "timeout_s": timeout_s, "lines": lines}
        if sender is not None:
            body["sender"] = sender
        if message_type is not None:
            body["message_type"] = message_type
        result = await self._request(
            "POST",
            f"/agents/{agent_id}/prompt",
            json=body,
            timeout=timeout_s + WAIT_MARGIN_S,
        )
        return _parsed(PromptResult, result)

    async def wait(
        self, agent_id: str, timeout_s: int, lines: int, expect_change: bool = False
    ) -> PromptResult:
        result = await self._request(
            "POST",
            f"/agents/{agent_id}/wait",
            json={
                "timeout_s": timeout_s,
                "lines": lines,
                "expect_change": expect_change,
            },
            timeout=timeout_s + WAIT_MARGIN_S,
        )
        return _parsed(PromptResult, result)

    async def send_keys(self, agent_id: str, keys: list[str]) -> None:
        await self._request("POST", f"/agents/{agent_id}/keys", json={"keys": keys})

    async def start_agent(
        self,
        *,
        project: str,
        name: str | None = None,
        account: str | None = None,
        remote_control: bool = False,
        timeout: float = START_TIMEOUT_S,
    ) -> StartedAgent:
        """Start in `project` (agent-bridge resolves it). Without a name the agent is named
        after its folder."""
        fields = {"project": project, "name": name, "account": account}
        body: dict[str, object] = {key: value for key, value in fields.items() if value}
        if remote_control:
            body["remote_control"] = True
        # Starting waits for Claude to boot and for the trust check.
        agent = await self._request("POST", "/agents", json=body, timeout=timeout)
        return _parsed(StartedAgent, agent)

    async def rename_agent(self, agent_id: str, name: str) -> RenamedAgent:
        agent = await self._request("PATCH", f"/agents/{agent_id}", json={"name": name})
        return _parsed(RenamedAgent, agent)

    async def stop_agent(self, agent_id: str) -> None:
        await self._request("DELETE", f"/agents/{agent_id}")

    async def aclose(self) -> None:
        await self.client.aclose()


async def ask_info(
    connect: Callable[[str, str], AgentBridge], url: str, token: str
) -> Info:
    """The /info of the agent-bridge at `url`, asked with `token` on a client of its own:
    for a bridge not (or not yet) one of the fleet's hosts."""
    bridge = connect(url, token)
    try:
        return await bridge.info()
    finally:
        await bridge.aclose()


def _parsed(model: type[M], answer: Any) -> M:
    """`answer` as `model`; refused, without its values, when it doesn't fit."""
    try:
        return model.model_validate(answer)
    except ValidationError:
        raise BridgeError(UNUSABLE) from None


def _code(response: httpx.Response) -> str | None:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    return (
        error.get("code")
        if isinstance(error, dict) and isinstance(error.get("code"), str)
        else None
    )


def _approval(response: httpx.Response) -> Approval | None:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    approval = error.get("approval") if isinstance(error, dict) else None
    try:
        return None if approval is None else Approval.model_validate(approval)
    except ValidationError:
        return None


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"agent-bridge returned HTTP {response.status_code}."
    # Never empty: an agent-bridge stopping mid-call may answer without a reason.
    silent = f"agent-bridge returned HTTP {response.status_code} without saying why."
    if not isinstance(body, dict):
        return silent
    error = body.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        return message if isinstance(message, str) and message.strip() else silent
    detail = body.get("detail")
    if isinstance(detail, str):
        return detail if detail.strip() else silent
    if not detail:
        return silent
    if (
        isinstance(detail, list)
        and detail
        and all(isinstance(error, dict) for error in detail)
    ):
        return f"agent-bridge refused the request: {invalid(detail)}"
    return f"agent-bridge rejected the request (HTTP {response.status_code}): {detail}"
