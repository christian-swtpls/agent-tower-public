"""The phone's tab menu (browser/phone-bar.js) is built on the strip's menu in window-bar.html: what it looks up must be
there, since a missing one would stop the whole phone bar from loading."""
import re
from pathlib import Path

BROWSER = Path(__file__).parent.parent / "browser"
BAR = (BROWSER / "phone-bar.js").read_text()
CSS = (BROWSER / "phone-bar.css").read_text()
MENU = (BROWSER / "window-bar.html").read_text().split("</dialog>", 1)[0]
SCRIPT = (BROWSER / "window-bar.html").read_text()


def test_every_action_the_sheet_uses_is_in_the_menu():
    icons = re.search(r"const ICONS = \{(.*?)\}", BAR, re.S).group(1)
    used = {a or b for a, b in re.findall(r"(?:^|[\s,])(?:'([a-z-]+)'|([a-z]+)):", icons)}
    used |= set(re.findall(r"item\('([a-z-]+)'\)", BAR))
    used |= set(re.findall(r"^      \['([a-z]+)', t =>", BAR, re.M))
    assert {"questions", "dagu", "close", "rename", "fold-group"} <= used
    assert used <= set(re.findall(r'data-action="([a-z-]+)"', MENU))


def test_the_menu_tells_the_sheet_about_its_tab_its_step_and_notifications():
    for event in ("tab-menu:tab", "tab-menu:mode", "tower-push"):
        assert f"'{event}'" in SCRIPT and f"'{event}'" in BAR
    assert "window.towerPush = {" in SCRIPT


def test_what_only_the_sheet_has_is_hidden_elsewhere():
    assert ".phone-tab-menu .pb-menu-only, .phone-tab-confirm-learn { display: none; }" in CSS
