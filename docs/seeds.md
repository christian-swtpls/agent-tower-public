# Seeds: one tower image, many projects

The tower image is the same for every project. A **seed** turns a fresh tower into "the X project": it clones the
project's repos, links its skills, writes the workspace guide and imports a starting memory, so the first Claude
opened in `~/work` already knows the project.

## What a seed is

A folder in any GitHub repo (`TOWER_SEED=org/repo[:path][@ref]`, where `ref` is a branch or tag to pin or follow), or a folder mounted into the container (`TOWER_SEED=/opt/seed`). Only `tower-seed.toml` is required.

```
<repo>/<folder>/
├── tower-seed.toml   # the recipe
├── CLAUDE.md         # the workspace guide → ~/work/CLAUDE.md (read by Claude at every start in ~/work)
├── memory/           # starting memory (MEMORY.md index + one file per fact) → imported once
└── HANDOVER.md       # optional: what is in flight, for moving existing work into a tower
```

```toml
claude_md = "CLAUDE.md"
memory = "memory"

[git]                     # optional commit identity
name = "Jane Doe"
email = "jane@acme.com"

[[repos]]                 # cloned to ~/work/<name> if missing (dir = "..." to rename)
repo = "acme/backend"
ref = "develop"           # optional: branch or tag to clone
skills = ".claude/skills" # optional: link the repo's own skills (glob allowed, e.g. "services/*/.claude/skills")
workflows = "workflows"   # optional: link the repo's Dagu workflows, the *.yaml in that folder (docs/dagu.md)

[[skills]]                # a skill repo: cloned to ~/work/<name> (or the [[repos]] clone is reused) and kept updated
repo = "acme/claude-skills"
path = "plugins/*/skills" # optional glob; default skills/ (or the repo root)
ref = "v3"                # optional branch or tag

[[plugins]]               # a Claude plugin marketplace: added and its plugins installed (user scope)
marketplace = "acme/claude-plugins"
install = ["*"]           # or a list of plugin names
auto_update = true        # sets extraKnownMarketplaces.<name>.autoUpdate in ~/.claude/settings.json
```

Every folder with a `SKILL.md` directly under a matched path is linked into `~/.claude/skills` and `~/.codex/skills`,
so Claude started in `~/work` (above the repos) sees repo skills too. Use `[[plugins]]` rather than linking for
plugins that run their own scripts (`${CLAUDE_PLUGIN_ROOT}`): those only work installed as plugins.

### Rules

- **Declarative.** A seed says what to clone, link and install; it never runs commands of its own. But plugins,
  hooks and MCP servers are code, and the seed's guide tells Claude what to do, so **trusting a seed means trusting
  its repos**. Only use seeds from repos you would let run code in your tower.
- **Never overwrite.** Existing clones are never reset: a clone with local changes is skipped, and only
  fast-forwards happen. A skill link that points somewhere else (another repo's skill with the same name) is kept,
  with a warning. Settings are merged: keys already set stay as they are.
- **What updates hourly.** The seed, `[[skills]]` repos (moved to their `ref`), `[[repos]]` that have a `skills`
  or `workflows` key (fast-forwarded only when clean and still on their branch; a branch the user switched to is left alone),
  skill and workflow links, and plugin marketplaces (plugins added to the marketplace get installed). Plain `[[repos]]` are only
  ever cloned, never updated: they are the user's working copies.

What goes where:

| Where | What |
|---|---|
| Seed `CLAUDE.md` | what the project is, what each `~/work` folder holds, first-session steps (access checks, extra logins, read the handover), environment, working rules |
| Seed `memory/` | preferences, safety rails, standing decisions |
| Each repo's own `CLAUDE.md` | how to work in that repo (loads when Claude works there) |
| A repo's `.claude/skills` (`skills = ...`) | how-tos tied to that repo's scripts |
| Skill repos and plugin marketplaces | how-tos used across repos; plugins with their own scripts, hooks or MCP servers |
| The tower, once per person | logins: Claude, GitHub, cloud CLIs, all in the 🌐 Chrome tab |
| Never | secrets or tokens |

A starting point to copy: [`templates/project-tower/`](../templates/project-tower/).

## How a tower uses it

1. **First start.** `~/work` holds only the first-run guide ([`docker/first-run.md`](../docker/first-run.md)). A
   Claude opened there walks the user through the GitHub login: Claude starts the login itself in a tmux window and
   opens the page in the 🌐 Chrome tab, where every sign-in happens.
2. **Seed.** With `TOWER_SEED=org/repo[:path]` in the tower's env file, the entrypoint applies it within a minute of
   the GitHub login (`tower-seed org/repo[:path][@ref]` does the same by hand). It clones missing repos (never
   touches existing ones), links skills, installs plugins, replaces `~/work/CLAUDE.md` with the seed's guide, imports memory once (never
   overwriting) and sets the git identity.
3. **First session.** Claude restarted in `~/work` loads the guide and memory and runs the guide's first-session
   steps (for example: check access, cloud logins, read the handover, ask which workstream to continue).
4. **Updates.** Every hour the seed, its skill repos and plugin marketplaces are updated and the guide is
   refreshed, so changes you push reach every tower that uses the seed (see "What updates hourly" above). Memory flows one way: what a tower's Claude learns stays in that tower.

## Sharing with other people

Ship one image for everyone and one small starter repo per project:

```
acme-tower/
├── compose.yaml      # image ghcr.io/<owner>/agent-tower:vX, port, volume, TOWER_SEED=acme/acme-tower:seed
├── .env.example      # TOWER_PASSWORD=...
├── README.md         # clone, cp .env.example .env, docker compose up -d, open http://localhost:8081
└── seed/             # the seed
```

What has to be true:
- **The image is pullable**: the package is public, or each person has been given access to it.
- **They can reach the repos**: the seed clones as *them*, so they need GitHub access to the seed, project and skill
  repos. Access stays per person.
- **No secrets in a seed**: everyone logs in with their own accounts.
- **Pin a release tag** (`v0.2`, published by CI on tags) so you decide when people update. Seeds, skill repos and
  repos take a `ref` too.

Start from [`templates/project-tower/`](../templates/project-tower/): copy it into a new repo, fill in `seed/` and the
README, set the image in `compose.yaml`, push, share. Its compose file mounts `seed/` into the container and sets
`TOWER_SEED=/opt/seed`: seeds can be a local folder as well as `org/repo[:path]`.

## Updating a running tower

| What changed | How it reaches a tower | Sessions |
|---|---|---|
| Seed, guide, skill repos, plugins | hourly, and on every `claude` / `codex` start (at most every 5 min, waits up to 5 s) | keep running |
| agent-tower code (page, window bar, dashboard, hooks, tower-seed) | follows the newest release by itself (hourly, `tower-update --auto`); `docker exec <tower> tower-update vX` pins it to vX (`tower-update latest` follows again); `--follow off` stops it; `TOWER_REF=vX` in the env file wins | keep running: only the changed services restart, never tmux or Chrome |
| Python dependencies, entrypoint, system packages, Chromium | a new image: `docker compose pull && docker compose up -d` | end (files and logins stay in the volume) |

`tower-update --status` shows which code runs, `tower-update --rollback` goes back to the image's. Live code built on
an older image is dropped when the container starts, so a new image always wins.
