"""The sign-in page: a sign-in in progress, where its request comes from, and the page
itself."""

import html
import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from mcp_gateway.oauth.rules import LOGIN_PATH


@dataclass
class _SignIn:
    """A sign-in started at /authorize and not finished yet."""

    client_id: str
    params: AuthorizationParams
    expires_at: float
    wrong_tries: int = 0


def _source(request: Request) -> str:
    """Where a request comes from, for counting wrong passphrases.

    Behind the tunnel the peer is the local cloudflared, and the address is the one
    Cloudflare saw, from CF-Connecting-IP (Cloudflare sets it; a client can't forge it
    through the tunnel). Behind another reverse proxy on this host it is the last
    X-Forwarded-For entry, the one the proxy added. From any other peer the headers are
    ignored. IPv6 addresses count by /64, the block one host usually has to itself.
    """
    peer = request.client.host if request.client else "?"
    address = peer
    if _is_loopback(peer):
        forwarded = (
            request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
        )
        address = request.headers.get("cf-connecting-ip") or forwarded or peer
        # Not a free-form key: a value that isn't an address counts as the peer.
        if not _is_address(address):
            address = peer
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _is_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _sign_in_form(
    request_id: str,
    client: OAuthClientInformationFull,
    params: AuthorizationParams,
    error: str | None = None,
    status: int = 200,
) -> Response:
    # The MCP spec asks the consent page to show where the user is sent back to.
    destination = urlsplit(str(params.redirect_uri)).hostname or "?"
    name = html.escape(client.client_name or "An app")
    body = f"""
<p><strong>{name}</strong> wants to control the Claude Code agents on your agent host.
After you sign in, you go back to <strong>{html.escape(destination)}</strong>.</p>
{f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""}
<form method="post" action="{LOGIN_PATH}">
  <input type="hidden" name="request" value="{html.escape(request_id)}">
  <label for="passphrase">Passphrase</label>
  <input id="passphrase" name="passphrase" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">Allow</button>
</form>
<p class="note">Only continue if you are connecting claude-remote in Claude right now.</p>"""
    # After the POST the browser follows a redirect to claude.ai; form-action must allow it.
    return _page(body, status, form_action=f"'self' https://{destination}")


def _page(body: str, status: int, form_action: str = "'self'") -> Response:
    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>claude-remote sign-in</title>
<style>
  :root {{ color-scheme: light dark; --bg: #f6f5f2; --fg: #1d1c1a; --muted: #6b6862; --card: #fff;
           --line: #d9d6cf; --accent: #c2410c; --error: #b91c1c; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --bg: #191816; --fg: #ecebe8; --muted: #a29f98; --card: #24221f; --line: #3a3833;
             --accent: #f97316; --error: #f87171; }}
  }}
  body {{ margin: 0; background: var(--bg); color: var(--fg);
         font: 16px/1.5 system-ui, -apple-system, sans-serif; }}
  main {{ max-width: 26rem; margin: 12vh auto; padding: 1.5rem; background: var(--card);
         border: 1px solid var(--line); border-radius: 12px; }}
  h1 {{ font-size: 1.25rem; margin: 0 0 1rem; }}
  label {{ display: block; font-weight: 600; margin: 1rem 0 .25rem; }}
  input {{ box-sizing: border-box; width: 100%; padding: .65rem .75rem; font: inherit;
          border: 1px solid var(--line); border-radius: 8px; background: var(--bg); color: var(--fg); }}
  button {{ margin-top: 1rem; width: 100%; padding: .7rem; font: inherit; font-weight: 600;
           border: 0; border-radius: 8px; background: var(--accent); color: #fff; }}
  .error {{ color: var(--error); font-weight: 600; }}
  .note {{ color: var(--muted); font-size: .875rem; margin-bottom: 0; }}
  @media (max-width: 30rem) {{ main {{ margin: 0; border: 0; border-radius: 0; min-height: 100vh; }} }}
</style>
</head>
<body><main><h1>Sign in to claude-remote</h1>{body}</main></body>
</html>"""
    return HTMLResponse(
        document,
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
