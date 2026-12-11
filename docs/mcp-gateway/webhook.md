# Webhook

mcp-gateway can tell one service on your LAN about the tool calls Claude makes: a signed
`request` event when a call starts and a `response` event when it ends. Use it to log
calls, show them on a dashboard or react to them. The gateway works the same without
one.

## Register a service

1. On the gateway, make the gateway key:

   ```sh
   sudo mcp-gateway webhook key
   ```

   It prints the key once and keeps only its hash in `webhook.json` in the state
   directory (mode 600; see [configuration](configuration.md)). Running it again makes a
   new key that replaces the old one; the registration stays.

2. From the service's host, register with that key. The gateway listens on port 8766 by
   default:

   ```sh
   curl -X POST http://192.168.1.10:8766/webhook \
     -H "Authorization: Bearer <gateway key>" -H "Content-Type: application/json" \
     -d '{"url": "http://192.168.1.20:9000/events", "secret": "<32+ printable characters>",
          "tools": {"send_prompt": "both", "list_agents": "request"}}'
   ```

The body has three fields:

| Field | What it takes |
| --- | --- |
| `url` | A plain `http://` URL whose host is an IP address in a private range (10/8, 172.16/12, 192.168/16, fc00::/7), with any port and path, and no credentials, query or fragment. Loopback, link-local and metadata addresses aren't in those ranges, so the gateway can't be made to post to itself or to a cloud metadata service. |
| `secret` | At least 32 printable ASCII characters. The gateway signs every event with it. |
| `tools` | Tool names (see [tools](../tools.md)) mapped to `"request"`, `"response"` or `"both"`: which of a call's events the service wants. At least one, and each must be one of the gateway's tools. |

Before saving, the gateway posts a signed [`test` event](#event-shapes) to the URL and
waits up to 2 seconds for a 2xx answer. If none comes, the registration is refused and the
previous one stays.

There is one registration. A successful `POST` replaces the previous one; there is no way
to change or remove it other than registering again. `GET /webhook` with the same key
shows the current one.

### Answers

A successful `POST` or `GET` answers `200` with the registration, its secret shown as
`"********"`. A refusal is JSON, `{"error": {"code": "…", "message": "…"}}`:

| Status | Code | Why |
| --- | --- | --- |
| `401` | `no_key` | The gateway has no key yet: run `mcp-gateway webhook key`. |
| `401` | `wrong_key` | The key is missing or isn't the current one. |
| `429` | `too_many_attempts` | Five wrong keys from this address; it is refused for 15 minutes. |
| `404` | `not_registered` | `GET`: nothing is registered. |
| `413` | `too_large` | The body is over 16 KiB. |
| `422` | `invalid_request` | The body isn't valid JSON or misses a field; a short secret is refused here. |
| `422` | `bad_url` | The URL isn't of the form above. |
| `422` | `unknown_tool` | A tool in `tools` isn't one of the gateway's; the message names it. |
| `502` | `test_failed` | The test event got no 2xx within 2 seconds; the message says what happened. |
| `500` | `state_unwritable` | The gateway couldn't save `webhook.json`; see its log. |

### Who can reach `/webhook`

`/webhook` answers only callers on this host or on the LAN (the same private ranges as
above, or link-local). A request the Cloudflare Tunnel forwarded, or one from any other
address, gets `404` before the key is checked, as for [enrollment](../enrollment.md). See
the [security model](../security-model.md) for how the gateway tells callers apart.

## Event shapes

For each call of a registered tool the gateway posts a `request` event when the call
starts, with its arguments as received, and a `response` event when it ends, with the
reply the caller got or its error. A call whose arguments the tool refused still sends a
`response` with that error. A call that is cancelled sends no `response`. Each event goes
to the registration current when it is sent.

```json
{"type": "request", "call_id": "6f1c…", "seq": 41, "gateway_run": "b2e0…",
 "at": "2026-12-03T08:15:02.123Z", "tool": "send_prompt",
 "arguments": {"agent_id": "mac/w1:p1", "text": "run the webapp tests", "sender": "owner"}}
{"type": "response", "call_id": "6f1c…", "seq": 42, "gateway_run": "b2e0…",
 "at": "2026-12-03T08:15:09.480Z", "tool": "send_prompt", "ok": true, "reply": "…"}
```

| Field | In | Meaning |
| --- | --- | --- |
| `type` | all | `request`, `response` or `test`. |
| `call_id` | request, response | A uuid4, the same in a call's two events. |
| `seq` | all | The event's number; see below. |
| `gateway_run` | all | A uuid4, new each time the gateway starts. |
| `at` | all | When the event was made: UTC, milliseconds, ending in `Z`. |
| `tool` | request, response | The tool's name. |
| `arguments` | request | The call's arguments as received. |
| `ok` | response | `true` if the call succeeded, `false` if it failed. |
| `reply` | response, `ok: true` | The text the caller got. |
| `error` | response, `ok: false` | The error the caller got. |

The `test` event has only `type`, `seq`, `gateway_run` and `at`.

**`seq`** counts every event the gateway makes, from 0 to 2³²−1, then starts again at 0.
It also starts at 0 when the gateway starts, with a new `gateway_run`. Within one
`gateway_run` a gap in `seq` is an event that was lost or went elsewhere: `test` events
for registrations, and events sent to a previous registration, take a number too. Events
are posted concurrently, so they can arrive out of order: sort by `seq`.

**Contents are unfiltered.** Arguments and replies are sent as they are, prompts
included, with no size limit. `sender` is in the arguments when the caller gave one; on
tools other than `send_prompt` and `emergency_broadcast` it is recorded as given, never
checked.

## Signatures

Each POST has these headers:

- `Content-Type: application/json`
- `X-Gateway-Event: <type>`
- `X-Gateway-Signature: t=<unix seconds>,v1=<hex>`, where `<hex>` is the HMAC-SHA256,
  under the registration's secret, of `<t>.` followed by the raw request body.

Check the signature on the body's bytes as received, before parsing them, and refuse an
old `t`:

```python
import hashlib, hmac, time


def verify(secret: str, header: str, body: bytes, max_age_s: int = 300) -> bool:
    try:
        fields = dict(part.split("=", 1) for part in header.split(","))
        expected = hmac.new(
            secret.encode(), fields["t"].encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        return (
            hmac.compare_digest(expected, fields.get("v1", ""))
            and abs(time.time() - int(fields["t"])) <= max_age_s
        )
    except (ValueError, KeyError, TypeError):
        return False
```

## Delivery guarantees

Events are delivered at most once:

- **No call waits.** Each event is posted in the background; no tool call waits for its
  events or is changed by them.
- **No retries.** Each event is posted once, with a 2-second timeout, and never retried.
  The answer's status isn't looked at.
- **Bounded.** Past 32 POSTs in flight, a new event is dropped.
- **Logged.** Failed and dropped events are counted and logged as one warning at most once
  a minute, with the last error.
- **Shutdown.** When the gateway stops, the POSTs in flight get up to 2 seconds, then are
  cancelled.
- **No proxy.** Events go straight to the URL; proxy environment variables are ignored.

So events can be missing. A consumer that must not miss a call checks the gaps in `seq`.
