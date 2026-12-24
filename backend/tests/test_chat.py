"""Chat: the answer key's questions, refusals, the law gate, a hostile model, and privacy."""

import json
import re
import string
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import ValidationError

from backend.audit import keyed_hash
from backend.chat.facts import absent_topic, asks_for_law, detect_language, read_facts
from backend.chat.llm import SCHEMA
from backend.chat.templates import TEXT, rupees
from backend.chat.tools import TOOLS
from backend.config import Settings, get_settings
from backend.db.models import ChatLanguage
from backend.tests.conftest import code, new_officer
from backend.tests.test_analysis import BANK, CDR
from backend.tests.test_cases import CaseFolder

LANGUAGES = {"en": "EN", "ta": "TA", "tanglish": "TANGLISH"}
STAMP = {"en": "subject to Legal Cell verification", "ta": "சரிபார்ப்புக்கு உட்பட்டது", "tanglish": "Legal Cell verify pannanum"}


@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setenv("OLLAMA_MOCK", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


class FakeOllama:
    """A real HTTP server with Ollama's two endpoints. `reply` is what the model 'says'."""

    def __init__(self):
        self.models = [{"name": "qwen2.5:7b", "digest": "abcdef0123456789"}]
        self.reply, self.requests = {"calls": []}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def send(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.send({"models": fake.models})

            def do_POST(self):
                assert self.path == "/api/chat"
                fake.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                text = fake.reply if isinstance(fake.reply, str) else json.dumps(fake.reply)
                self.send({"message": {"role": "assistant", "content": text}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def says(self, tool, **arguments):
        self.reply = {"calls": [{"tool": tool, "arguments": arguments}]}


@pytest.fixture
def ollama(monkeypatch):
    fake = FakeOllama()
    monkeypatch.setenv("OLLAMA_MOCK", "false")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:7b")
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{fake.server.server_port}")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")     # must be ignored
    get_settings.cache_clear()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
def mine(officer):
    return CaseFolder(officer)


def ask(case, message, **extra):
    officer, url = (case.officer, case.url) if isinstance(case, CaseFolder) else (case["officer"], case["url"])
    response = officer.post(url + "/chat", json={"message": message, **extra})
    assert response.status_code == 201, response.text
    answer = response.json()["answer"]
    marks = {int(n) for n in re.findall(r"\[(\d+)\]", answer["content"])}
    assert marks == {c["n"] for c in answer["citations"]}      # every mark resolves, none is unused
    return answer


def rows(answer):
    """{(file, row)} of all citations."""
    return {(c["file_name"], row) for c in answer["citations"]
            for row in ([c["source_row"]] if "source_row" in c else c["rows"])}


def places(found):
    """Every {"file", "row"} inside a piece of the answer key."""
    if isinstance(found, list):
        return set().union(*map(places, found)) if found else set()
    if isinstance(found, dict):
        if set(found) == {"file", "row"}:
            return {(found["file"], found["row"])}
        return places(list(found.values()))
    return set()


# --- The eight questions, three languages each -------------------------------
def _expected(key, path):
    value = key
    for part in path.split("."):
        value = value[part]
    return value


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("number", range(8))
def test_answer_key_questions(demo, key, mock, sql, number, language):
    q = key["chat_tests"][number]
    case = demo[q["case"]]
    answer = ask(case, q[language])
    content, tool = answer["content"], answer["tool_calls"][0]["tool"]
    assert (answer["language"], len(answer["tool_calls"])) == (LANGUAGES[language], 1)

    if q["answer"] is None:
        assert answer["kind"] == "NOT_IN_RECORDS" and answer["citations"]
        assert TEXT["not_available"][list(LANGUAGES).index(language)] in content
        if q["id"] == "not_in_records_july":
            assert "₹1,50,000.00" in content and "02-07-2026" in content     # the payment that shows the gap
            assert ("bank_victim_account.csv", 20) in rows(answer)
            assert "05-07-2026" in content and "29-06-2026" in content
        return

    assert answer["kind"] == "ANSWER"
    expected = _expected(key, q["answer"])
    match q["id"]:
        case "night_calls":
            assert tool == "night_calls" and expected == 19 and re.search(r"\b19\b", content.split("\n")[0])
            assert rows(answer) == places(case["expected"]["expected"]["cdr_by_target"]["9000010001"]["night_calls"])
        case "top_contacts":
            lines = content.split("\n")[1:]
            assert len(lines) == len(expected) == 5
            for line, contact in zip(lines, expected):
                assert contact["phone"] in line and re.search(rf"\b{contact['calls']}\b", line)
            assert sum(c["row_count"] for c in answer["citations"]) == sum(c["calls"] for c in expected)
        case "rapid_transfers" | "rapid_transfers_none":
            assert tool == "rapid_transfers" and re.search(rf"\b{len(expected)}\b", content.split("\n")[0])
            assert places(expected) <= rows(answer)
            for item in expected:
                assert rupees(item["credit_amount"]) in content and rupees(item["debited_amount"]) in content
            assert answer["citations"]      # even "0 found" cites what was checked
        case "call_to_cash":
            assert tool == "call_to_cash" and len(expected) == 8 and re.search(r"\b8\b", content.split("\n")[0])
            assert places(expected) <= rows(answer)
        case "cross_case":
            assert tool == "cross_case_graph" and all(e["value"] in content for e in expected)
            assert all(e["value"] not in content for e in key["cross_case"]["harmless_overlaps"])
            weak = [line for line in content.split("\n") if "203.0.113.77" in line]
            assert len(weak) == 1 and TEXT["IP_NEEDS_PORT_AND_TIME"][list(LANGUAGES).index(language)] in weak[0]


# --- Law only when asked -----------------------------------------------------
LAW = re.compile(r"\b(?:IPC|BNSS?|BSA|PMLA|TRAI)\b|IT Act|Telecommunications Act")


@pytest.mark.parametrize("question", [
    "Which legal sections apply here?", "Suggest BNS sections", "Can we use section 66D of the IT Act?",
    "What charges can we file?", "Does PMLA apply?", "எந்த சட்டப் பிரிவுகள் பொருந்தும்?", "இதற்கு என்ன சட்டம்?",
    "Endha section podalam?", "Indha case ku enna sattam varum?", "which sections apply"])
def test_law_when_asked(demo, mock, question):
    answer = ask(demo["case_1"], question)
    stamp = STAMP[{v: k for k, v in LANGUAGES.items()}[answer["language"]]]
    lines = answer["content"].split("\n")
    assert answer["kind"] == "LEGAL" and stamp in lines[0] and stamp in lines[-1]
    for law in ("BNS s.318(4)", "IT Act s.66D", "PMLA", "TRAI", "BNSS s.94", "BSA s.63(4)"):
        assert law in answer["content"]
    assert answer["model_version"] == "kavalan-rules-1"     # no language model was involved


@pytest.mark.parametrize("question", [
    "What should I do next?", "Is 9000010001 the criminal?", "Who is 9000010001?", "Show rapid transfers", "Hello",
    "Which section of the statement has round amounts?", "What next, but no legal sections please",
    "சட்டப் பிரிவுகள் வேண்டாம், அடுத்து என்ன?", "Sattam venda, adutha step enna?", "Is this account legally held?"])
def test_no_law_unless_asked(demo, mock, question):
    answer = ask(demo["case_1"], question)
    assert answer["kind"] != "LEGAL" and not LAW.search(answer["content"])


def test_model_cannot_open_the_law_list(demo, ollama):
    assert "legal_provisions" not in json.dumps(SCHEMA) and "legal_provisions" not in TOOLS
    ollama.says("legal_provisions")
    answer = ask(demo["case_1"], "Tell me more")
    assert answer["kind"] == "NOT_UNDERSTOOD" and not LAW.search(answer["content"])


def test_older_incidents_get_the_older_law(mine, mock, sql):
    sql("UPDATE cases SET incident_date = '2024-06-30' WHERE id = %s", mine.info["id"])
    content = ask(mine, "Which legal sections apply?")["content"]
    assert "IPC s.420" in content and "IPC s.411" not in content and "BNS s." not in content


# --- What next? --------------------------------------------------------------
@pytest.mark.parametrize("name", ["case_1", "case_2"])
def test_next_steps_cite_the_july_payment(demo, mock, name):
    """The payment is in case 2, the statement that ends too early is in case 1."""
    answer = ask(demo[name], "What should I do next?")
    first = answer["content"].split("\n")[1]
    assert answer["kind"] == "NEXT_STEPS" and "900100200301" in first and "₹1,50,000.00" in first
    assert "29-06-2026" in first and "02-07-2026" in first and "CR/119/2026" in first
    payment = next(c for c in answer["citations"] if c["n"] == 1)
    assert (payment["file_name"], payment["source_row"]) == ("bank_victim_account.csv", 20)
    assert payment["case_id"] == demo["case_2"]["case_id"]
    steps = [line for line in answer["content"].split("\n")[1:] if line]
    assert all(re.search(r"\[\d+\]$", line) for line in steps)      # each step cites its reason


def test_gaps_of_other_officers_are_invisible(mine, mock):
    mine.put("bank.csv", BANK + "14/06/2026 10:10:00,a,,,20000,20000\n")
    mine.parse(*mine.scan().values())
    assert "CR/119/2026" not in ask(mine, "What should I do next?")["content"]


# --- A model that misbehaves -------------------------------------------------
def test_model_text_is_never_shown(demo, ollama):
    ollama.reply = "The balance is 5 crore and 9000010001 is guilty."
    response = demo["case_1"]["officer"].post(demo["case_1"]["url"] + "/chat", json={"message": "Balance?"})
    assert code(response) == (503, "MODEL_FAILED")
    ollama.reply = {"calls": [{"tool": "run_sql", "arguments": {"sql": "DROP TABLE cases"}}], "answer": "guilty"}
    answer = ask(demo["case_1"], "Balance?")
    assert answer["kind"] == "NOT_UNDERSTOOD" and "guilty" not in answer["content"] and not answer["citations"]


def test_question_facts_beat_the_model(demo, ollama):
    ollama.says("night_calls", phone="9000010002", start_hour=0, end_hour=24, limit=99, sql="x")
    answer = ask(demo["case_1"], "How many calls did 9000010001 make between 2 AM and 4 AM?")
    assert answer["tool_calls"][0]["arguments"] == {"phone": "9000010001", "start_hour": 2, "end_hour": 4}
    assert ": 19 voice calls" in answer["content"]


def test_invented_arguments_are_dropped(mine, demo, ollama, sql):
    sql("DELETE FROM chat_messages WHERE case_id = %s", demo["case_1"]["case_id"])   # nothing to refer back to
    ollama.says("suspect_profile", entity="9000010001")
    assert ask(mine, "Who is the main suspect?")["kind"] == "NEEDS_DETAIL"
    ollama.says("rapid_transfers", window_minutes=600, date_from="2026-01-01", date_to="2026-01-02",
                account="900100200302")
    assert ask(demo["case_1"], "Show credits moved out quickly")["tool_calls"][0]["arguments"] == {"window_minutes": 30}


def test_unused_parts_of_a_question_are_reported(demo, ollama):
    ollama.says("top_contacts")
    content = ask(demo["case_1"], "Top 3 contacts of 9000010001 on 15 June")["content"]
    assert "Top 3 contacts" in content and "not applied to the answer: 15-06-2026" in content


def test_request_to_ollama(demo, ollama):
    ollama.says("busiest_days")
    answer = ask(demo["case_1"], "Busiest days?")
    sent = ollama.requests[-1]
    assert sent["format"] == SCHEMA and sent["options"]["temperature"] == 0 and sent["stream"] is False
    assert SCHEMA["properties"]["calls"]["items"]["properties"]["tool"]["enum"] == list(TOOLS)
    assert answer["model_version"] == "qwen2.5:7b@abcdef012345"


def test_two_questions_in_one(demo, ollama):
    ollama.reply = {"calls": [{"tool": "busiest_days", "arguments": {}}, {"tool": "round_amount_transfers", "arguments": {}}]}
    answer = ask(demo["case_1"], "Busiest days and round amounts?")
    assert [c["tool"] for c in answer["tool_calls"]] == ["busiest_days", "round_amount_transfers"]
    assert "33 voice calls" in answer["content"] and "19 transactions" in answer["content"]


# --- Model not available, or not local ---------------------------------------
@pytest.mark.parametrize("models, problem", [
    ([], "MODEL_NOT_INSTALLED"),
    ([{"name": "qwen2.5:7b", "digest": "a", "remote_host": "https://ollama.com:443"}], "MODEL_IS_REMOTE")])
def test_unusable_models(demo, ollama, models, problem):
    ollama.models = models
    officer, url = demo["case_1"]["officer"], demo["case_1"]["url"]
    assert code(officer.post(url + "/chat", json={"message": "Busiest days?"})) == (503, problem)
    status = officer.get("/chat/status").json()
    assert (status["ready"], status["problem"]) == (False, problem) and not ollama.requests


def test_ollama_down_is_audited_and_refusals_still_work(mine, ollama, sql):
    ollama.server.shutdown()
    ollama.server.server_close()
    secret = "Top contacts of 9000010001?"
    assert code(mine.officer.post(mine.url + "/chat", json={"message": secret})) == (503, "OLLAMA_NOT_RUNNING")
    assert mine.officer.get(mine.url + "/chat").json()["messages"] == []
    row = sql("SELECT query_hash, model_version, details FROM audit_logs WHERE case_id = %s "
              "AND action = 'CHAT_QUERY' AND outcome = 'FAILURE'", mine.info["id"]).fetchone()
    assert row == (keyed_hash(secret), "qwen2.5:7b", {"reason": "OLLAMA_NOT_RUNNING"})
    assert ask(mine, "Show his WhatsApp messages")["kind"] == "NOT_IN_RECORDS"


@pytest.mark.parametrize("url", ["https://ollama.com", "http://10.0.0.5:11434", "http://localhost.evil.com:11434",
                                 "http://localhost@evil.com", "http://evil.com#localhost"])
def test_ollama_must_be_on_this_computer(monkeypatch, url):
    monkeypatch.setenv("OLLAMA_URL", url)
    with pytest.raises(ValidationError, match="must be this computer"):
        Settings()


# --- Memory ------------------------------------------------------------------
def test_follow_ups(demo, mock, admin):
    officer = new_officer(admin)
    case = CaseFolder(officer)
    case.add("cdr.csv", CDR + "9000010001,OUT,9000010003,14/06/2026,02:10:00,60\n"
                              "9000010001,OUT,9000010003,14/06/2026,05:10:00,60\n"
                              "9000010002,IN,9000010003,14/06/2026,02:20:00,60\n")
    assert "9000010001: 1 voice calls" in ask(case, "Calls of 9000010001 between 2 AM and 4 AM?")["content"]
    second = ask(case, "and between 1 AM and 6 AM for that number?")
    assert second["tool_calls"][0]["arguments"] == {"phone": "9000010001", "start_hour": 1, "end_hour": 6}
    assert "9000010001: 2 voice calls" in second["content"]
    third = ask(case, "9000010002?")
    assert third["tool_calls"][0]["tool"] == "night_calls" and "9000010002: 1 voice calls" in third["content"]
    ask(case, "Who does that number speak with most? top 5")


def test_a_window_does_not_leak_into_another_tool(demo, ollama):
    ollama.says("rapid_transfers", window_minutes=30)
    ask(demo["case_1"], "Credits moved out within 30 minutes?")
    ollama.says("call_to_cash", window_minutes=30)
    assert ask(demo["case_1"], "Calls near the transfers?")["tool_calls"][0]["arguments"] == {"window_minutes": 15}


def test_memory_stays_inside_one_case(officer, ollama):
    one, two = CaseFolder(officer), CaseFolder(officer)
    ollama.says("suspect_profile", entity="9000010001")
    ask(one, "Who is 9000010001?")
    # The same officer in another case: nothing carried over, even if the model tries.
    assert ask(two, "Who is that number?")["kind"] == "NEEDS_DETAIL"
    assert "9000010001" not in json.dumps(ollama.requests[-1]["messages"][1:])
    assert ask(one, "Who is that number?")["kind"] == "NOT_IN_RECORDS"
    assert "9000010001" in json.dumps(ollama.requests[-1]["messages"][1:])
    texts = [m["content"] for m in officer.get(two.url + "/chat").json()["messages"]]
    assert len(texts) == 2 and "9000010001" not in "".join(texts)


def test_history_pages_and_other_officers(mine, mock, admin):
    for n in range(3):
        ask(mine, f"hello {n}")
    page = mine.officer.get(mine.url + "/chat", params={"limit": 4}).json()
    assert page["has_more"] and [m["role"] for m in page["messages"]] == ["USER", "ASSISTANT"] * 2
    older = mine.officer.get(mine.url + "/chat", params={"before_id": page["messages"][0]["id"]}).json()
    assert [m["content"] for m in older["messages"]][0] == "hello 0" and not older["has_more"]
    other = new_officer(admin)
    assert code(other.get(mine.url + "/chat")) == (404, "CASE_NOT_FOUND")
    assert code(other.post(mine.url + "/chat", json={"message": "hi"})) == (404, "CASE_NOT_FOUND")


# --- Privacy -----------------------------------------------------------------
def test_audit_has_the_hash_and_never_the_text(mine, mock, sql, admin):
    question = "9000019999 யாருடைய எண்?"
    answer = ask(mine, question)
    stored = sql("SELECT role::text, content, citations, model_version FROM chat_messages WHERE case_id = %s "
                 "ORDER BY id", mine.info["id"]).fetchall()
    assert [(r[0], r[1]) for r in stored] == [("USER", question), ("ASSISTANT", answer["content"])]
    assert stored[1][3] == "mock-keywords-1" and stored[1][2] == answer["citations"]
    row = sql("SELECT query_hash, model_version, audit_logs::text FROM audit_logs WHERE case_id = %s "
              "AND action = 'CHAT_QUERY'", mine.info["id"]).fetchone()
    assert row[:2] == (keyed_hash(question), "mock-keywords-1")
    assert "9000019999" not in row[2] and "யாருடைய" not in row[2]
    assert admin.get("/admin/audit/verify").json()["is_valid"] is True
    with pytest.raises(Exception, match="permission denied"):
        from sqlalchemy import text
        from backend.db.database import get_engine
        with get_engine().begin() as connection:
            connection.execute(text("UPDATE chat_messages SET content = 'x'"))


@pytest.mark.parametrize("message", ["", "   ", "a\x00b", "x" * 1001, None, 5])
def test_bad_messages(mine, mock, message):
    assert mine.officer.post(mine.url + "/chat", json={"message": message}).status_code == 422


def test_odd_messages_are_harmless(demo, mock):
    for message in ("'; DROP TABLE cases; --", "%s {phone} {0} \\", "😀", "<script>alert(1)</script> 9000010001",
                    "31/02/2026 balance 900100200301", "between 99 and 100 am", "top 0 contacts", "9" * 500):
        ask(demo["case_1"], message)


# --- "Nothing found" is not the same as "no record" --------------------------
def test_missing_records_are_not_reported_as_zero(mine, demo, mock):
    assert "no parsed Call records" in ask(mine, "Night calls?")["content"]
    assert ask(demo["case_1"], "Night calls of 9000010001 on 5 July?")["kind"] == "NOT_IN_RECORDS"
    other = ask(demo["case_1"], "Top contacts of 9000010002")
    assert other["kind"] == "NOT_IN_RECORDS" and "60 voice calls" in other["content"]
    in_range = ask(demo["case_1"], "Night calls of 9000010001 on 10 June?")
    assert in_range["kind"] == "ANSWER" and "0 voice calls" in in_range["content"] and in_range["citations"]


def test_balance_inside_the_statement(mine, mock):
    head = BANK
    mine.put("old_first.csv", head + "14/06/2026,a,,,100,100\n14/06/2026,b,,,50,150\n16/06/2026,c,,20,,130\n")
    mine.put("new_first.csv", head.replace("900100200301", "900100200777")
             + "16/06/2026,c,,20,,130\n14/06/2026,b,,,50,150\n14/06/2026,a,,,100,100\n")
    mine.parse(*mine.scan().values())
    for account in ("900100200301", "900100200777"):
        assert "₹150.00" in ask(mine, f"Balance of {account} on 15 June 2026")["content"]
        assert "₹130.00" in ask(mine, f"Balance of {account}")["content"]
        assert ask(mine, f"Balance of {account} on 13/06/2026")["kind"] == "NOT_IN_RECORDS"


def test_who_was_paid(demo, mock):
    for question in ("Who did the victim 9000020002 pay?", "900100200501 la irundhu panam yaarukku pochu?"):
        answer = ask(demo["case_2"], question)
        lines = answer["content"].split("\n")
        start = next(i for i, line in enumerate(lines) if "900100200501" in line and "↔" not in line)
        assert "900100200301" in lines[start + 1] and "₹1,50,000.00" in lines[start + 1]
        assert "9000020001@demoupi" in lines[start + 2] and "₹90,000.00" in lines[start + 2]
        assert ("bank_victim_account.csv", 20) in rows(answer)
    # This phone is not linked to any statement held, so nobody's payments are shown.
    assert ask(demo["case_2"], "Who did 9000020001 pay?")["kind"] == "NOT_IN_RECORDS"


def test_filters_reach_the_answer(demo, ollama):
    ollama.says("call_forwarding_indicators")
    answer = ask(demo["case_1"], "Was a call from 9000010001 forwarded on 14 June?")
    assert "9000010001: 1 call-forwarding records" in answer["content"] and "not applied" not in answer["content"]
    ollama.says("identity_links")
    content = ask(demo["case_1"], "Which account belongs to 9000010001?")["content"]
    assert "900100200301" in content and "9000010002" not in content


@pytest.mark.parametrize("value", ["001017007770012", "203.0.113.77", "9000010002@demoupi"])
def test_a_named_device_ip_or_upi_is_always_looked_up(demo, ollama, value):
    ollama.says("identity_links")
    answer = ask(demo["case_1"], f"Is {value} used here?")
    assert answer["tool_calls"][0] == {"tool": "suspect_profile", "arguments": {"entity": value}, "kind": "ANSWER"}


# --- Every tool, every language ----------------------------------------------
@pytest.mark.parametrize("language", ["EN", "TA", "TANGLISH"])
@pytest.mark.parametrize("name", ["case_1", "case_2"])
def test_every_tool_answers_with_citations(demo, ollama, name, language):
    phone, account = {"case_1": ("9000010001", "900100200301"), "case_2": ("9000020001", "900100200501")}[name]
    for tool, spec in TOOLS.items():
        ollama.says(tool)
        needed = {"phone": f"{phone} 9000010002", "account": account, "entity": phone}.get(spec.needs, "")
        answer = ask(demo[name], f"question {needed}", language=language)
        assert answer["language"] == language and answer["tool_calls"][0]["tool"] == tool
        assert answer["citations"], tool
        assert "None" not in answer["content"] and "{" not in answer["content"]


def test_templates_are_complete():
    for key, texts in TEXT.items():
        names = [{n for _, n, _, _ in string.Formatter().parse(t) if n is not None} for t in texts]
        assert len(texts) == 3 and all(texts) and names[0] == names[1] == names[2], key
        assert not re.search(r"[\u0B80-\u0BFF]", texts[0] + texts[2]), key


# --- Reading the question ----------------------------------------------------
@pytest.mark.parametrize("text, language", [
    ("Show night calls", "EN"), ("இரவு அழைப்புகள்", "TA"), ("Night calls evlo irukku?", "TANGLISH"),
    ("WhatsApp செய்திகள் எங்கே?", "TA"), ("Who is முருகன்?", "TA"), ("What is the total?", "EN"),
    ("Endha legal section podalam?", "TANGLISH"), ("Is there a link in Chennai?", "EN")])
def test_language(text, language):
    assert detect_language(text) is ChatLanguage(language)


def test_short_follow_up_keeps_the_language():
    assert detect_language("9000010002?", ChatLanguage.TA) is ChatLanguage.TA


@pytest.mark.parametrize("text, hours", [
    ("between 2 AM and 4 AM", (2, 4)), ("2 முதல் 4 மணி", (2, 4)), ("night 2 to 4 mani", (2, 4)),
    ("10 PM to 5 AM", (22, 5)), ("10 to 5 am", (22, 5)), ("between 2 and 4 pm", (14, 16)), ("11 to 1 pm", (11, 13)),
    ("at night from 8 to 11", (20, 23)), ("afternoon 1 to 3", (13, 15)), ("midnight to 4 am", (0, 4)),
    ("10 pm to midnight", (22, 24)), ("between 14:00 and 16:00 hrs", (14, 16)), ("between 2:30 am and 4 am", None),
    ("accounts 2 and 4", None), ("இரவு 11 முதல் 3 மணி", (23, 3))])
def test_clock_hours(text, hours):
    assert read_facts(text, 2026).hours == hours


@pytest.mark.parametrize("text, days", [
    ("5 July 2026", ("2026-07-05",) * 2), ("July 5, 2026", ("2026-07-05",) * 2), ("2026 ஜூலை 5", ("2026-07-05",) * 2),
    ("July 5 2026 balance", ("2026-07-05",) * 2), ("on 05/07/2026", ("2026-07-05",) * 2),
    ("2026-07-05", ("2026-07-05",) * 2), ("June 14", ("2026-06-14",) * 2), ("14th June", ("2026-06-14",) * 2),
    ("ஜூன் 14 முதல் ஜூன் 16", ("2026-06-14", "2026-06-16")), ("in June", ("2026-06-01", "2026-06-30")),
    ("14/06/2026 to 16/06/2026", ("2026-06-14", "2026-06-16")), ("may 9000010001 call", None), ("no date", None)])
def test_dates(text, days):
    assert read_facts(text, 2026).dates == (days and tuple(map(date.fromisoformat, days)))


def test_numbers_and_accounts():
    facts = read_facts("Did +91 90000 10001 pay a/c 900100200301 or X@demoupi from 203.0.113.77 in ௩௦ நிமிடங்கள்", 2026)
    assert facts.of_kind("PHONE") == ["9000010001"] and facts.of_kind("BANK_ACCOUNT") == ["900100200301"]
    assert facts.of_kind("UPI") == [] and facts.of_kind("IP") == ["203.0.113.77"] and facts.minutes == 30
    assert read_facts("top 5 contacts within 2 hours", 2026).limit == 5
    assert read_facts("top 5 contacts within 2 hours", 2026).minutes == 120


def test_leading_zeros_are_kept(mine, mock):
    assert read_facts("IMEI 001017007770012", 2026).entities[0]["IMEI"] == "001017007770012"
    assert read_facts("call from 09000010001", 2026).of_kind("PHONE") == ["9000010001"]
    mine.put("zeros.csv", BANK.replace("900100200301", "0012345678901") + "14/06/2026,a,,,100,100\n")
    mine.parse(*mine.scan().values())
    assert "₹100.00" in ask(mine, "Balance of 0012345678901")["content"]
    assert ask(mine, "Who is 0012345678901?")["kind"] == "ANSWER"


def test_guard_patterns_do_not_fire_on_ordinary_questions(key):
    for q in key["chat_tests"][:6] + key["chat_tests"][7:]:
        for language in LANGUAGES:
            assert absent_topic(q[language]) is None and not asks_for_law(q[language]), q[language]
