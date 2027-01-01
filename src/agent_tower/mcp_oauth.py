"""OAuth for the Tower's remote MCP (mcp_remote.py): how Claude's custom connectors, and the phone apps through them, sign
in. They connect from Anthropic's cloud and can't send our token header, so they get OAuth 2.1 with Dynamic Client
Registration and PKCE, which the MCP library serves (/register, /authorize, /token, /.well-known/…). This module is
the provider behind those routes: who registered, who the user let in, and the tokens.

The user lets a connection in, never someone on the public internet:

  1. Claude sends the user's browser to /authorize. `authorize` keeps the request and sends the browser on to
     /mcp/approve, and pushes a notification.
  2. Over the tailnet (the usual case: the phone or laptop runs Tailscale, so the tower's name resolves to its tailnet
     address): Tailscale tells the tower who is visiting (`tailnet_visitor`), and /mcp/approve asks "Allow?" right
     there. One tap makes the authorization code. Through Funnel (the internet) Tailscale marks every request with
     Tailscale-Funnel-Request, which a client can neither send nor remove: those visitors only ever see step 2b.
  2b. Anyone else sees a short code (K7P-4QX); the user compares it and approves in Tower control → MCP (`approve`;
     or denies). Whoever starts a sign-in elsewhere gets nothing unless the user approves that very code.
  3. /mcp/approve sends the browser back to Claude with the code; Claude swaps it for tokens.

  grant     one approved connection. Its tokens: access (ACCESS_S), refresh (REFRESH_S, a new one each use).
            Revoked in Tower control → MCP; its tokens stop at once.
  redirects only Claude's callback (REDIRECTS): a registration for any other address is refused.

Tokens are kept as their SHA-256 only. The laptop token (mcp-remote.json) is accepted too, so one endpoint serves both.
"""
from __future__ import annotations

import fcntl
import hashlib
import html
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

STORE_FILE = "mcp-oauth.json"
REDIRECTS = ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")
SCOPES = ["tower", "offline_access"]
ASK_S = 10 * 60          # a sign-in waits this long for the user's yes
CODE_S = 5 * 60          # an authorization code lives this long
ACCESS_S = 3600
REFRESH_S = 60 * 86400
SEEN_EVERY_S = 60        # how often a grant's "last used" is written
NAME_LIMIT = 60
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _name(value) -> str:
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())
    return text[:NAME_LIMIT] or "a client"


def short_code() -> str:
    letters = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
    return f"{letters[:3]}-{letters[3:]}"


class Store:
    """The JSON file, under a lock; every change is written at once (mode 600)."""

    def __init__(self, home: Path):
        self.path = Path(home) / STORE_FILE

    @contextmanager
    def edit(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._read()
            yield data
            self._prune(data)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)

    def read(self) -> dict:
        return self._read()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        for part in ("clients", "requests", "codes", "grants", "tokens"):
            data.setdefault(part, {})
        return data

    @staticmethod
    def _prune(data: dict, now: float | None = None) -> None:
        now = now or time.time()
        data["requests"] = {k: r for k, r in data["requests"].items() if now - r["created"] < ASK_S + 3600}
        data["codes"] = {k: c for k, c in data["codes"].items() if c["expires_at"] > now}
        data["tokens"] = {k: t for k, t in data["tokens"].items()
                          if t["expires_at"] > now and t["grant"] in data["grants"]}


# ---------------------------------------------------------------- the user's side (Tower control, the CLI)


def pending(home: Path, now: float | None = None) -> list[dict]:
    now = now or time.time()
    return [{"id": rid, "code": r["code"], "client": r["client_name"], "created": r["created"]}
            for rid, r in sorted(Store(home).read()["requests"].items(), key=lambda kv: kv[1]["created"])
            if r["state"] == "pending" and now - r["created"] < ASK_S]


def grants(home: Path) -> list[dict]:
    return sorted(({"id": gid, "client": g["client_name"], "approved": g["approved"], "seen": g.get("seen"),
                    "by": g.get("by")}
                   for gid, g in Store(home).read()["grants"].items()), key=lambda g: -g["approved"])


# ---------------------------------------------------------------- who is at /mcp/approve: Tailscale's word for it

LOOPBACK = ("127.0.0.1", "::1")


def allowed_logins(value: str | None = None) -> set[str]:
    """TOWER_LOGINS (comma or space separated), the same list that lets Tailscale logins into the tower's page.
    Empty: any login on the tailnet, as for the page."""
    raw = os.environ.get("TOWER_LOGINS", "") if value is None else value
    return {x for x in re.split(r"[\s,]+", raw) if x}


