# Releasing the tower image

Read this before you tag a release or change `docker/Dockerfile` or `.github/workflows/docker.yml`.

## Does this change need a release at all?

| Change | How it reaches running towers | Release? |
|---|---|---|
| Seed, guide, skills, plugins (a seed repo) | `tower-seed --update`: hourly and on each `claude`/`codex`/`opencode` start | no |
| Tower code: `browser/`, `src/`, `docker/Caddyfile`, `tower_seed.py`, `tower_update.py`, `tower-link`, `first-run.md`, `agent-wrapper.sh` | tag; seeded towers follow the newest release by themselves within the hour (`tower-seed --update` runs `tower-update --auto`), others need `tower-update vX` (or `TOWER_REF`); restarts only changed services, sessions survive | tag only (the image need not change for running towers) |
| `entrypoint.sh`, `run-forever.sh`, `dagu.sh`, `dagu.Caddyfile`, `tmux.conf`, `Dockerfile`, system packages, browsers | the next image; running towers still get the tower code of the same release, and `tower-update` names the changed start-up files it left out | yes |
| `pyproject.toml`/`uv.lock`, `svc.sh`, `tool-shim.sh`, a higher `docker/image-level` | a new image; recreating the container ends running sessions (files and logins stay in the volume). Until then `tower-update` refuses this version **and every later one** | yes, and tell users |

`tower-update` refuses a version whose code can't run on the running image, so it is safe to try.

**What is waiting, per tower:** Tower control's Tower card (or `tower-update --plan`, JSON) shows both kinds apart:
*Code update* lists the newest release's changes to tower code (sessions keep running; its button runs
`tower-update latest`, which also turns following releases back on), and *Image* lists the commits that only a new
image brings, with the files they touched, marked **required** (a blocking file: tower-update refuses newer releases)
or **optional**, and whether CI has published that image yet. A tower pinned to a tag or branch says so.

**Raise `docker/image-level` by one when tower code needs something only a new image has**: a file the new
`entrypoint.sh` writes and the `Caddyfile` imports, say, or a new system package. Nothing else tells running towers.
If the code can check for it and do without, do that instead: raising the level stops updates on every tower until
someone recreates its container.

Images before `agent-wrapper.sh` ran the live copy keep their own wrapper until the next image. Towers whose
`tower-update` is from before this rule still refuse any start-up change. Run the new one once, inside the tower:
`tower-update master; python3 ~/.local/share/agent-tower/code/docker/tower_update.py master` (the first fetches it).

## How to release

1. Merge to `master`. CI releases it: when `smoke` (builds the image and runs it) is green, the `release` job pushes
   the next patch tag (`v0.7.1` → `v0.7.2`) and `publish` builds the image for it in the same run.
   - Put `[no release]` in the merge commit message to skip (docs-only changes, say).
   - A minor or major version is still a hand-pushed tag: `git tag v0.8.0 && git push origin v0.8.0` on a green
     `master` commit. The next merge then continues from it (`v0.8.1`).
2. CI publishes `ghcr.io/<owner>/agent-tower:vX.Y.Z` and `:latest` for amd64 and arm64. It takes 20–40 min: arm64 is
   built under emulation. The tag exists as soon as `release` finishes, so `tower-update vX.Y.Z` (code-only changes)
   works before the image is out.
3. Towers follow it by themselves: `tower-update --auto` (hourly, from `tower-seed --update`) switches to the newest
   `vX.Y.Z` tag when it moved. A manual `tower-update vX` pins the tower to vX, `--rollback` turns following off, and
   `tower-update latest` (or `--follow latest`) follows releases again. `TOWER_REF` in the env file wins over all of it. A release that needs a new image is refused, as with a manual update.
4. For image changes, pull it where towers run (`docker pull ghcr.io/<owner>/agent-tower:vX.Y.Z`), then recreate each tower that should
   move (`docker compose up -d` with the new tag in `compose.yaml`/`TOWER_IMAGE`).

