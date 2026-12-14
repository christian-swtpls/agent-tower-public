# agent-tower in one container: tmux, the browser terminal (tabs, prompt tabs, Resume), the Tower dashboard,
# and a Chrome the agents drive and you watch. Build from the repo root:
#   docker build -f docker/Dockerfile -t agent-tower .
# Run one container per account (profile); see compose.yaml.
FROM caddy:2 AS caddy

FROM debian:trixie-slim

ARG TTYD_VERSION=1.7.7
ARG TARGETARCH
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 TERM=xterm-256color

# Chromium as the fallback browser (arm64 has no Google Chrome for Linux); amd64 gets Google Chrome below.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git less nano openssh-client procps tini tmux jq ripgrep \
      python3 python3-venv nodejs npm \
      chromium fonts-noto-color-emoji fonts-dejavu-core \
      xvfb x11-utils xdotool xclip ffmpeg gh gnupg awscli unzip adb \
    && rm -rf /var/lib/apt/lists/*

# Google Cloud CLI (gcloud, gsutil, bq), for agents that use GCP. Logins stay in the home volume.
RUN curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
      | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
      > /etc/apt/sources.list.d/google-cloud-sdk.list \
    && apt-get update && apt-get install -y --no-install-recommends google-cloud-cli \
    && rm -rf /var/lib/apt/lists/*

# Google Chrome on amd64: unlike Debian's Chromium it can sign in to a Google account (profile + sync, so saved
# passwords and logins follow the user). arm64 keeps Chromium. tower-browser is whichever is installed.
ARG TARGETARCH
RUN if [ "$(dpkg --print-architecture)" = amd64 ]; then \
      curl -fsSL https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor -o /usr/share/keyrings/google-chrome.gpg \
      && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/google-chrome.gpg] https://dl.google.com/linux/chrome/deb/ stable main" \
        > /etc/apt/sources.list.d/google-chrome.list \
      && apt-get update && apt-get install -y --no-install-recommends google-chrome-stable \
      && rm -rf /var/lib/apt/lists/* /etc/apt/sources.list.d/google-chrome.list \
      && ln -s /usr/bin/google-chrome-stable /usr/local/bin/tower-browser; \
    else ln -s /usr/bin/chromium /usr/local/bin/tower-browser; fi \
    && mkdir -p /etc/chromium/policies/managed \
    && echo '{"BrowserSignin": 0}' > /etc/chromium/policies/managed/tower.json
# ^ Chromium only: its browser sign-in can't work (no Google API keys), and while it is on, the account reconcilor
#   signs the user out of Google websites at every start. Off, Google web logins stay. Google Chrome is unaffected.

COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
RUN case "$TARGETARCH" in arm64) arch=aarch64 ;; *) arch=x86_64 ;; esac \
    && curl -fsSL -o /usr/local/bin/ttyd \
       "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.${arch}" \
    && chmod 755 /usr/local/bin/ttyd

# Agents. Installed system-wide, so the home volume can't shadow them. opencode is pinned: its npm package ships the
# native binary per platform (postinstall), and a new opencode can change the plugin events the Tower relies on.
ARG OPENCODE_VERSION=1.19.6
RUN npm install -g @anthropic-ai/claude-code @openai/codex "opencode-ai@${OPENCODE_VERSION}" chrome-devtools-mcp \
    && npm cache clean --force \
    && opencode --version

# agent-tower itself, in its own venv.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock README.md /opt/agent-tower/src/
COPY src /opt/agent-tower/src/src
COPY skills /opt/agent-tower/src/skills
RUN uv venv /opt/agent-tower/venv --python /usr/bin/python3 \
    && VIRTUAL_ENV=/opt/agent-tower/venv uv pip install --no-cache -e /opt/agent-tower/src \
    && ln -s /opt/agent-tower/venv/bin/agent-tower /usr/local/bin/agent-tower

# The browser terminal: page, window bar and Chrome streaming, served from /opt (code), state in $HOME.
COPY browser /opt/browser-tmux
# Tower code that `tower-update` can replace at runtime (see docker/tower_update.py): the shims run the live copy
# in the volume when there is one. claude, codex and opencode go through agent-wrapper.sh, which refreshes skills
# first.
COPY docker/Caddyfile docker/entrypoint.sh docker/run-forever.sh docker/svc.sh docker/first-run.md \
     docker/tower_seed.py docker/tower_update.py docker/tower-link docker/tool-shim.sh docker/agent-wrapper.sh \
     /opt/agent-tower/docker/
COPY docker/tmux.conf /etc/tmux.conf
ARG TOWER_COMMIT=dev
RUN echo "$TOWER_COMMIT" > /opt/agent-tower/COMMIT \
    && for tool in tower-seed tower-update tower-link; do ln -s /opt/agent-tower/docker/tool-shim.sh /usr/local/bin/$tool; done \
    && mkdir -p /opt/agent-tower/bin \
    && ln -s /opt/agent-tower/docker/agent-wrapper.sh /opt/agent-tower/bin/claude \
    && ln -s /opt/agent-tower/docker/agent-wrapper.sh /opt/agent-tower/bin/codex \
    && ln -s /opt/agent-tower/docker/agent-wrapper.sh /opt/agent-tower/bin/opencode \
    && rm -rf /opt/browser-tmux/__pycache__ /opt/browser-tmux/tests \
    && chmod 755 /opt/agent-tower/docker/*.sh /opt/browser-tmux/attach-session.sh \
    && (ttyd -i /tmp/ttyd.sock true & pid=$!; for _ in $(seq 50); do [ -S /tmp/ttyd.sock ] && break; sleep 0.1; done; \
        curl -fsS --unix-socket /tmp/ttyd.sock http://localhost/ -o /opt/browser-tmux/terminal.html; \
        kill $pid; rm -f /tmp/ttyd.sock) \
    && test -s /opt/browser-tmux/terminal.html

# One unprivileged user; its home is the volume that keeps logins, memory, sessions and the Tower database.
RUN useradd --create-home --uid 1000 --shell /bin/bash user
USER user
WORKDIR /home/user
# PYTHONPATH: the live agent-tower package (tower-update) wins over the image's when it exists.
ENV HOME=/home/user PATH=/opt/agent-tower/bin:/home/user/.local/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONPATH=/home/user/.local/share/agent-tower/live/src \
    TOWER_PORT=8080 TOWER_SESSION=main DISPLAY=:99 \
    BROWSER=tower-link GH_BROWSER=tower-link \
    OPENCODE_DISABLE_AUTOUPDATE=1
# ^ opencode would update itself in place; the image pins its version (OPENCODE_VERSION) instead.
EXPOSE 8080
VOLUME /home/user
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/agent-tower/docker/entrypoint.sh"]
