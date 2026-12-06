"""The sign-in page: the sign-ins in progress, the passphrase and its lockout, the
authorization codes it issues, and the page itself (pages/)."""

import hmac
import html
import ipaddress
import logging
import secrets
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.resources import files
from string import Template
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp_gateway.edge.caller import Caller
from mcp_gateway.identity.pending import Pending
from mcp_gateway.identity.rules import (
    CODE_TTL_S,
    FAILURE_WINDOW_S,
    LOGIN_PATH,
    LOGIN_TTL_S,
    MAX_FAILURES,
    MAX_FAILURES_ALL,
    MAX_SOURCES,
    MAX_TRIES_PER_SIGN_IN,
    SCOPE,
)

log = logging.getLogger(__name__)


class SignIn:
    """The sign-in page (GET) and its form (POST) at LOGIN_PATH, for the sign-ins
    /authorize starts. The right passphrase puts an authorization code in `codes`, which
    the token endpoint exchanges."""

    def __init__(
        self,
        passphrase: str,
        resource: str,
        clock: Callable[[], float],
        get_client: Callable[[str], Awaitable[OAuthClientInformationFull | None]],
    ):
        self.passphrase = passphrase.encode()
        self.resource = resource
        self.clock = clock
        self._get_client = get_client
        self.codes: Pending[AuthorizationCode] = Pending()
        self._logins: Pending[_SignIn] = Pending()
        # Times of wrong passphrases: all of them, and per source address.
        self._all_failures: deque[float] = deque()
        self._failures: dict[str, deque[float]] = {}

    def start(self, client_id: str, params: AuthorizationParams) -> str:
        """A new sign-in for `client_id`; returns its request id."""
        request_id = secrets.token_urlsafe(32)
        self._logins.add(
            request_id, _SignIn(client_id, params, self.clock() + LOGIN_TTL_S)
        )
        return request_id

    async def login(self, request: Request) -> Response:
        """The sign-in page (GET) and its form (POST)."""
        if request.method == "GET":
            request_id, passphrase = request.query_params.get("request", ""), None
        else:
            form = await request.form()
            request_id, passphrase = (
                str(form.get("request", "")),
                str(form.get("passphrase", "")),
            )
        sign_in = self._logins.get(request_id)
        client = await self._get_client(sign_in.client_id) if sign_in else None
        if not sign_in or not client or sign_in.expires_at < self.clock():
            self._logins.take(request_id)
            return _page(
                "<p>This sign-in link has expired or was already used. Connect again from the "
                "Claude app.</p>",
                status=400,
            )
        params = sign_in.params
        if passphrase is None:
            return _sign_in_form(request_id, client, params)
        source = _source(request)
        if self._locked_out(source):
            log.warning(
                "OAuth sign-in refused for %s: too many wrong passphrases in %d s",
                source,
                FAILURE_WINDOW_S,
            )
            return _page(
                f"<p>Too many wrong passphrases. Try again in {FAILURE_WINDOW_S // 60} minutes.</p>",
                status=429,
            )
        if not hmac.compare_digest(passphrase.encode(), self.passphrase):
            self._count_failure(source)
            sign_in.wrong_tries += 1
            log.warning(
                "OAuth sign-in: wrong passphrase from %s (client %r)",
                source,
                client.client_name,
            )
            if sign_in.wrong_tries >= MAX_TRIES_PER_SIGN_IN:
                self._logins.take(request_id)
                return _page(
                    "<p>Wrong passphrase too many times. Connect again from the Claude app.</p>",
                    status=403,
                )
            return _sign_in_form(
                request_id, client, params, error="Wrong passphrase.", status=403
            )
        self._logins.take(request_id)
        code = AuthorizationCode(
            code=secrets.token_urlsafe(32),
            scopes=[SCOPE],
            expires_at=self.clock() + CODE_TTL_S,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource,
        )
        self.codes.add(code.code, code)
        log.info("OAuth sign-in succeeded (client %r)", client.client_name)
        return RedirectResponse(
            construct_redirect_uri(
                str(params.redirect_uri), code=code.code, state=params.state
            ),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )

    def _locked_out(self, source: str) -> bool:
        self._forget_old_failures()
        return (
            len(self._all_failures) >= MAX_FAILURES_ALL
            or len(self._failures.get(source, ())) >= MAX_FAILURES
        )

    def _count_failure(self, source: str) -> None:
        now = self.clock()
        self._all_failures.append(now)
        if source in self._failures or len(self._failures) < MAX_SOURCES:
            self._failures.setdefault(source, deque()).append(now)

    def _forget_old_failures(self) -> None:
        cutoff = self.clock() - FAILURE_WINDOW_S
        for failures in (self._all_failures, *self._failures.values()):
            while failures and failures[0] < cutoff:
                failures.popleft()
        self._failures = {
            source: failures for source, failures in self._failures.items() if failures
        }


@dataclass
class _SignIn:
    """A sign-in started at /authorize and not finished yet."""

    client_id: str
    params: AuthorizationParams
    expires_at: float
    wrong_tries: int = 0


def _source(request: Request) -> str:
    """Where a request comes from, for counting wrong passphrases: the caller's source,
    IPv6 addresses by /64, the block one host usually has to itself."""
    source = Caller.in_scope(request.scope).source
    try:
        ip = ipaddress.ip_address(source)
    except ValueError:
        return source
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _sign_in_form(
    request_id: str,
    client: OAuthClientInformationFull,
    params: AuthorizationParams,
    error: str | None = None,
    status: int = 200,
) -> Response:
    # The MCP spec asks the consent page to show where the user is sent back to.
    destination = urlsplit(str(params.redirect_uri)).hostname or "?"
    body = _FORM.substitute(
        name=html.escape(client.client_name or "An app"),
        destination=html.escape(destination),
        error=f'<p class="error" role="alert">{html.escape(error)}</p>'
        if error
        else "",
        action=LOGIN_PATH,
        request_id=html.escape(request_id),
    )
    # After the POST the browser follows a redirect to claude.ai; form-action must allow it.
    return _page(body, status, form_action=f"'self' https://{destination}")


def _page(body: str, status: int, form_action: str = "'self'") -> Response:
    return HTMLResponse(
        _PAGE.substitute(body=body),
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            # The request id is in the page's URL.
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'unsafe-inline'; form-action {form_action}; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
        },
    )


def _template(name: str) -> Template:
    page = files("mcp_gateway") / "identity" / "pages" / name
    return Template(page.read_text(encoding="utf-8"))


# Every page, with its body in place of $body; the form is the body asking for the passphrase.
_PAGE = _template("page.html")
_FORM = _template("form.html")