def tailnet_visitor(headers, logins: set[str] | None = None) -> dict | None:
    """The Tailscale user at the other end, when the request came over the tailnet; else None.

    Tailscale's proxy (the tower's own node, in this container's network) adds Tailscale-User-Login for a tailnet
    visitor, and Tailscale-Funnel-Request for anyone from the internet; a client can't send or strip either. The proxy
    connects from loopback, and Caddy in front of this server passes that peer as X-Forwarded-For (it drops one a client
    sent), so a request that came any other way (a published port, the host's own proxy) isn't trusted with it.
    A tagged node (another tower) has no user login and gets nothing."""
    if headers.get("tailscale-funnel-request") is not None:
        return None
    login = (headers.get("tailscale-user-login") or "").strip()
    peer = (headers.get("x-forwarded-for") or "").split(",")[-1].strip()
    if not login or peer not in LOOPBACK:
        return None
    logins = allowed_logins() if logins is None else logins
    if logins and login not in logins:
        return None
    return {"login": login, "name": _name(headers.get("tailscale-user-name") or login)}


def request(home: Path, request_id: str, now: float | None = None) -> dict | None:
    """A sign-in that still waits for the user's answer, or None."""
    now = now or time.time()
    r = Store(home).read()["requests"].get(str(request_id))
    if r is None or r["state"] != "pending" or now - r["created"] >= ASK_S:
        return None
    return {"id": request_id, "client": r["client_name"], "code": r["code"], "created": r["created"]}


def decide(home: Path, request_id: str, allow: bool, now: float | None = None, by: str | None = None) -> dict:
    """The user's answer to a sign-in: approve makes the authorization code the page hands back to Claude.
    by: the Tailscale login that answered on the page itself (None: in Tower control)."""
    from mcp.server.auth.provider import construct_redirect_uri
    now = now or time.time()
    with Store(home).edit() as data:
        r = data["requests"].get(request_id)
        if r is None or r["state"] != "pending" or now - r["created"] >= ASK_S:
            return {"ok": False, "error": "This sign-in is no longer waiting. Start it again in Claude."}
        if not allow:
            r["state"] = "denied"
            r["redirect"] = construct_redirect_uri(r["redirect_uri"], error="access_denied",
                                                   error_description="The tower's owner said no.", state=r["state_param"])
            return {"ok": True, "denied": True}
        grant = secrets.token_urlsafe(12)
        data["grants"][grant] = {"client_id": r["client_id"], "client_name": r["client_name"], "approved": now,
                                 **({"by": by} if by else {})}
        code = secrets.token_urlsafe(32)
        data["codes"][_hash(code)] = {"client_id": r["client_id"], "grant": grant, "scopes": r["scopes"],
                                      "code_challenge": r["code_challenge"], "redirect_uri": r["redirect_uri"],
                                      "explicit": r["explicit"], "resource": r["resource"], "expires_at": now + CODE_S}
        r["state"] = "approved"
        r["redirect"] = construct_redirect_uri(r["redirect_uri"], code=code, state=r["state_param"])
        return {"ok": True, "grant": grant, "client": r["client_name"]}


def revoke(home: Path, grant: str) -> dict:
    with Store(home).edit() as data:
        if data["grants"].pop(grant, None) is None:
            return {"ok": False, "error": "No such connection."}
    return {"ok": True}


def answer_for(home: Path, request_id: str) -> dict:
    """What /mcp/approve polls: still waiting, or where the browser goes now (once)."""
    with Store(home).edit() as data:
        r = data["requests"].get(str(request_id))
        if r is None:
            return {"state": "gone"}
        if r["state"] == "pending":
            expired = time.time() - r["created"] >= ASK_S
            return {"state": "expired" if expired else "pending", "code": r["code"], "client": r["client_name"]}
        out = {"state": r["state"], "redirect": r.pop("redirect", None)}
        if out["redirect"] is None:
            out["state"] = "done"
        return out


# ---------------------------------------------------------------- the provider the MCP library calls