## browse (OpenCode in the user's own Chrome)

The image pins `browse` (`BROWSE_VERSION` in `docker/Dockerfile`, auto-update off); the extension in the user's Chrome
updates itself from the Chrome Web Store. They speak a protocol version (3 on 0.5.2): while it matches, a newer
extension works with an older relay. `agent-tower doctor --browse` says when npm has a newer browse, and the My Chrome
panel says when the two stop matching (and which side to update).

To raise it: set `BROWSE_VERSION` to the npm version (`npm view @opencode/browse-linux-x64 version`), merge (CI builds the
image), recreate the towers. Pairings stay (they live in the volume: `~/.local/share/browse`, `~/.local/state/browse`).
Check with `agent-tower doctor --browse --open`. Until the image is out, a tower can run the new binary from
`~/.local/bin/browse` (it wins on PATH) and restart the relay.

## Rules learned the hard way

- **Two quick merges can tag out of order.** Each merge's run releases after its own smoke; the later merge's run can
  finish first. `release` now skips a commit that the newest tag already contains. The image can race too (`publish` runs
  up to 90 min): `:latest` is moved by a last `latest` job, to the newest `vX.Y[.Z]`
  tag whose image exists (prereleases such as `v1.0.0-rc1` never become latest). Before that, v0.7.251 pointed at
  #218's commit, after v0.7.250 already had #218 and #220, so towers following "latest" lost #220 until the next
  merge.

- **Never build the image on a shared or busy machine.** CI builds; machines pull. A local `docker build` costs CPU and
  ~5 GB of disk, and its result can differ from CI (next point).
- **Plain `docker build` leaves `TARGETARCH` empty** (only buildx sets it). Use `dpkg --print-architecture` inside
  `RUN` for anything that must differ per architecture. A local build once shipped Chromium instead of Google Chrome
  this way.
- **A tag pushed with `GITHUB_TOKEN` starts no workflow run.** That is why `publish` runs in the `master` run after
  `release` instead of in a run for the tag.
- **No automatic package cleanup.** A multi-arch release is several GHCR package versions (one index and one manifest
  per platform). `actions/delete-package-versions` with "keep the N newest" deleted platform manifests of the release
  it had just pushed and broke every tag (`latest`, `v0.2`–`v0.4`). Delete old versions by hand in the package
  settings, never the newest release's.
- **`provenance: false`** keeps a release to the index and its platform manifests (no attestation manifests).
- **Pulling a private package needs `read:packages`**: `gh auth refresh -h github.com -s read:packages`, then
  `gh auth token | docker login ghcr.io -u <user> --password-stdin`.
- **The browser is Google Chrome on amd64 and arm64** (`tower-browser`; arm64 had Chromium before Google shipped Chrome
  for Linux arm64). `smoke` runs on both architectures and fails if it is anything else.
  Debian's Chromium cannot sign in to a Google account (no API keys); while its browser sign-in is on, it signs Google
  websites out at every start, so the image sets the `BrowserSignin: 0` policy for Chromium. Google Chrome signs in and
  syncs passwords and bookmarks normally. A profile carried over from Chromium keeps the name "Your Chromium" until
  renamed (Customize profile).
- **Restart a service by its pid file** (`$TOWER_STATE/<service>.pid`), never `pkill -f`: the supervisor's command line
  contains the same words, and killing it leaves the service down.

## Open improvements

- **Publish amd64 first** (a separate job or a second `build-push-action` step), arm64 afterwards: amd64 machines get
  the image in ~5 min instead of 20–40.
- **Native arm64 runners** instead of emulation (fast; may cost money for private repos).
- **Trim the image** (~5.4 GB unpacked): drop Chromium (Chrome replaces it, ~0.3 GB); a slimmer Google Cloud
  CLI (0.9 GB); the npm layer with Claude Code, Codex and chrome-devtools-mcp is 1.3 GB.
