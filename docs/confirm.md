# A yes only the user can give

Agents run as the same user, in the same browser and behind the same sign-in as you, so any button you can press, an agent
can press too. `agent-tower confirm` asks for a passkey instead: your fingerprint, face or code, on your phone. The private
key never leaves the phone.

```bash
agent-tower confirm add "My phone"                 # once; prints the key's name. Open it on the phone, then "Set up"
agent-tower confirm ask "Deploy 1a2b3c4d?" --key <name> [--minutes 15]    # waits; exit 0 only for a yes
agent-tower confirm keys
```

A notification opens the question on the phone. Without notifications, open the address that `ask` prints. In a workflow
(`docs/dagu.md`) a step runs `ask` right before the one that changes something, or better: the changing script does, with
everything it is about to do in the text.

- **Say everything in the question.** The yes counts once, for exactly that text, while that command waits.
- **`ask` checks the signature itself,** with the text and a random number it keeps in memory. The files in
  `~/.local/share/agent-tower/confirm` only carry the question and the answer; editing them gives no yes.
- **Name the key in a place where changes are reviewed,** such as the script in its repo. An agent could register a key of its
  own; it only counts where its name is accepted.
- **The tower needs a secure address** (https, as for notifications). A passkey belongs to that host name: another address
  needs another `add`.

**What it does not do.** It makes a wrong press impossible, not a break-in: whoever can change the calling script, or use the
credentials it uses, can go around it. And a passkey that your phone syncs (Google, Apple) is also in other browsers signed in
to that account, behind that account's own code. Don't enter that code in a browser that agents drive.
