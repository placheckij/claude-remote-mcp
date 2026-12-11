# Enrollment

How agent hosts join the gateway, how they are named, and how to rename or remove them.
Installing each side is in [mcp-gateway/install.md](mcp-gateway/install.md) and
[agent-bridge/install.md](agent-bridge/install.md); both setups run the steps below for you.

## How a host joins

1. On the gateway host, open an enrollment window:

   ```sh
   sudo mcp-gateway enroll        # --address and --port if the defaults are wrong
   ```

   It prints the string agent hosts enroll with and how long the window stays open.
   `mcp-gateway setup` opens one too once its checks pass.

2. On each agent host, with agent-bridge set up and running:

   ```sh
   agent-bridge enroll 'crm1@192.168.1.10:8766#…'
   ```

   `agent-bridge setup` asks for the string and runs this step itself.

agent-bridge sends the gateway its id, its address (`AGENT_BRIDGE_HOST` and
`AGENT_BRIDGE_PORT`), its token and its name (`AGENT_BRIDGE_NAME`). The gateway asks that
address's `GET /info`, checks that it answers with the same id, and adds the host to
`bridges.json`. The bridge saves the gateway in its `state.json`. Each enrollment is logged
on the gateway as a warning.

Enrolling a host that is already enrolled replaces its record, e.g. after a new token.
Any other host recorded at the same address is dropped, as it is left from before (a
reinstall, or a host added by hand).

## The enrollment string and window

The string is `crm1@<gateway address>:<port>#<secret>`:

- **Address:** the gateway host's LAN address, by default the one its default route uses
  (`--address` to give another). It must be a private, loopback or link-local IP address,
  without an IPv6 zone. `enroll` refuses to print a string unless something answers at that
  address and port; the gateway installed by `mcp-gateway setup` listens on IPv4 only.
- **Port:** 8766 by default (`--port`, or `MCP_GATEWAY_PORT` in the environment).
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
- A host enrolls under its `AGENT_BRIDGE_NAME`. `agent-bridge setup` asks for it and
  offers the computer's hostname, as a slug.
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
  reached, agent-bridge logs how to enroll again and serves on.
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

`agent-bridge rename` exits with 0 when renamed, 2 for a name that won't do, 3 for a taken
name, 4 when the gateway can't be reached, and 5 when the gateway renamed it but
`state.json` couldn't be saved. When the gateway can't be reached or refuses, it prints the
`bridges rename` command to run on the gateway host instead. A gateway that no longer has
the host is told to enroll it again.

Prefer `setup --name`: enrolling again sends `AGENT_BRIDGE_NAME`, so a host renamed only
on the gateway or with `agent-bridge rename` goes back to its old name then. When the
gateway refuses the new name or can't be reached, setup asks for an enrollment string
instead, as enrolling again renames it too.

Renaming a host changes the ids of its agents. It doesn't rename the agents.

## Remove a host

On the agent host:

```sh
agent-bridge unenroll
```

It removes the host from the gateway and the gateway from `state.json`. It exits with 0
also when the gateway can't be reached or refuses; it then prints the `bridges remove`
command to run on the gateway host. It exits with 1 only if `state.json` can't be read or
written.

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
  the name from there, or from `--name`; a name that doesn't fit is refused with a request
  for `--name`. A URL already added is refused.
- **`list`** asks every host's `/info` first (5 s at most), and shows each host's name,
  URL, platform, API and agent-bridge version, or why it didn't answer.
- **`rename`** changes the name in `bridges.json`. The bridge learns it at its next start
  or `agent-bridge check`; its `AGENT_BRIDGE_NAME` stays as it was.
- **`remove`** drops the host. The bridge learns it at its next start, when its address
  report is refused.

The running gateway picks up each change before its next request.

A host added by hand doesn't report its address. When its address or token changes,
`bridges remove` it and `bridges add` it again.

## Hosts on a VPN

Enrollment, and every address a bridge reports, takes only a plain `http://` URL with an IP
address in a private (10/8, 172.16/12, 192.168/16, fc00::/7), loopback or link-local range,
so the gateway calls nothing else. A VPN address outside them, such as Tailscale's
100.64/10, is refused. Add such a host on the gateway host with `bridges add`, which takes
any URL:

```sh
sudo mcp-gateway bridges add http://100.101.102.103:8765
```

The same goes for a gateway host that reaches agent hosts only over a VPN, such as a VPS.

## Who may call the enrollment routes

The gateway answers `POST /enroll` and a bridge's own `/bridges/{id}/…` routes only to
callers on a private, loopback or link-local address, and only without the
`CF-Connecting-IP` or `CF-Ray` header that anything through the tunnel carries; everyone
else gets `404`. The tunnel doesn't publish these routes either. Enrolling needs the
window's secret; changing a record needs that host's token. The defence layers are in
[security-model.md](security-model.md).
