# Your tower from the Claude phone app

Use a tower from the Claude app on your phone, or from claude.ai, through a custom connector. You set it up once per
tailnet and once per tower; after that, each new connection only needs your approval in Tower control.

## Contents
- [Definitions](#definitions): the parts and their names.
- [How it works](#how-it-works): why it needs a public address, and what is public.
- [Once per tailnet](#once-per-tailnet): Tailscale policy and an auth key, in the admin console.
- [Per tower](#per-tower): one compose block and one command on the host.
- [Connect Claude](#connect-claude): add the connector and approve it.
- [Several towers on one machine](#several-towers-on-one-machine): one address each.
- [Without access to the host](#without-access-to-the-host): a stopgap, and its risk.
- [Turn it off](#turn-it-off): stop, revoke, remove.
- [Troubleshooting](#troubleshooting): the usual failures.

## Definitions
- **Tower**: an agent-tower container, a service in `compose.yaml` (e.g. `work`).
- **Sidecar**: a small `tailscale/tailscale` container beside the tower (`work-mcp`). It is a Tailscale node of its own
  with a public address: `https://work-mcp.<tailnet>.ts.net`.
- **Funnel**: Tailscale's way to make a node's port reachable from the internet. Here it covers the sidecar's 443 only.
- **Connector**: a remote MCP server added to your Claude account (Settings → Connectors). It shows up in the
  Claude app on every device you sign in on.
- **Connection**: one connector you approved. Tower control → MCP lists connections and can revoke each one.

## How it works
Claude's connectors don't connect from your phone. They connect from Anthropic's cloud, so the tower needs an
https address on port 443 that the internet can reach, and they sign in with OAuth. Your tailnet alone can't serve
that.

```
Claude app / claude.ai ──► Anthropic's cloud ──► https://work-mcp.<tailnet>.ts.net (Funnel, sidecar)
                                                     │ only /mcp and its sign-in paths
                                                     ▼
                                              the tower (127.0.0.1:8080) ──► MCP server (mcp_remote.py)
```

Three layers keep the rest of the tower private:
1. **The sidecar** forwards only `/mcp`, `/authorize`, `/token`, `/register`, `/revoke` and the two
   `/.well-known/oauth-*` documents ([`docker/tailscale-serve.json`](../docker/tailscale-serve.json)). Any other path
   gets 404 from Tailscale itself.
2. **The tower's Caddy** answers 404 to every public request (Funnel marks them) except those paths.
3. **The sign-in**: a new connection gets a token only after you approve its code in Tower control → MCP. Only
   Claude's own callback may register. ([docs/remote-mcp.md](remote-mcp.md))

The sidecar shares the tower's network but not its files. The agents in the tower can't change what is public or
use the sidecar's tailnet identity. And because the sidecar is a tagged node, the policy below stops it from opening
connections to your other devices.

## Once per tailnet
In the [Tailscale admin console](https://login.tailscale.com/admin):

1. **DNS → HTTPS Certificates: Enable.** Funnel needs it.
2. **Access controls**: add the tag, let it use Funnel, and make sure it can't reach your devices:
   ```jsonc
   "tagOwners": { "tag:tower-mcp": ["autogroup:admin"] },
   "nodeAttrs": [ { "target": ["tag:tower-mcp"], "attr": ["funnel"] } ],
   // Your devices may reach everything; tagged nodes (the sidecars) are not members, so they reach nothing.
   // If your policy still has the default allow-all rule (src "*"), replace it with this one:
   "grants": [ { "src": ["autogroup:member"], "dst": ["*"], "ip": ["*"] } ]
   ```
   Funnel traffic is not affected by these rules: the sidecars still receive it.
3. **Settings → Keys → Generate auth key**: Reusable on, Tags `tag:tower-mcp`, Ephemeral off. Keep the
   `tskey-auth-…` key: every tower on this tailnet uses the same one.

## Per tower
On the host, in this repo:

1. `compose.yaml` already has `work-mcp` for the `work` tower. For another tower, copy the commented
   `research-mcp` block (see [below](#several-towers-on-one-machine)).
2. Run:
   ```bash
   TS_AUTHKEY=tskey-auth-… scripts/tower-phone up work
   ```
   The script:
   - writes the key to `docker/work-mcp.env` (mode 600, not committed);
   - starts the sidecar (`docker compose --profile phone up -d work-mcp`);
   - tells the tower its public address (`agent-tower mcp-remote public https://work-mcp.<tailnet>.ts.net`);
   - waits for the public DNS record, then checks from the internet that the sign-in answers and the tower's page
     doesn't;
   - prints the connector URL.

   Next time, `scripts/tower-phone up work` is enough: the key is in the env file. A plain `docker compose up -d`
   leaves the sidecars off. To start them with everything, use `docker compose --profile phone up -d`, or put
   `COMPOSE_PROFILES=phone` in `.env`.

`scripts/tower-phone status work` shows the sidecar, the address and the tower's MCP. `scripts/tower-phone check work`
reruns the internet check.

## Connect Claude
1. On claude.ai or in the Claude app: **Settings → Connectors → Add custom connector**. Give it a name
   (e.g. "Work tower") and the connector URL `https://work-mcp.<tailnet>.ts.net/mcp`, then Add.
2. Press **Connect**. Your browser shows a code such as `K7P-4QX`, and the tower sends you a notification.
3. In the tower: **Tower control → MCP**. The same code waits there. Approve it only if you just pressed Connect
   and the codes match.
4. Done. Connectors belong to your Claude account, so it's in the Claude app on your phone too. Ask "what are my
   tower sessions doing?".

What the connector may do is Tower control → MCP → Allow: read + act (default), read only, or off. That applies to
every client. Revoke a single connection in the "Claude app and claude.ai" card.

## Several towers on one machine
Each tower gets its own sidecar and so its own address, connector, tokens and approvals. They can't share one
address under different paths, because Claude ties the sign-in to the exact URL and its endpoints sit at the
address's root.

For a tower `research`, add this next to it in `compose.yaml`, plus `research-mcp-state:` under `volumes`:

```yaml
  research-mcp:
    <<: *tower-mcp
    network_mode: service:research
    env_file: [{path: docker/research-mcp.env, required: false}]
    environment: {<<: *tower-mcp-env, TS_HOSTNAME: research-mcp}
    volumes: ["./docker/tailscale-serve.json:/config/serve.json:ro", "research-mcp-state:/var/lib/tailscale"]
```

Then run `TS_AUTHKEY=tskey-auth-… scripts/tower-phone up research`; you can reuse the same key. If the block is
missing, the script prints it with the names filled in. Each sidecar is one tailnet device and about 20 MB of RAM.

## Without access to the host
When you can't change `compose.yaml` or run commands on the host, the tower can run Tailscale itself. This is a
stopgap: the agents in that tower can reach that Tailscale and could change what is public. It also signs in as you,
not as a tagged node, unless you use the tagged key.

```bash
T=~/.local/share/tower-tailscale; mkdir -p $T/bin $T/state
# tailscale + tailscaled from https://pkgs.tailscale.com/stable/ into $T/bin, then:
$T/bin/tailscaled --tun=userspace-networking --statedir=$T/state --socket=$T/tailscaled.sock --port=0 &
$T/bin/tailscale --socket=$T/tailscaled.sock up --hostname=tower-mcp --auth-key=tskey-auth-…   # or sign in via the link
for p in /mcp /authorize /token /register /revoke /.well-known/oauth-authorization-server /.well-known/oauth-protected-resource; do
  $T/bin/tailscale --socket=$T/tailscaled.sock funnel --bg --set-path $p http://127.0.0.1:8080$p
done
agent-tower mcp-remote public https://tower-mcp.<tailnet>.ts.net
```

It doesn't start again after a container restart. Move to the sidecar when you can, then remove this node in the admin
console.

## Turn it off
- `scripts/tower-phone down work`: the sidecar stops and the address stops answering.
- Tower control → MCP → Revoke: one connection's tokens stop at once.
- Tower control → MCP → Allow: Off: the MCP refuses everything, for every client.
- Remove the device in the Tailscale admin console to drop the address for good.

## Troubleshooting
- **Claude says "Couldn't start sign-in"**: Claude's cloud can't reach the address. Run `scripts/tower-phone check`:
  - no public DNS record: Funnel isn't allowed for the tag (policy, step 2), or HTTPS is off (step 1);
  - discovery not 200: the tower doesn't know its address (`scripts/tower-phone status`).
- **The URL changed** (a new sidecar name): Claude can't edit a connector. Remove it and add it again.
- **No code shows up in Tower control**: the MCP tab reloads every few seconds. If the phone page says "no longer
  open", the 10 minutes ran out, so press Connect again.
- **Port**: Claude connects only on 443. An address like `https://host:8443/mcp` is refused, which is why each tower
  gets its own node instead of a port.
