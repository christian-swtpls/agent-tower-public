# agent-tower in Docker: plan

Status (2026-12-05): phase 1 done (image, compose, CI, GHCR on tags), plus workspace seeds and the first-run guide. Since then: v0.4 hot rollout (`tower-update`, services via `svc.sh`, skills refreshed on agent start), v0.5.1 Google Chrome on amd64 and the CI cleanup fix. How to release: `docs/releasing.md`.
([seeds.md](seeds.md)). Next: phase 2.

Goal: anyone runs `docker compose up` and gets the whole setup in the browser: tmux tabs, prompt tabs,
Resume, the Tower dashboard and a Chrome the agents drive. One tower per account (profile), each with its
own port and volume, so accounts share nothing. Inside a tower, Claude tabs can run in restricted sandboxes.
The dev-box install (systemd, `browser/install.sh`) keeps working from the same code.

```
host (needs only Docker)
├── tower-work      :8081   tmux · web view · tabs · Tower · Caddy · Xvfb+Chromium   volume work-home
├── tower-research  :8082   same, nothing shared                                     volume research-home
│   └── per tower (phase 3):
│       ├── launcher    the only holder of the Docker socket; start / attach / remove
│       └── sandbox-*   one per tab: Claude or Codex, restricted, optional own Chrome
```

## Phases (one PR each)

1. **Tower image and compose file** (this PR). `docker/Dockerfile`, `docker/entrypoint.sh`, `compose.yaml`,
   CI smoke test and GHCR publish (amd64 + arm64). Sign-in by password; Chromium on Xvfb streamed by the
   existing Chrome tab. Done when `docker compose up` gives working tabs, prompt tabs, Resume, Tower, Chrome.
2. **Reporting over the network.** `agent-tower serve`: `POST /hook` and the MCP over streamable HTTP;
   `agent-tower hook --url`. Local mode stays the default. Done when a Claude in another container shows up
   in the Tower with status, tasks and context %.
3. **Launcher and sandboxed tabs.** Today's box-tab code moves into a launcher with a narrow API; it alone
   builds `docker run`: cap-drop ALL, no-new-privileges, CPU/memory limits, no host mounts, no Docker socket,
   EC2 metadata (169.254.169.254) blocked. `tower-attach <id>` connects a tmux tab. Sandbox base image with
   Claude, Codex, git, gh, uv, node; hooks and MCP pointed at the tower. Sandbox becomes the default tab
   type. Links for dev servers inside a sandbox: `/box/<id>/<port>/`.
4. **Chrome per sandbox** (`chrome = true` per box): Xvfb + Chromium inside the sandbox, its Claude drives it,
   the tower shows it as "🌐 Chrome · <box>". ~300-500 MB each, so off by default.
5. **Egress allowlist** (optional, per box): proxy allowing only the Anthropic API, GitHub, package registries.

## Decisions

- Docker access through a launcher, never the raw socket in the tower (that is root on the host).
- Separation between accounts = separate towers (containers + volumes), not profiles inside one app.
- Friends: password on a localhost port by default; `TOWER_AUTH=none` only behind something else.
- The dev box stays on systemd for now.

## Known limits of phase 1

- tmux sessions don't survive a container restart (Resume brings conversations back).
- Each tower needs a one-time `claude login` (or `ANTHROPIC_API_KEY`) and its own Chrome logins.
- Chromium runs without its own sandbox (Docker's seccomp profile blocks it); the container is the boundary.
- Box tabs (`boxes.toml`) don't work inside the tower until phase 3.
