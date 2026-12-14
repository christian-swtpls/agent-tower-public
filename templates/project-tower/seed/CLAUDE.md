# <Project> workspace

You are in the <project> workspace (an agent-tower container). <One or two sentences: what the project is and what
people here usually work on.>

## First session in this tower
If `~/work/.first-session-done` does not exist, do this first, then create that file:
1. Check access and report one line each: `gh auth status` <plus any cloud CLIs, e.g. `aws sts get-caller-identity`>.
   Logins: start them yourself in their own tmux window with `BROWSER=true`, open the sign-in link with
   `tower-link <url>` (it opens in the 🌐 Chrome tab, where every sign-in happens) and tell the user to sign in there.
   Never ask the user to type `!` commands.
2. <Optional: read HANDOVER.md for what is in flight.>
3. Tell the user briefly what is set up, then ask what they want to work on.
4. `touch ~/work/.first-session-done`.

## Repos (~/work)
| Folder | What |
|---|---|
| `REPO` | <what it is; read its own CLAUDE.md / README before changing it> |

## Working rules
- <Who owns what; what may be pushed or merged; safety rails; anything never to run here.>