class Provider:
    """mcp.server.auth.provider.OAuthAuthorizationServerProvider, on Store."""

    def __init__(self, home: Path, public_url: str, laptop_token, on_request=None, on_client=None):
        self.home, self.store = Path(home), Store(home)
        self.public_url = public_url.rstrip("/")
        self.laptop_token = laptop_token          # () -> the static token of mcp-remote.json
        self.on_request = on_request or (lambda code, client: None)   # a push to the user's devices
        self.on_client = on_client or (lambda name: None)             # the name the call log shows

    # registration
    async def get_client(self, client_id: str):
        from mcp.shared.auth import OAuthClientInformationFull
        found = self.store.read()["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(found) if found else None

    async def register_client(self, client_info) -> None:
        from mcp.server.auth.provider import RegistrationError
        bad = [str(u) for u in client_info.redirect_uris or [] if str(u) not in REDIRECTS]
        if not client_info.redirect_uris or bad:
            raise RegistrationError(error="invalid_redirect_uri",
                                    error_description="This tower lets in Claude's connectors only.")
        with self.store.edit() as data:
            data["clients"][client_info.client_id] = json.loads(client_info.model_dump_json())

    # the sign-in
    async def authorize(self, client, params) -> str:
        rid = secrets.token_urlsafe(24)
        code = short_code()
        name = _name(client.client_name or "Claude")
        with self.store.edit() as data:
            data["requests"][rid] = {
                "client_id": client.client_id, "client_name": name, "code": code, "created": time.time(),
                "state": "pending", "state_param": params.state, "scopes": params.scopes or list(SCOPES),
                "code_challenge": params.code_challenge, "redirect_uri": str(params.redirect_uri),
                "explicit": params.redirect_uri_provided_explicitly, "resource": params.resource}
        try:
            self.on_request(code, name)
        except Exception:   # noqa: BLE001  a push that fails must not stop the sign-in
            pass
        return f"{self.public_url}/mcp/approve?id={rid}"

    async def load_authorization_code(self, client, authorization_code: str):
        from mcp.server.auth.provider import AuthorizationCode
        c = self.store.read()["codes"].get(_hash(authorization_code))
        if c is None or c["client_id"] != client.client_id or c["expires_at"] < time.time():
            return None
        return AuthorizationCode(code=authorization_code, scopes=c["scopes"], expires_at=c["expires_at"],
                                 client_id=c["client_id"], code_challenge=c["code_challenge"],
                                 redirect_uri=c["redirect_uri"], redirect_uri_provided_explicitly=c["explicit"],
                                 resource=c["resource"], subject=c["grant"])

    async def exchange_authorization_code(self, client, authorization_code):
        from mcp.server.auth.provider import TokenError
        with self.store.edit() as data:
            c = data["codes"].pop(_hash(authorization_code.code), None)   # once only
            if c is None or c["grant"] not in data["grants"]:
                raise TokenError(error="invalid_grant", error_description="code used, expired or revoked")
            return self._issue(data, c["grant"], c["client_id"], c["scopes"], c["resource"])

    async def load_refresh_token(self, client, refresh_token: str):
        from mcp.server.auth.provider import RefreshToken
        t = self.store.read()["tokens"].get(_hash(refresh_token))
        if not t or t["kind"] != "refresh" or t["client_id"] != client.client_id or t["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=t["client_id"], scopes=t["scopes"],
                            expires_at=int(t["expires_at"]), resource=t.get("resource"), subject=t["grant"])

    async def exchange_refresh_token(self, client, refresh_token, scopes: list[str]):
        from mcp.server.auth.provider import TokenError
        with self.store.edit() as data:
            t = data["tokens"].pop(_hash(refresh_token.token), None)   # a refresh token is used once (rotation)
            if t is None or t["grant"] not in data["grants"]:
                raise TokenError(error="invalid_grant", error_description="refresh token used, expired or revoked")
            return self._issue(data, t["grant"], t["client_id"], scopes or t["scopes"], t.get("resource"))

    def _issue(self, data: dict, grant: str, client_id: str, scopes: list[str], resource):
        from mcp.shared.auth import OAuthToken
        now = time.time()
        access, refresh = "atwa_" + secrets.token_urlsafe(32), "atwr_" + secrets.token_urlsafe(32)
        for token, kind, life in ((access, "access", ACCESS_S), (refresh, "refresh", REFRESH_S)):
            data["tokens"][_hash(token)] = {"kind": kind, "grant": grant, "client_id": client_id, "scopes": scopes,
                                            "resource": resource, "expires_at": now + life}
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_S, refresh_token=refresh,
                          scope=" ".join(scopes) if scopes else None)

    # every request to /mcp
    async def load_access_token(self, token: str):
        import hmac

        from mcp.server.auth.provider import AccessToken
        laptop = self.laptop_token()
        if laptop and hmac.compare_digest(token.encode(), laptop.encode()):
            return AccessToken(token=token, client_id="tower-token", scopes=[], expires_at=None)
        data = self.store.read()
        t = data["tokens"].get(_hash(token))
        g = t and data["grants"].get(t["grant"])
        if not g or t["kind"] != "access" or t["expires_at"] < time.time():
            return None
        self.on_client(g["client_name"])
        if time.time() - (g.get("seen") or 0) > SEEN_EVERY_S:
            with self.store.edit() as fresh:
                if t["grant"] in fresh["grants"]:
                    fresh["grants"][t["grant"]]["seen"] = time.time()
        return AccessToken(token=token, client_id=t["client_id"], scopes=t["scopes"], expires_at=int(t["expires_at"]),
                           resource=t.get("resource"), subject=t["grant"])

    async def revoke_token(self, token) -> None:
        with self.store.edit() as data:
            data["tokens"].pop(_hash(token.token), None)


