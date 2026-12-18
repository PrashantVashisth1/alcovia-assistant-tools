"""Check relevance as well as visibility. An unrelated public policy is still a wrong answer."""

import json

import pytest

from app.config import DATA_DIR


def search(client, query, caller="P001", role="parent"):
    response = client.post(
        "/tools/search_faqs",
        json={"caller_id": caller, "role": role, "args": {"query": query}},
    ).json()
    assert response["ok"]
    return [entry["faq_id"] for entry in response["data"]["results"]]


def test_every_question_returns_only_the_current_visible_version(client):
    rows = json.loads((DATA_DIR / "faqs.json").read_text(encoding="utf-8"))
    current = {row["question"]: row for row in sorted(rows, key=lambda row: row["updated_at"])}
    for question, row in current.items():
        assert search(client, question, "C01", "coach") == [row["faq_id"]]
        expected = [row["faq_id"]] if row["audience"] == "all" else []
        assert search(client, question) == expected
        assert search(client, question, "ST001", "teen") == expected


@pytest.mark.parametrize(("query", "first"), [
    ("explain the alcovia programme", "F001"),
    ("tell me about alcovia", "F001"),
    ("who is alcovia for", "F001"),
    ("what if student misses a class", "F005"),
    ("can i change my child's mentor", "F010"),
    ("how do we get the mobile app", "F008"),
    ("rescheduling policy", "F017"),
    ("How many hours in advance can I reschedule?", "F017"),
    ("Can I change my session time?", "F017"),
    ("Can I switch mentors?", "F010"),
    ("How long can I pause the program for?", "F011"),
    ("Can I get my money back?", "F018"),
    ("How long does a coach check-in last?", "F004"),
    ("When do parents get updates?", "F007"),
    ("How can I speak to my coach?", "F006"),
    ("WhatsApp support timings", "F022"),
    ("Can I pay in installments?", "F014"),
    ("discount for siblings", "F015"),
    ("winter holidays", "F016"),
    ("What if I missed my last session?", "F005"),
    ("Who can see my data?", "F019"),
    ("Do you help with college applications?", "F024"),
])
def test_paraphrases(client, query, first):
    assert search(client, query) == [first]


@pytest.mark.parametrize("query", [
    "scholarship policy", "retention discount", "what languages are sessions taught in",
    "can I record a mentor session?", "reset my password in the app",
    "does Alcovia provide scholarships?", "is there a military discount?",
    "what is the weather in December?", "how long is the lunch break?",
    "tell me about Alcovia scholarships", "what is the mobile app password?",
    "can I change my child's school?", "how big is the class?",
])
def test_shared_words_are_not_evidence(client, query):
    assert search(client, query) == []
