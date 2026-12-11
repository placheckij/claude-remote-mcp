# Operating mcp-gateway

Day-to-day commands for a gateway installed with `mcp-gateway setup`
([install.md](install.md)). It runs as two systemd services: `mcp-gateway`, the MCP
server, and `cloudflared-claude-remote`, the Cloudflare Tunnel. Commands here use the
default tunnel name, `claude-remote`; with another `TUNNEL_NAME`, that name replaces it in
the tunnel's files and its `cloudflared-<name>` service.

For upgrades, see [upgrading.md](../upgrading.md). For agent hosts (adding, renaming,
removing, a new URL or token), see [enrollment.md](../enrollment.md).

## Status

```sh
systemctl status mcp-gateway cloudflared-claude-remote
sudo mcp-gateway --version            # the version the service runs
sudo mcp-gateway bridges list         # the agent hosts
curl -i -X POST https://mcp.example.com/mcp   # through the tunnel: answers 401 without a token
```

## Logs

```sh
journalctl -u mcp-gateway -u cloudflared-claude-remote -f
journalctl -u mcp-gateway -p err      # mcp-gateway's errors only
```

mcp-gateway's lines start with their level (`WARNING:`, `ERROR:`) and reach the journal
with that priority, so `-p err` lists its errors. uvicorn's own lines, such as
`Exception in ASGI application`, are stored at info and don't show there.

## Stop, start, restart

Stopping the tunnel alone takes the connector offline; claude.ai then gets an error from
Cloudflare.

```sh
# Take it offline: stop the tunnel (and the server); they start again at boot
sudo systemctl stop cloudflared-claude-remote mcp-gateway

# Keep it offline across reboots too
sudo systemctl disable --now cloudflared-claude-remote mcp-gateway

# Back online
sudo systemctl enable --now mcp-gateway cloudflared-claude-remote

# Restart, e.g. after editing /etc/mcp-gateway/env by hand
sudo systemctl restart mcp-gateway cloudflared-claude-remote
```

A restart keeps the connectors signed in; a sign-in that was in progress is lost and
starts again from the Claude app. mcp-gateway runs as one process only: don't start a
second one on the same state folder (see [oauth.md](oauth.md)).

## Rotate the passphrase

The passphrase is typed on the sign-in page when the connector is added. Re-run setup
with one of:

```sh
ROTATE_PASSPHRASE=1 mcp-gateway setup   # generates a new one and prints it
```

```sh
# your own, read without echoing
IFS= read -rsp 'Passphrase: ' MCP_GATEWAY_OAUTH_PASSPHRASE && export MCP_GATEWAY_OAUTH_PASSPHRASE && echo
mcp-gateway setup
```

Passing both fails the run. A chosen passphrase must be 16+ characters from letters,
digits, spaces and `. _ ~ + / = : , ! ? @ # % ^ & * ( ) -`, and can't start or end with a
space. To read the current one: `sudo grep PASSPHRASE /etc/mcp-gateway/env`.

A new passphrase only guards the next sign-in: connectors already signed in stay signed
in. To sign them out as well, see the next section.

## Sign connectors out

Stop the service, delete `oauth.json` and start it again, in that order: a running
gateway writes the file back from memory on its next save.

```sh
sudo systemctl stop mcp-gateway && sudo rm -f /var/lib/mcp-gateway/oauth.json && sudo systemctl start mcp-gateway
```

Every connector then has to sign in again with the passphrase. Token lifetimes and
revocation are in [oauth.md](oauth.md).

## Change the hostname

Re-run setup with the new hostname:

```sh
PUBLIC_HOST=mcp2.example.com mcp-gateway setup
```

1. setup creates a DNS record for it in the zone picked at the first Cloudflare login.
   For a hostname in another domain, first `sudo rm /etc/cloudflared/cert.pem`, so setup
   logs in again and you can pick that zone.
2. Delete the old record in the Cloudflare dashboard (your domain → DNS → Records).
3. In claude.ai, remove the connector and add it again with `https://<new host>/mcp`.

## Uninstall

```sh
# 1. Stop and remove both services
sudo systemctl disable --now cloudflared-claude-remote mcp-gateway
sudo rm /etc/systemd/system/mcp-gateway.service /etc/systemd/system/cloudflared-claude-remote.service
sudo systemctl daemon-reload

# 2. Delete the tunnel at Cloudflare (it must have no running connections, hence step 1)
sudo TUNNEL_ORIGIN_CERT=/etc/cloudflared/cert.pem cloudflared tunnel cleanup claude-remote
sudo TUNNEL_ORIGIN_CERT=/etc/cloudflared/cert.pem cloudflared tunnel delete claude-remote

# 3. Remove the code, configuration, tokens (also the agent-bridges' tokens in
#    bridges.json) and tunnel credentials
sudo rm -rf /opt/mcp-gateway /etc/mcp-gateway /var/lib/mcp-gateway
sudo rm -f /usr/local/bin/mcp-gateway /etc/cloudflared/claude-remote.json /etc/cloudflared/claude-remote.yml

# 4. Remove the service user and the tool
sudo userdel mcp-gateway
uv tool uninstall claude-remote-mcp-gateway
```

Then:

- **DNS:** `tunnel delete` leaves the hostname's CNAME behind. Delete it in the
  Cloudflare dashboard. Otherwise a reinstall sets up and starts everything else, then
  fails its checks with status 1 and prints the `--overwrite-dns` command that points the
  record at the new tunnel.
- **Agent hosts:** a reinstalled gateway has none; enroll each again
  ([enrollment.md](../enrollment.md)).
- **claude.ai:** remove the custom connector (Customize → Connectors; on Team and
  Enterprise, an Owner removes it in Organization settings → Connectors).
- **Cloudflare Access**, if you set it up ([install-by-hand.md](install-by-hand.md)):
  delete the application and the service token in Zero Trust.
- **Only if nothing else on the host uses them:** the Cloudflare login cert, the
  `cloudflared` user, cloudflared itself, and root's uv and its cache. setup reuses a
  `cloudflared` user that already exists, so first check that no other service runs as
  it: `ps -u cloudflared` and `grep -rl '^User=cloudflared' /etc/systemd/system` should
  find nothing.

  ```sh
  sudo rm -f /etc/cloudflared/cert.pem
  sudo rmdir /etc/cloudflared /root/.cloudflared   # only removed if empty
  sudo userdel cloudflared
  sudo apt-get remove cloudflared
  sudo rm /etc/apt/sources.list.d/cloudflared.list /usr/share/keyrings/cloudflare-main.gpg
  sudo rm -rf /root/.cache/uv
  sudo rm /usr/local/bin/uv /usr/local/bin/uvx
  ```

  Treat the cert like a password while it exists: it can create tunnels and DNS records
  in that zone.
