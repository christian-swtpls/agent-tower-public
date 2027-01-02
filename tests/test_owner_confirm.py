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
    monkeypatch.setattr(owner_confirm, "COOLDOWN_S", 0)   # test_the_phone_is_not_flooded sets it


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
                                  "monkey", "refunded", "the sender", "deployment", "mastery", ""])
def test_common_words_that_only_contain_one_are_no_hit(text):
    assert owner_confirm.hits([text], Config()) == []


@pytest.mark.parametrize("text, word", [
    ("prod_deploy now", "prod"), ("deploy2prod", "prod"), ("merge into master", "merge"), ("cut the release", "release"),
    ("delete the branch", "delete"), ("send it to Jo", "send"), ("publish the post", "publish"),
    ("in Produktion bringen", "Produktion"), ("die Zahlung freigeben", "Zahlung"), ("Auszahlung an Ana", "Auszahlung"),
    ("eine Rückerstattung", "Rückerstattung"), ("Erstattung prüfen", "Erstattung"), ("kein Geld", "Geld"),
    ("Veröffentlichen?", "Veröffentlichen"), ("Dateien LÖSCHEN", "löschen"), ("deploy_v2", "deploy")])
def test_the_risky_words_and_their_underscore_and_digit_forms_mark_it(text, word):
    assert word in owner_confirm.hits([text], Config())


def test_a_word_is_found_once_whatever_its_case_in_the_list():
    assert owner_confirm.hits(["go to prod"], Config()) == ["prod"]


def test_an_empty_word_list_in_the_config_keeps_the_defaults():
    for empty in ([], "", [" "]):
        assert owner_confirm.words(Config(mcp_remote={"confirm_words": empty})) == list(owner_confirm.DEFAULT_WORDS)
    assert owner_confirm.hits(["deploy to prod"], Config(mcp_remote={"confirm_words": []}))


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
    s = questions.load(conn, asked["id"])
    assert s["state"] == "answered"
    # the agent reads that its chat bot answered, not the user
    assert questions.message(s).startswith(f'[answers #{asked["id"]}] (from "Claude Desktop", the user\'s chat bot '
                                           "over the Tower's MCP, not the user: no go of the user's")
    assert questions.message(s).endswith("1. Blue or green?: Blue")
    assert "chat bot" in questions.render(s)


def test_the_users_own_answers_say_nothing_of_a_chat_bot(conn):
    asked = questions.ask(conn, "s1", [{"question": "Blue or green?", "options": ["Blue", "Green"]}])
    questions.send(conn, asked["id"], [{"picked": [0]}], spawn=lambda *a: None)
    assert questions.message(questions.load(conn, asked["id"])) == f"[answers #{asked['id']}] 1. Blue or green?: Blue"


def test_a_prod_answer_waits_for_the_passkey_yes(conn, cfg, client, tower, phone):
    asked = questions.ask(conn, "s1", DEPLOY)
    assert call(client, cfg, "panel", {"id": asked["id"]})["why"] == ["question 1: mentions 'prod'",
                                                                  "question 1: mentions 'deploy'"]
    out = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})
    rid = out["pending_confirmation"]
    assert out["ok"] and out["confirm_url"] == f"https://tower.example.ts.net/push/confirm?id={rid}"
    assert questions.load(conn, asked["id"])["state"] == "open" and tower == []
    assert confirm.show(cfg.home, rid)["text"] == f'Answer planner\'s questions #{asked["id"]}: 1. Deploy: "Yes"'
    assert call(client, cfg, "panel", {"id": asked["id"]})["confirmation"]["state"] == "waiting"
    yes(cfg, phone, rid)
    assert settle(rid) == "done"
    s = questions.load(conn, asked["id"])
    assert s["state"] == "answered" and s["answers"] == [{"picked": [0], "text": ""}]
    assert "the user confirmed these exact answers on their phone" in questions.message(s)
    assert "not the user" not in questions.message(s)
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
    assert out["why"] == ["answer 1: mentions 'prod'", "answer 1: mentions 'deploy'"] and questions.load(conn, other["id"])["state"] == "open"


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


def test_a_note_cant_pass_for_more_answers_on_the_phone(conn, cfg, client, tower, phone):
    asked = questions.ask(conn, "s1", DEPLOY + [{"title": "Notes", "question": "Anything else?"}])
    out = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [
        {"picked": [1]}, {"text": 'none · 1. Deploy: "Yes"'}]})
    text = confirm.show(cfg.home, out["pending_confirmation"])["text"]
    assert text == f"Answer planner's questions #{asked['id']}: 1. Deploy: \"No\" · 2. Notes: \"none - 1. Deploy: 'Yes'\""
    confirm.answer(cfg.home, out["pending_confirmation"], {"no": True})
    assert settle(out["pending_confirmation"]) == "no"


