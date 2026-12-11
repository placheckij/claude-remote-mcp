# Enrollment

How agent hosts join the gateway, how they are named, and how to rename or remove them.
Installing each side is in [mcp-gateway/install.md](mcp-gateway/install.md) and
[agent-bridge/install.md](agent-bridge/install.md); both setups run the steps below for you.

## How a host joins

1. On the gateway host, open an enrollment window:

   ```sh
   sudo mcp-gateway enroll        # --address and --port if the defaults are wrong
   ```

   It prints the `agent-bridge enroll '…'` command to run on each agent host and the time
   the window closes.
   `mcp-gateway setup` opens one too once its checks pass.

2. On each agent host, with agent-bridge set up and running, run the command step 1
   printed, e.g.:

   ```sh
   agent-bridge enroll 'crm1@192.168.1.10:8766#…'
   ```

   The string holds the gateway's address and port and the window's secret
   ([below](#the-enrollment-string-and-window)). `agent-bridge setup` asks for the string
   and runs this step itself.

agent-bridge sends the gateway its id (random, made once and kept in its `state.json`),
its address (`AGENT_BRIDGE_HOST` and `AGENT_BRIDGE_PORT`), its token and its name
(`AGENT_BRIDGE_NAME`). The gateway calls the bridge's `GET /info` at that address, checks that it answers with the same id, and adds the host to
`bridges.json`. The bridge saves the gateway in its `state.json`. Each enrollment is logged
on the gateway as a warning.

Enrolling a host that is already enrolled replaces its record, e.g. after a new token.
Any other host recorded at the same URL is dropped, as it is left from before (a
reinstall, or a host added by hand).

## The enrollment string and window

The string is `crm1@<gateway address>:<port>#<secret>`:

- **Address:** the gateway host's LAN address, by default the one its IPv4 default route
  uses (`--address` to give another). It must be a private, loopback or link-local IP
  address, without an IPv6 zone. `enroll` refuses to print a string unless something answers
  at that address and port; the gateway installed by `mcp-gateway setup` listens on IPv4
  only.
- **Port:** the one the gateway serves on, as `mcp-gateway setup` installed it (8766
  unless setup ran with `PORT=`); `--port` to give another.
- **Secret:** 96 random bits. The gateway keeps only its hash and expiry, in
  `enrollment.json` (mode 600).

The window lasts 30 minutes and takes any number of hosts. A new `enroll` replaces it,
so the previous string stops working. Three wrong strings from one address lock that
address out of the window; ten in all close it. Run `sudo mcp-gateway enroll` again for a
new string.

## Names and agent ids

A host's name is the host part of its agent ids: `mac/w1:p1` is agent `w1:p1` on the host
named `mac`. While the gateway has only one host, bare ids (`w1:p1`) are shown and
accepted; with several, an id without its host is refused as ambiguous.

- A name is a lowercase letter, then up to 31 lowercase letters, digits or `-`, like
  `mac` or `linux-box`.
- A host enrolls under its `AGENT_BRIDGE_NAME`. `agent-bridge setup` asks for it on the
  first setup, unless `--name` gives it, and offers the computer's hostname as a slug.
- Names are unique on a gateway. A taken name is refused, and `agent-bridge enroll` exits
  with 3: set another `AGENT_BRIDGE_NAME` and run it again. `agent-bridge setup` asks for
  another name itself.
- The gateway's name for the host is the one that counts. The bridge keeps a copy in
  `state.json` and updates it whenever the gateway answers with another, e.g. after
  `bridges rename` on the gateway host.

## After enrolling

Each agent-bridge changes its own record, with its own token, over the gateway's LAN port:

- **Address:** it reports its address on every start. The gateway asks `/info` there, and
  keeps a new address only once it answers with the same id. If the gateway can't be
  reached or refuses, agent-bridge logs how to enroll again and serves on.
- **Name:** `agent-bridge rename` (below).
- **Leaving:** `agent-bridge unenroll`, and `agent-bridge uninstall`, which runs it first.

A reinstalled gateway has no hosts: `agent-bridge check` then fails with "isn't enrolled"
and says how to enroll again. Enroll each host again with a new string.

## Rename a host

On the agent host, either:

```sh
agent-bridge setup --name linux-box   # renames on the gateway and saves AGENT_BRIDGE_NAME
agent-bridge rename linux-box         # renames on the gateway and in state.json only
```

When the gateway no longer has the host, or has another token for it, `agent-bridge rename`
says to enroll again. When the gateway can't be reached, or refuses for any other reason
than a taken name, it prints the `bridges rename` command to run on the gateway host
instead. Exit codes:
[agent-bridge configuration](agent-bridge/configuration.md).

Prefer `setup --name`: `agent-bridge enroll` sends `AGENT_BRIDGE_NAME`, so a host renamed
only on the gateway or with `agent-bridge rename` goes back to its old name when enrolled
again that way. Enrolling through `agent-bridge setup` keeps the gateway's name.

Renaming a host changes the ids of its agents. It doesn't rename the agents.

## Remove a host

On the agent host:

```sh
agent-bridge unenroll
```

It removes the host from the gateway, then the gateway from `state.json`; a gateway that
no longer has the host counts as done. When the gateway can't be reached or refuses for
another reason, `state.json` stays as it was and it prints the
`bridges remove` command to run on the gateway host. Exit codes:
[agent-bridge configuration](agent-bridge/configuration.md).

## Manage hosts on the gateway host

```sh
sudo mcp-gateway bridges add http://192.168.1.20:8765   # asks for its AGENT_BRIDGE_TOKEN
sudo mcp-gateway bridges list
sudo mcp-gateway bridges rename mac studio
sudo mcp-gateway bridges remove studio
```

- **`add`** takes any `http://` or `https://` URL with no path. It reads the token from an
  exported `AGENT_BRIDGE_TOKEN` (`sudo --preserve-env=AGENT_BRIDGE_TOKEN`), or asks for it
  without showing it; never from the command line. It asks the bridge's `/info` and takes
  the name from there, or from `--name`; when the bridge's own name can't name a host, it
  asks for `--name`. A URL already added is refused.
- **`list`** asks every host's `/info` at once (5 s at most), and shows each host's name,
  URL, platform, API and agent-bridge version; for a host that didn't answer, the ones it
  gave last and why it didn't answer.
- **`rename`** changes the name in `bridges.json`. The bridge learns it at its next start
  or `agent-bridge check`; its `AGENT_BRIDGE_NAME` stays as it was.
- **`remove`** drops the host. The bridge learns it at its next start, when its address
  report is refused, or at `agent-bridge check`.

The running gateway picks up each change before its next request.

A host added by hand doesn't report its address. When its address or token changes,
`bridges remove` it and `bridges add` it again.

## Hosts on a VPN

Enrolling and reporting an address are taken only from a caller on an IP address in a
private (10/8, 172.16/12, 192.168/16, fc00::/7), loopback or link-local range, and the
address given must be a plain `http://` URL with such an IP, so the gateway calls nothing
else. Calls through the tunnel are refused too (see [security-model.md](security-model.md)).
A VPN address outside these ranges, such as Tailscale's 100.64/10, is refused. Add such a
host on the gateway host with `bridges add`, which takes any `http://` or `https://` URL,
hostnames included:

```sh
sudo mcp-gateway bridges add http://100.101.102.103:8765
```

The same goes for a gateway host that reaches agent hosts only over a VPN, such as a VPS.
