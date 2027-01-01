# Install agent-tower on a machine

One script sets up and runs towers on any machine with Docker: `tower-install`. It asks a few questions, writes
everything into `~/towers`, starts the tower and checks it. It can give each tower its own Tailscale address, and
put the tower's MCP on the internet for Claude's connectors and the Claude phone app.

## Contents
- [Definitions](#definitions): the parts and their names.
- [Quick start](#quick-start): one tower in five minutes.
- [What it sets up](#what-it-sets-up): the files in `~/towers`, and what is yours to edit.
- [Tailscale, once per tailnet](#tailscale-once-per-tailnet): policy and key, in the admin console.
- [Tailscale per tower](#tailscale-per-tower): its address, who gets in, the browse relay.
- [Public MCP for Claude](#public-mcp-for-claude): the connector for claude.ai and the Claude app.
- [Several towers](#several-towers): one per project or account.
- [Move an existing tower](#move-an-existing-tower): `adopt`, keeping its volume.
- [Updates](#updates): the image, the tower code, the installer.
- [Turn things off](#turn-things-off): public off, Tailscale off, remove.
- [What is reachable from where](#what-is-reachable-from-where): the layers that keep the page private.
- [On EC2](#on-ec2): keep towers away from the instance role.
- [Troubleshooting](#troubleshooting): the usual failures.

## Definitions
- **Tower**: one agent-tower container with its own volume (logins, memory, sessions, repos), e.g. `work`.
- **Page**: the tower in your browser: tabs, Tower control, Chrome.
- **Tailscale node**: a small `tailscale/tailscale` container beside a tower (`work-ts`). It gives the tower its own
  address on your tailnet, `https://work.<tailnet>.ts.net`. It shares the tower's network but not its files, so the
  agents in the tower can't change what it serves or makes public.
- **Tailnet**: your Tailscale network: your devices and the towers' nodes.
- **Funnel**: Tailscale's way to make a node reachable from the internet. Only used for the public MCP.
- **Connector**: a remote MCP server added to your Claude account (claude.ai → Settings → Connectors). It shows up
  in the Claude app on every device you sign in on.

## Quick start
Needs Docker with the compose plugin, and curl.

```bash
docker run --rm ghcr.io/christian-swtpls/agent-tower-public installer > tower-install && chmod +x tower-install
./tower-install
```

(While the image is private: `docker login ghcr.io` first, with a GitHub token that has `read:packages`. The script is
also in the repo as `scripts/tower-install`.)

It asks for a name (default `work`) and whether the tower should get a Tailscale address. Then it pulls the image,
starts the tower, waits for the page and prints how to reach it:

```
Page on this machine:  http://127.0.0.1:8081  (user tower, password: TOWER_PASSWORD in ~/towers/env/work.env)
Page on your tailnet:  https://work.tail1234.ts.net  (no password: your Tailscale login)
MCP for Claude:        https://work.tail1234.ts.net/mcp
```

Open the page, start `claude` in the shell tab and log in. The tower's first-run guide (`~/work/CLAUDE.md` in the
tower) walks you through GitHub and the workspace seed.

Every question has an option, so the whole run can be scripted:

```bash
./tower-install --yes add work --public --allow you@example.com --authkey tskey-auth-… --seed acme/acme-tower:seed
```

`./tower-install --help` lists them all.

## What it sets up
Everything lives in `~/towers` (`--dir` or `TOWER_HOME` for another place):

| File | What | Edit? |
|---|---|---|
| `towers/NAME.conf` | what tower-install knows about a tower: ports, volume, Tailscale, public | no: use the commands |
| `env/NAME.env` | the tower's own settings and secrets (mode 600): password, seed, tokens; all options in [`docker/tower.env.example`](../docker/tower.env.example) | yes, then `./tower-install update` |
| `env/NAME-ts.env` | its Tailscale auth key, only until the node has joined (then emptied) | no |
| `tailscale/NAME.json` | what its Tailscale node serves | no |
| `compose.yaml` | all of it for `docker compose` (project `towers`); rewritten on every change | no |

Plain `docker compose` works in `~/towers` too (`docker compose ps`, `docker compose logs -f work`).

Each tower gets:
- the image (`ghcr.io/christian-swtpls/agent-tower-public:latest`, or `--image`);
- a volume `tower-NAME-home` for `/home/user`;
- its page on `127.0.0.1:PORT` (8081, 8082, …): on this machine only, with the password;
- browse's relay (OpenCode in your own Chrome) on `127.0.0.1:19988`, 19989, …: the same port outside and in;
- the `tower-net` network (172.30.0.0/24), shared by all towers, so one firewall rule covers them ([On EC2](#on-ec2)).

## Tailscale, once per tailnet
Only you can do this, in the [Tailscale admin console](https://login.tailscale.com/admin). The installer checks it
after a node joins and prints what is missing.

1. **DNS → HTTPS Certificates: Enable.** The nodes' https addresses need it.
2. **Access controls**: add a tag for towers, let it use Funnel, let your own devices reach towers, and nothing else:
   ```jsonc
   "tagOwners": { "tag:tower": ["autogroup:admin"] },
   "nodeAttrs": [ { "target": ["tag:tower"], "attr": ["funnel"] } ],
   "grants": [
     // your devices may reach the towers' page (443) and browse relays
     { "src": ["autogroup:member"], "dst": ["tag:tower"], "ip": ["443", "19988-19999"] },
     // your devices may reach each other as before (towers are tagged, not members, so this doesn't cover them)
     { "src": ["autogroup:member"], "dst": ["autogroup:member"], "ip": ["*"] }
   ]
   ```
   If your policy still has the default allow-all rule (`"src": ["*"]`), replace it: with it, towers could open
   connections to your devices. No rule should have `tag:tower` as its source. Funnel traffic is not affected by these
   rules.
   To share a tower with a colleague, add their login as a source for `tag:tower` (and `--allow` it, below).
3. **Settings → Keys → Generate auth key**: Reusable on, Ephemeral off, Tags `tag:tower`. Keep the `tskey-auth-…`:
   every tower on this tailnet can use it. An OAuth client secret with the `tag:tower` tag (`tskey-client-…`) works
   too and doesn't expire.

## Tailscale per tower
`./tower-install add NAME --tailscale` (or answer yes), or later `./tower-install tailscale NAME on`. It asks for the
key once; after the node has joined, its state stays in the volume `tower-NAME-ts` and the key is removed from disk.

What the tower then has:
- **Its address**: `https://NAME.<tailnet>.ts.net` (`--ts-name` for another name). Your tailnet's devices reach the
  page there; nothing else does.
- **Your Tailscale login instead of the password.** The node tells the tower who is visiting
  (`Tailscale-User-Login`), and the tower lets them in (`TOWER_AUTH=tailscale`, [`docker/auth-caddy.sh`](../docker/auth-caddy.sh)).
  `--allow you@example.com` (repeatable) lets in only those logins; without it, anyone your policy lets reach the
  tower. Everything else still needs the password: the port on this machine, and any other container.
- **The browse relay** on the same address, e.g. `work.<tailnet>.ts.net:19988`, for pairing your own Chrome.

## Public MCP for Claude
Claude's connectors don't connect from your phone but from Anthropic's cloud. They need an https address on port 443
that the internet can reach, and they sign in with OAuth. So the tower's node opens its port 443 to the internet with
Funnel, and the tower answers only the MCP there.

`./tower-install add NAME --public`, or later `./tower-install public NAME on`. The installer:
- turns on Funnel for the node's 443;
- tells the tower its public address (`agent-tower mcp-remote public https://NAME.<tailnet>.ts.net`), which the OAuth
  sign-in needs;
- waits for the public DNS record (up to ~10 min on the first run) and checks from the internet: the MCP's sign-in
  must answer, the page must not. If the page answers, it turns public off again at once.

Then connect Claude:
1. **Tower control → MCP → "Claude app and claude.ai"**: scan the QR code with your phone, or press **Add to Claude**.
   Claude opens with the tower filled in (rename it if you like): **Add**.
2. Press **Connect**. With Tailscale on that device, the tower asks "Allow?", signed in by your Tailscale login: tap
   **Allow**. Without Tailscale it shows a code such as `K7P-4QX` instead. That code appears on the same card in Tower
   control with an Approve button: approve it only if you just pressed Connect.
3. Done: ask Claude "what are my tower sessions doing?".

What connectors may do is Tower control → MCP → Allow: read + act, read only, or off. Laptop clients (Claude Desktop,
Cursor, Claude Code, …) don't need the public address: Tower control → MCP → Connect a client ([remote-mcp.md](remote-mcp.md)).
Any MCP client that only sends a header can use the public address with the tower token from that tab too.

## Several towers
`./tower-install add research`: its own page port, relay port, volume, env file, Tailscale address, connector and
approvals. Nothing is shared but the network. Each Tailscale node is one device on your tailnet and ~20 MB of RAM.
Towers can't share one public address under different paths: Claude ties the sign-in to the exact URL and its
endpoints sit at the address's root.

`./tower-install status` lists them all.

## Move an existing tower
A tower started another way (the repo's `compose.yaml`, an older setup) moves in with its volume, so logins, memory,
sessions and repos stay:

```bash
./tower-install adopt work            # finds the container compose calls "work"; or --container NAME
```

It takes the container's volume, its page and relay ports and its own settings (password, seed, tokens: everything in
its environment the image doesn't set), asks before removing the old container, then starts the tower from `~/towers`
and adds Tailscale if you ask for it. The old compose file and env file are no longer used. Open tabs come back by
themselves after the restart (Resume / reopen).

Moving from the older setups:
- **The host's own `tailscale serve` in front of port 8081**: the tower's own address replaces it. Once that works,
  remove the host's rule (`sudo tailscale serve reset`, or only the tower's path) so the page has one way in.
- **A Tailscale node inside the tower** (`agent-tower mcp-remote node setup`, or Tower control → MCP → Make
  reachable): `adopt` takes it over into the sidecar. It stops the old container, copies the node's state into the
  sidecar's volume `tower-NAME-ts`, and removes the tower's `start.d` link, so the old node never runs twice. The node
  keeps its name, address and tag, no auth key is needed, and Claude's connectors keep working (they are tied to that
  address). Public stays on if it was on. The old state stays in the tower's volume as
  `~/.local/share/tower-tailscale/state.in-sidecar`. Not with `--no-start`: the node moves in one go.

## Updates
- **Tower code** (most releases): inside the tower, `tower-update vX.Y.Z`. Running sessions survive.
- **A new image**: `./tower-install update` pulls it, recreates the towers whose image changed, and updates
  tower-install itself from the image. Open tabs come back after the restart.
- Releases and what needs a new image: [releasing.md](releasing.md).

## Turn things off
- `./tower-install public NAME off`: Funnel off; the page stays on your tailnet.
- `./tower-install tailscale NAME off`: no address; the page only on `127.0.0.1:PORT` with the password. Delete the
  device in the admin console if you won't turn it on again.
- Tower control → MCP → Revoke (one connection) or Allow: Off (every client).
- `./tower-install remove NAME`: stops it and forgets it; its volume and env file stay. `--purge` deletes them too.

## What is reachable from where
| From | Page | MCP |
|---|---|---|
| This machine (`127.0.0.1:PORT`) | password | tower token |
| Your tailnet (`https://NAME.<tailnet>.ts.net`) | your Tailscale login (`--allow`) | tower token or OAuth |
| The internet (only with `public on`) | 404 | OAuth sign-in, approved in Tower control |

Three layers keep the page off the internet:
1. **Funnel** is only on when you turn public on.
2. **The tower's Caddy** answers 404 to every request Funnel marks as public (`Tailscale-Funnel-Request`), except the
   MCP and its OAuth paths ([`docker/Caddyfile`](../docker/Caddyfile)).
3. **The sign-in**: a public request carries no Tailscale login, so even past layer 2 it would need the password.

The node runs in its own container, so the agents in the tower can't reach its controls (`tailscale funnel`, `serve`,
`logout`).

## On EC2
Towers shouldn't use the instance's IAM role. Block the metadata address for the towers' network, on the host:

```bash
sudo iptables -I DOCKER-USER -s 172.30.0.0/24 -d 169.254.169.254 -j REJECT
```

(Persist it with your distribution's iptables service.) Give towers their own credentials instead (`env/NAME.env`).

## Troubleshooting
- **`can't pull`**: the image is private: `docker login ghcr.io`.
- **The node doesn't join**: a wrong or used-up key (a non-reusable key works once). `./tower-install logs NAME-ts`.
  To start over: `./tower-install tailscale NAME off`, `docker volume rm tower-NAME-ts`, delete the device in the
  admin console, `./tower-install tailscale NAME on --authkey …`.
- **"not tagged tag:tower"**: the key has no tag, so the node signed in as you and the policy doesn't apply to it.
  Start over as above with a tagged key.
- **Claude says "Couldn't start sign-in"**: Claude's cloud can't reach the address. `./tower-install check NAME`:
  no public DNS record means Funnel isn't allowed for the tag or HTTPS is off; the sign-in not answering means the
  tower doesn't know its address (`./tower-install public NAME on` again).
- **The page asks for a password on the tailnet address**: your login isn't in `--allow`, or you came from a tagged
  device (tagged devices have no login).
- **The URL changed**: Claude can't edit a connector. Remove it and add it again.
- **Port**: Claude connects only on 443, which is why each tower gets its own node instead of a port.