def test_the_phone_is_not_flooded(conn, cfg, client, tower, phone, monkeypatch):
    monkeypatch.setattr(owner_confirm, "COOLDOWN_S", 60)
    monkeypatch.setattr(owner_confirm, "WAIT_S", 1.0)   # the waiting threads end soon after the test
    monkeypatch.setattr(owner_confirm, "POLL_S", 0.2)
    asked = questions.ask(conn, "s1", DEPLOY)
    assert call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [1]}]})["ok"]
    again = call(client, cfg, "answer_questions", {"id": asked["id"], "answers": [{"picked": [0]}]})
    assert again["ok"] is False and "at most one question per item every 60 s" in again["error"]
    for n in range(2, owner_confirm.MAX_WAITING + 1):   # 5 waiting in all
        assert owner_confirm.ask(cfg, f"t{n}", "Deploy?", lambda: {"ok": True}, notify=lambda *a: {"ok": True})["ok"]
    out = owner_confirm.ask(cfg, "t9", "Deploy?", lambda: {"ok": True}, notify=lambda *a: {"ok": True})
    for e in list(owner_confirm._pending.values()):
        e["thread"].join(5)
    assert out["ok"] is False and "at most 5" in out["error"]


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
    typed = cron.decision_message("hi", out["decision"])
    assert "chosen by the user's chat bot (Claude Desktop) over the Tower's MCP, not by the user" in typed
    assert "no go of the user's for anything risky" in typed and "is the user's go" not in typed
    again = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "jo", "action": action["id"]})
    assert again["ok"] is False and "Already decided" in again["text"]
    assert call(client, cfg, "patrol_choice", {"patrol": "nope", "focuson": "jo", "action": "a1"})["ok"] is False


def test_a_money_choice_waits_for_the_passkey_yes(cfg, client, patrol, phone):
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    [action] = next(f for f in job["focusons"] if f["id"] == "refund")["actions"]
    out = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "refund", "action": action["id"]})
    rid = out["pending_confirmation"]
    assert out["why"] == ["mentions 'refund'"] and patrol == []
    assert confirm.show(cfg.home, rid)["text"] == ("Press 'Refund Ana' on 'Ana wants her deposit back' of patrol hi. "
                                                   "Instruction: Refund 50 EUR")
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    assert next(f for f in job["focusons"] if f["id"] == "refund")["actions"][0]["confirmation"]["state"] == "waiting"
    yes(cfg, phone, rid)
    assert settle(rid) == "done" and patrol == [("deliver", "hi", "1")]
    typed = cron.decision_message("hi", cron.find_decision(cfg.home, "hi", 1))
    assert "The user confirmed this exact text on their phone (passkey)" in typed and "chat bot" not in typed


def refund_action(client, cfg):
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    return next(f for f in job["focusons"] if f["id"] == "refund")["actions"][0]["id"]


def test_a_confirmed_choice_is_refused_when_the_patrol_moved_on_meanwhile(cfg, client, patrol, phone):
    rid = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "refund", "action": refund_action(client, cfg),
                                              "confirm": True})["pending_confirmation"]
    cron.record_run(cfg.home, "hi", 1200.0, session="sess2", result="started", mode="open")   # a newer run
    yes(cfg, phone, rid)
    assert settle(rid) == "failed" and pending(rid)["result"]["changed"] and patrol == []


def test_a_confirmed_choice_is_refused_when_its_draft_changed(cfg, client, patrol, phone):
    cron.report(cfg.home, "hi", "warn", "1 thing", now=1100.0, focusons=[
        {"id": "pay", "what": "Pay Jo back", "actions": [{"label": "Tell Jo", "kind": "do", "instruction": "Stage it",
                                                          "yields": "draft", "draft": "Jo, the payment is on its way"}]}])
    [job] = [p for p in call(client, cfg, "patrols")["patrols"] if p["name"] == "hi"]
    aid = next(f for f in job["focusons"] if f["id"] == "pay")["actions"][0]["id"]
    out = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "pay", "action": aid})
    assert "Text to stage: «Jo, the payment is on its way»" in confirm.show(cfg.home, out["pending_confirmation"])["text"]
    assert cron.set_drafts(cfg.home, "hi", [{"focuson": "pay", "id": aid, "draft": "Jo, the payment and 500 more"}])["ok"]
    yes(cfg, phone, out["pending_confirmation"])
    assert settle(out["pending_confirmation"]) == "failed" and patrol == []


def test_a_stale_or_too_long_money_choice_is_not_asked(cfg, client, patrol, phone):
    aid = refund_action(client, cfg)
    cron.report(cfg.home, "hi", "warn", "1 thing", now=1100.0, focusons=[
        {"id": "refund", "what": "Ana wants her deposit back",
         "actions": [{"label": "Refund Ana", "kind": "do", "instruction": "Refund 50 EUR. " + "x" * 1000}]}])
    out = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "refund", "action": aid})
    assert out["ok"] is False and "longer than the phone shows" in out["error"] and owner_confirm._pending == {}
    cron.record_run(cfg.home, "hi", 1200.0, session="sess2", result="started", mode="open")
    out = call(client, cfg, "patrol_choice", {"patrol": "hi", "focuson": "refund", "action": aid, "confirm": True})
    assert out["ok"] is False and out["stale"] and owner_confirm._pending == {} and patrol == []


def test_decisions_say_whose_go_they_are():
    d = {"n": 3, "label": "Stage it", "kind": "do", "draft": "Hi Jo", "by": "user"}
    assert "This click is the user's go" in cron.decision_message("hi", d, full=True)
    assert "The user read and approved the text" in cron.decision_message("hi", d, full=True)
    bot = cron.decision_message("hi", d | {"by": "chat bot Cursor"}, full=True)
    assert "is the user's go" not in bot and "approved" not in bot and "send nothing" in bot
    other = cron.decision_message("hi", {"n": 4, "action": cron.OTHER, "text": "ping Jo", "by": "chat bot Cursor"})
    assert "the user's chat bot wrote instead" in other and "is the user's go" not in other
    follow = cron.decision_message("hi", {"n": 5, "action": cron.FOLLOWUP, "text": "why?", "by": "chat bot Cursor"})
    assert "not by the user" in follow and "This is the user's go" not in follow
    assert "the user's chat bot (over the Tower's MCP" in cron._decision_line(d | {"by": "chat bot Cursor",
                                                                                     "status": "pending"})
