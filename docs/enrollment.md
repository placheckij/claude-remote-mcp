# Enrollment

How agent hosts join and leave the gateway.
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

## The host's name

A host enrolls under its `AGENT_BRIDGE_NAME`. Names are unique on a gateway: a taken name
is refused, and `agent-bridge enroll` exits with 3; set another `AGENT_BRIDGE_NAME` and run
it again. `agent-bridge setup` asks for another name itself. Enrolling again sends
`AGENT_BRIDGE_NAME` again, so it also sets the host's name on the gateway.

## After enrolling

agent-bridge reports its address to the gateway on every start. The gateway calls `/info`
there and keeps a new address only once it answers with the same id. If the gateway can't
be reached or refuses, agent-bridge logs how to enroll again and serves on.

A reinstalled gateway has no hosts: `agent-bridge check` then fails with "isn't enrolled"
and says how to enroll again. Enroll each host again with a new string.

## Leave the gateway

On the agent host:

```sh
agent-bridge unenroll
```

`agent-bridge uninstall` runs it first. It removes the host from the gateway, then the
gateway from `state.json`; a gateway that no longer has the host counts as done. When the
gateway can't be reached or refuses for another reason, `state.json` stays as it was and
it prints the `bridges remove` command to run on the gateway host. Exit codes:
[agent-bridge configuration](agent-bridge/configuration.md).

To add or remove a host from the gateway host instead (`bridges add`, `bridges remove`),
see [mcp-gateway configuration](mcp-gateway/configuration.md).

## Who may enroll

Enrolling and reporting an address are taken only from a caller on an IP address in a
private (10/8, 172.16/12, 192.168/16, fc00::/7), loopback or link-local range, and not
through the tunnel (see [security-model.md](security-model.md)). The address given must be
a plain `http://` URL with such an IP, so the gateway calls nothing else.
