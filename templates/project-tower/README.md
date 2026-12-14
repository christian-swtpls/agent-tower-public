# <Project> tower

A ready-made workspace for <project> in a browser: tmux tabs, Claude and Codex, a dashboard of your agents, and a
Chrome they can drive. Needs Docker (Docker Desktop on Mac and Windows).

```bash
cp .env.example .env          # set a password
docker compose up -d
```

Open http://localhost:8081 (user `tower`, your password), start `claude` in the shell tab and log in. Claude then walks
you through the GitHub login (all sign-ins happen in the 🌐 Chrome tab) and sets up the workspace: the project's
repos in `~/work`, its skills and its notes. Restart `claude` in `~/work` when it says so.

You log in with your own accounts; you get exactly the access GitHub already gives you. Update with
`docker compose pull && docker compose up -d`: your logins and work are kept.
