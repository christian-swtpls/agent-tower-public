"""The user's own yes over the remote MCP (owner_confirm.py): which answers need it, and that they are delivered only
after a passkey yes from a registered phone (the simulated phone of test_confirm.py)."""
import pytest
from test_confirm import Phone, set_up
from test_mcp_remote import OC, call, client, tower   # noqa: F401  fixtures

from agent_tower import confirm, cron, drafts, owner_confirm, questions, store
from agent_tower.config import Config
from conftest import hook


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(owner_confirm, "POLL_S", 0.01)
    monkeypatch.setattr(owner_confirm, "_pending", {})


@pytest.fixture
def phone(cfg):
    p = Phone()
    p.fingerprint = set_up(cfg.home, p)
    return p


def pending(rid):
    return owner_confirm._pending[rid]


def settle(rid):
    pending(rid)["thread"].join(5)
    return pending(rid)["state"]


def yes(cfg, phone, rid):
    return confirm.answer(cfg.home, rid, phone.sign(confirm.show(cfg.home, rid)))


DEPLOY = [{"title": "Deploy", "question": "Deploy 1a2b to prod now?", "options": [{"label": "Yes"}, {"label": "No"}]}]


# ---- which words mark it ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["Deploy to prod?", "go to PRODUCTION", "Is it live yet?", "refund Jo", "Stripe keys",
                                  "two payouts", "the go-live date", "prod:"])
def test_the_prod_and_money_words_mark_a_question(text):
    assert owner_confirm.hits([text], Config())


@pytest.mark.parametrize("text", ["the product page", "a producer", "delivery time", "a lively chat", "olive oil",
                                  "still alive", "prodding", "striped shirt", "liveliness", "the paymentsheet",
                                  "monkey", "refunded", ""])
def test_common_words_that_only_contain_one_are_no_hit(text):
    assert owner_confirm.hits([text], Config()) == []


def test_the_words_come_from_the_config():
    cfg = Config(mcp_remote={"confirm_words": "release, real money"})
    assert owner_confirm.hits(["cut the release"], cfg) == ["release"]
    assert owner_confirm.hits(["move  REAL\nmoney"], cfg) == ["real money"]
    assert owner_confirm.hits(["deploy to prod"], cfg) == []
    assert owner_confirm.words(Config(mcp_remote={"confirm_words": ["a", " ", "b"]})) == ["a", "b"]


def test_the_agent_marks_a_question_and_it_is_kept(conn):
    asked = questions.ask(conn, "s1", [{"question": "Rename the button?", "confirm": True}, {"question": "Colour?"}])
    qs = questions.load(conn, asked["id"])["questions"]
    assert qs[0]["confirm"] is True and "confirm" not in qs[1]
    assert owner_confirm.question_reasons(qs[0], Config()) == ["the agent asked for the user's own yes"]
    assert owner_confirm.question_reasons(qs[1], Config()) == []


# ---- panel ------------------------------------------------------------------------------------------------------

def test_a_panel_is_read_by_its_number_also_after_its_tab_closed(conn, cfg, client):
    asked = questions.ask(conn, "s1", [{"title": "Colour", "question": "Blue or green?", "options": ["Blue", "Green"]}])
    out = call(client, cfg, "panel", {"id": asked["id"]})
    assert (out["kind"], out["session"], out["state"], out["needs_confirmation"]) == ("questions", "planner", "open", False)
    assert out["questions"][0]["options"][1]["label"] == "Green"
    store.ingest_hook(conn, hook("SessionEnd"))
    out = call(client, cfg, "panel", {"id": asked["id"]})
    assert out["in_tab"] is False and out["session"] is None and out["key"] == "s1"
    assert call(client, cfg, "panel", {"id": 999})["ok"] is False


def test_a_draft_is_a_panel_too(conn, cfg, client):
    drafts.add(conn, OC, [{"title": "Reply to Jo", "to": "DM Jo", "text": "on it"}])
    [d] = drafts.open_drafts(conn, OC)
    out = call(client, cfg, "panel", {"id": d["id"], "kind": "draft"})
    assert (out["kind"], out["session"], out["text"]) == ("draft", "collections", "on it")
    assert call(client, cfg, "panel", {"id": d["id"]})["kind"] in ("questions", "draft")


# ---- answers that need the user's yes ------------------------------------------------------------------------------

def test_a_normal_answer_goes_at_once(conn, cfg, client, tower, phone):
    asked = questions.ask(conn, "s1", [{"question": "Blue or green?", "options": ["Blue", "Green"]}])
    out = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})
    assert out["ok"] and "pending_confirmation" not in out
    assert questions.load(conn, asked["id"])["state"] == "answered"


def test_a_prod_answer_waits_for_the_passkey_yes(conn, cfg, client, tower, phone):
    asked = questions.ask(conn, "s1", DEPLOY)
    assert call(client, cfg, "panel", {"id": asked["id"]})["why"] == ["question 1: mentions 'prod'"]
    out = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})
    rid = out["pending_confirmation"]
    assert out["ok"] and out["confirm_url"] == f"https://tower.example.ts.net/push/confirm?id={rid}"
    assert questions.load(conn, asked["id"])["state"] == "open" and tower == []
    assert confirm.show(cfg.home, rid)["text"] == f"Answer planner's questions #{asked['id']}: 1. Deploy: Yes"
    assert call(client, cfg, "panel", {"id": asked["id"]})["confirmation"]["state"] == "waiting"
    yes(cfg, phone, rid)
    assert settle(rid) == "done"
    s = questions.load(conn, asked["id"])
    assert s["state"] == "answered" and s["answers"] == [{"picked": [0], "text": ""}]
    assert tower == [("deliver", str(asked["id"]))]
    assert call(client, cfg, "panel", {"id": asked["id"]})["confirmation"]["state"] == "done"


