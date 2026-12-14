## Browser: use the shared Chrome

For any web task (open a page, click through a UI, log in, check a dashboard, test a local app), use the **`chrome-devtools` MCP tools**. They drive the one shared Chrome on this machine (`browser-tmux-chrome.service`, DevTools on `127.0.0.1:9222`).
- That Chrome runs the user's signed-in desktop profile, so saved passwords, passkeys and existing logins are there.
- The user watches it live in the **🌐 Chrome** tab of the browser terminal and can take over at any time.
- Open new pages as tabs in that window (`new_page`). Don't close the user's tabs, and don't launch another Chrome or a headless browser for this.
- If a login needs a password, passkey or MFA, ask the user to do it in the 🌐 Chrome tab. Never type credentials yourself.
- Use other browser tools (for example one that drives the user's laptop browser) only when the user asks for that browser.
- If the chrome-devtools tools can't connect, check `systemctl --user status browser-tmux-chrome` and tell the user.
