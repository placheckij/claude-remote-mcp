"""Client for the agent-bridge HTTP API over the LAN."""

from typing import Any
from urllib.parse import quote

import httpx

from mcp_gateway.replies import invalid

# A sleeping agent host drops packets instead of refusing them, so connecting gets its own
# short timeout; otherwise a prompt's long read timeout would also apply to connecting and
# claude.ai would give up before the user hears that the host is down.
CONNECT_TIMEOUT_S = 5.0
DEFAULT_TIMEOUT_S = 30.0
# agent-bridge answers a wait right after its deadline; this covers reading the output.
# It is kept small because claude.ai gives up on the whole tool call after about 30 s in
# voice mode (see tools.MAX_WAIT_SECONDS).
WAIT_MARGIN_S = 5
# A start waits for the shell, for Claude Code and for 5 s of trust-dialog check, and can
# take longer than claude.ai listens; past this the tool says the agent may still be starting.
# It covers asking the host about itself first (tools.start_agent).
START_TIMEOUT_S = 25
# /info answers at once; it only runs `herdr --version`.
INFO_TIMEOUT_S = 5

# The keys the gateway reads from agent-bridge's answers; a current agent-bridge always
# sends them, some as null.
INFO_KEYS = ("name", "platform", "bridge_version", "bridge_id", "accounts")
AGENT_KEYS = ("id", "name", "title", "status", "cwd", "question", "project", "account")
STARTED_KEYS = (*AGENT_KEYS, "remote_control")
RESULT_KEYS = ("agent", "output", "timed_out", "unconfirmed", "delivery", "approval")
UNUSABLE = "The agent host's answer couldn't be used; update its agent-bridge."


class BridgeError(Exception):
    """A refusal or failure reported by agent-bridge, with its human-readable message and,
    if it answered, the HTTP status."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        code: str | None = None,
        approval: dict | None = None,
    ):
        super().__init__(message)
        self.status = status
        # agent-bridge's error code (e.g. "agent_busy"), when it gave one.
        self.code = code
        # agent_blocked: what the agent asks ({question, options}), when agent-bridge could read it.
        self.approval = approval


class BridgeTimeout(BridgeError):
    """agent-bridge took the request but didn't answer in time; it may have acted on it."""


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

    async def info(self) -> dict:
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
        return _with(info, INFO_KEYS)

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

    async def list_agents(self) -> list[dict]:
        agents = await self._request("GET", "/agents")
        if not isinstance(agents, list):
            raise BridgeError(
                "The agent host answered /agents with something other than a list of agents."
            )
        return [_with(agent, AGENT_KEYS) for agent in agents]

    async def get_agent(self, agent_id: str) -> dict:
        agent = await self._request("GET", f"/agents/{agent_id}")
        return _with(agent, (*AGENT_KEYS, "context"))

    async def read_output(self, agent_id: str, lines: int) -> dict:
        return await self._request(
            "GET", f"/agents/{agent_id}/output", params={"lines": lines}
        )

    async def prompt(
        self,
        agent_id: str,
        text: str,
        timeout_s: int,
        lines: int,
        sender: str | None = None,
        message_type: str | None = None,
    ) -> dict:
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
        return _result(result)

    async def wait(
        self, agent_id: str, timeout_s: int, lines: int, expect_change: bool = False
    ) -> dict:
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
        return _result(result)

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
    ) -> dict:
        """Start in `project` (agent-bridge resolves it). Without a name the agent is named
        after its folder."""
        fields = {"project": project, "name": name, "account": account}
        body: dict[str, object] = {key: value for key, value in fields.items() if value}
        if remote_control:
            body["remote_control"] = True
        # Starting waits for Claude to boot and for the trust check.
        agent = await self._request("POST", "/agents", json=body, timeout=timeout)
        return _with(agent, STARTED_KEYS)

    async def rename_agent(self, agent_id: str, name: str) -> dict:
        return await self._request("PATCH", f"/agents/{agent_id}", json={"name": name})

    async def stop_agent(self, agent_id: str) -> None:
        await self._request("DELETE", f"/agents/{agent_id}")

    async def aclose(self) -> None:
        await self.client.aclose()


def _with(answer: Any, keys: tuple[str, ...]) -> dict:
    """`answer` if it is an object with every key in `keys`; refused otherwise."""
    if not isinstance(answer, dict) or any(key not in answer for key in keys):
        raise BridgeError(UNUSABLE)
    return answer


def _result(answer: Any) -> dict:
    """A prompt's or wait's answer, with the agent it describes."""
    result = _with(answer, RESULT_KEYS)
    _with(result["agent"], AGENT_KEYS)
    return result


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


def _approval(response: httpx.Response) -> dict | None:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    approval = error.get("approval") if isinstance(error, dict) else None
    return approval if isinstance(approval, dict) else None


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"agent-bridge returned HTTP {response.status_code}."
    if isinstance(body.get("error"), dict):
        return body["error"]["message"]
    detail = body.get("detail")
    if isinstance(detail, str):
        return detail
    if (
        isinstance(detail, list)
        and detail
        and all(isinstance(error, dict) for error in detail)
    ):
        return f"agent-bridge refused the request: {invalid(detail)}"
    return f"agent-bridge rejected the request (HTTP {response.status_code}): {detail}"