def test_a_no_or_no_answer_leaves_it_open(conn, cfg, client, tower, phone, monkeypatch):
    asked = questions.ask(conn, "s1", DEPLOY)
    rid = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})["pending_confirmation"]
    confirm.answer(cfg.home, rid, {"no": True})
    assert settle(rid) == "no" and questions.load(conn, asked["id"])["state"] == "open"
    monkeypatch.setattr(owner_confirm, "WAIT_S", 0.05)
    rid = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [1]}]})["pending_confirmation"]
    assert settle(rid) == "timeout" and questions.load(conn, asked["id"])["state"] == "open" and tower == []


def test_the_agents_mark_or_a_prod_note_needs_the_yes_too(conn, cfg, client, tower, phone):
    asked = questions.ask(conn, "s1", [{"question": "Rename the button?", "confirm": True}, {"question": "Colour?"}])
    out = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": []}, {"picked": []}]})
    assert out["pending_confirmation"] and out["why"] == ["question 1: the agent asked for the user's own yes"]
    other = questions.ask(conn, OC, [{"question": "Colour?"}])
    out = call(client, cfg, "answer_questions", {"id": other["id"], "answers": [{"text": "blue, and deploy to prod"}]})
    assert out["why"] == ["answer 1: mentions 'prod'"] and questions.load(conn, other["id"])["state"] == "open"


def test_a_yes_to_other_words_or_from_another_phone_does_not_count(conn, cfg, client, tower, phone):
    asked = questions.ask(conn, "s1", DEPLOY)
    first = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [1]}]})["pending_confirmation"]
    second = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})["pending_confirmation"]
    yes(cfg, phone, first)   # the yes to "No": the chat bot changed its answer since
    assert settle(first) == "replaced" and questions.load(conn, asked["id"])["state"] == "open"
    stranger = Phone(name=b"another-phone-id")
    with pytest.raises(confirm.Refused):
        confirm.answer(cfg.home, second, stranger.sign(confirm.show(cfg.home, second)))
    # an answer written into the file by hand is checked again by the waiting thread
    import json
    (confirm.folder(cfg.home) / f"answer-{second}.json").write_text(json.dumps({"credential": "x", "client": "", "auth": "", "signature": ""}))
    assert settle(second) == "refused" and questions.load(conn, asked["id"])["state"] == "open" and tower == []


def test_without_a_phone_a_prod_answer_is_refused(conn, cfg, client, tower):
    asked = questions.ask(conn, "s1", DEPLOY)
    out = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})
    assert out["ok"] is False and "confirm add" in out["error"] and questions.load(conn, asked["id"])["state"] == "open"


def test_only_the_pinned_keys_count(cfg, phone):
    assert list(owner_confirm.accepted(cfg)) == [phone.fingerprint]
    cfg.mcp_remote = {"confirm_keys": ["0" * 32]}
    assert owner_confirm.accepted(cfg) == {}


def test_tower_control_answers_never_ask(conn, phone):
    asked = questions.ask(conn, "s1", DEPLOY)
    assert questions.send(conn, asked["id"], [{"picked": [0]}], spawn=lambda *a: None)["ok"]
    assert owner_confirm._pending == {}


# ---- patrol choices -----------------------------------------------------------------------------------------------

@pytest.fixture
def patrol(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOWER_JOBS", str(tmp_path / "jobs.toml"))
    spawned = []
    monkeypatch.setattr(cron, "_spawn", lambda *a: spawned.append(a))
    cron.add_job("hi", "0 8 * * *", "say hi and stop", folder=str(tmp_path))
    cron.record_run(cfg.home, "hi", 1000.0, session="sess", result="started", mode="open")
    out = cron.report(cfg.home, "hi", "warn", "2 things", now=1100.0, focusons=[
        {"id": "jo", "what": "Jo asks about the piano", "actions": [{"label": "Reply yes to Jo", "kind": "do",
                                                                     "instruction": "Tell Jo yes"}]},
        {"id": "refund", "what": "Ana wants her deposit back", "actions": [{"label": "Refund Ana", "kind": "do",
                                                                            "instruction": "Refund 50 EUR"}]}])
    assert out["ok"], out
    return spawned


def test_a_patrol_choice_is_pressed_as_in_tower_control(cfg, client, patrol):
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    jo = next(f for f in job["focusons"] if f["id"] == "jo")
    [action] = jo["actions"]
    out = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "jo", "action": action["id"]})
    assert out["ok"] and out["decision"]["label"] == "Reply yes to Jo" and out["decision"]["by"] == "chat bot Claude Desktop"
    assert patrol == [("deliver", "hi", "1")]
    again = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "jo", "action": action["id"]})
    assert again["ok"] is False and "Already decided" in again["text"]
    assert call(client, cfg, "patrol_choice", {"patrol": "nope", "focuson": "jo", "action": "a1"})["ok"] is False


def test_a_money_choice_waits_for_the_passkey_yes(cfg, client, patrol, phone):
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    [action] = next(f for f in job["focusons"] if f["id"] == "refund")["actions"]
    out = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "refund", "action": action["id"]})
    rid = out["pending_confirmation"]
    assert out["why"] == ["mentions 'refund'"] and patrol == []
    assert confirm.show(cfg.home, rid)["text"] == "Press 'Refund Ana' on 'Ana wants her deposit back' of patrol hi"
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    assert next(f for f in job["focusons"] if f["id"] == "refund")["actions"][0]["confirmation"]["state"] == "waiting"
    yes(cfg, phone, rid)
    assert settle(rid) == "done" and patrol == [("deliver", "hi", "1")]