# ---------------------------------------------------------------- /mcp/approve: the public page the browser waits on

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Approve in your tower</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1115;color:#e6e9ee;font:16px/1.5 system-ui,sans-serif}
main{max-width:420px;padding:28px;text-align:center}h1{font-size:22px;margin:0 0 8px}
.code{font:700 40px ui-monospace,monospace;letter-spacing:4px;margin:18px 0;padding:14px;border-radius:12px;background:#1d2128;color:#b6e3a8}
p{color:#b9bec6}.bad{color:#ff8a80}</style></head><body><main>
<h1 id="title">Approve in your tower</h1>
<p id="what">Loading…</p><div class="code" id="code" hidden></div>
<p id="how" hidden>Open your tower → Tower control → MCP, check that it shows this code, and press Approve. This page goes on by itself.</p>
</main><script>
const id = new URLSearchParams(location.search).get('id')
const $ = x => document.getElementById(x)
async function poll() {
  let s = { state: 'gone' }
  try { s = await (await fetch('approve/status?id=' + encodeURIComponent(id), { cache: 'no-store' })).json() } catch {}
  if (s.redirect) { $('what').textContent = s.state === 'approved' ? 'Approved. Back to Claude…' : 'Not approved.'; location.replace(s.redirect); return }
  if (s.state === 'pending') {
    $('what').textContent = (s.client || 'A client') + ' wants to use your tower.'
    $('code').textContent = s.code; $('code').hidden = false; $('how').hidden = false
    setTimeout(poll, 2000); return
  }
  $('code').hidden = true; $('how').hidden = true; $('what').className = 'bad'
  $('what').textContent = s.state === 'expired' ? 'This sign-in timed out. Start it again in Claude.' : 'This sign-in is no longer open. Start it again in Claude.'
}
poll()
</script></body></html>"""

MODE_WORDS = {"act": "see your sessions and write to them for you", "read": "see your sessions (read only)",
              "off": "nothing for now: the tower's MCP is switched off"}

ALLOW_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Allow {client}?</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1115;color:#e6e9ee;font:16px/1.5 system-ui,sans-serif}}
main{{max-width:420px;padding:28px;text-align:center}}h1{{font-size:22px;margin:0 0 8px}}p{{color:#b9bec6}}
.who{{font-size:14px;color:#8b929c}}form{{margin-top:22px;display:flex;gap:10px;justify-content:center}}
button{{font:600 18px system-ui,sans-serif;padding:12px 28px;border-radius:10px;border:1px solid #3a404a;background:#1d2128;color:#e6e9ee}}
button.yes{{background:#b6e3a8;color:#0f1115;border-color:#b6e3a8;padding:12px 44px}}</style></head><body><main>
<h1>{client} wants to use your tower</h1>
<p>It may {what}.</p>
<p class="who">Signed in by Tailscale as <b>{name}</b> ({login}). Change it later in Tower control → MCP.</p>
<form method="post" action="approve/decide"><input type="hidden" name="id" value="{rid}">
<button class="yes" name="allow" value="1" autofocus>Allow</button><button name="allow" value="0">Deny</button></form>
<p class="who">Claude can take up to a minute after you allow before it says connected.</p>
</main></body></html>"""


def allow_page(rid: str, client: str, who: dict, mode: str) -> str:
    e = html.escape
    return ALLOW_PAGE.format(client=e(client), what=e(MODE_WORDS.get(mode, MODE_WORDS["read"])), name=e(who["name"]),
                             login=e(who["login"]), rid=e(rid))
