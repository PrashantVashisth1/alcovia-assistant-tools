"""Conservative FAQ retrieval for a small, known set of programme policies."""

import re
from typing import Any

from app.auth import serialize_faq
from app.models import Role


def _normalize(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.casefold())
    return " ".join("programme" if word == "program" else word for word in words)


# Each key names distinctive words in an FAQ question. Only the seed files supply
# answers, dates and audiences. A generic match on "policy" or "session" is unsafe.
_TOPICS = {
    "reschedule": (
        r"reschedul\w*|re schedul\w*|postpon\w*|"
        r"(?:move|moving|shift|change|switch).*(?:sessions?|timings?|time|slot|date)|"
        r"sessions? (?:time change|notice|limit)|(?:notice|advance|hours before).*sessions?|"
        r"sessions?.*(?:move|postpone|shift)"
    ),
    "refund": r"refund\w*|reimburse\w*|money back",
    "paused": r"paus\w*|freez\w*|on hold|(?:break|time off).*(?:exams?|travel)",
    "misses": (
        r"(?:miss(?:ed|es|ing)?|skip(?:ped)?|absent)\b.*\b(?:sessions?|class(?:es)?)|"
        r"no show|(?:session|class) missed"
    ),
    "change mentor": (
        r"(?:chang\w*|switch\w*|replac\w*|different|new) (?:my |the |our )?"
        r"(?:(?:child|teen|son|daughter) s )?mentors?(?! sessions?)|"
        r"mentor (?:change|switch|replacement)"
    ),
    "long session": r"(?:session|check in) (?:length|duration)",
    "contact coach": (
        r"(?:contact|reach|messag\w*|talk|speak|chat|connect).*coach(?:es)?|"
        r"coach\w* (?:to )?(?:contact|respond\w*|repl\w*|response time)"
    ),
    "progress report": (
        r"(?:progress|monthly|parent\w*) (?:reports?|updates?)|"
        r"parents?.*(?:reports?|updates?|how often|progress)|report frequency"
    ),
    "progress tracked": (
        r"(?:track\w*|monitor\w*|log\w*|measur\w*).*progress|"
        r"progress (?:tracked|tracking|logged|measured|monitored)"
    ),
    "roadmap": r"roadmaps?|road maps?|milestones?",
    "download": (
        r"download|install|app link|link (?:to|for) (?:the )?(?:mobile )?app|"
        r"(?:get|find) (?:the )?(?:alcovia )?(?:mobile )?app$"
    ),
    "workshops": r"workshops?|work shops?",
    "payment": r"payments?|pay|paying|upi|net banking|cards?|instal+ments?|quarterly",
    "sibling": r"siblings?|second child|family discount|(?:brother|sister).*discount",
    "winter": r"winter (?:break|holidays?|vacation)|holidays?|christmas|new year|30 (?:dec|december)|3 (?:jan|january)",
    "data": r"privacy|data protection|(?:student|my|personal) data|(?:access|see|view|visible).*data",
    "retention": r"retention|renewal discount|discount.*(?:renewal|offer|approval|retain)",
    "escalation": r"escalat\w*|sla",
    "support": r"support|working hours|whatsapp (?:availability|hours|timings?)|(?:time|hours|available).*whatsapp",
    "certificate": r"certificat\w*|portfolio",
    "university": r"universit\w*|college|admissions?|applications?",
    "alcovia programme": (
        r"age (?:group|range|limit)|who can join|how long is (?:the )?(?:alcovia )?programme|"
        r"^(?:what is |tell me about |explain )?(?:the )?(?:alcovia(?: programme)?|programme)$|"
        r"^who is (?:the )?(?:alcovia(?: programme)?|programme) for$"
    ),
}
_MATCHERS = [
    (set(topic.split()), re.compile(r"\b(?:" + pattern + r")\b"))
    for topic, pattern in _TOPICS.items()
]


def _topics(query: str) -> list[set[str]]:
    topics = [words for words, pattern in _MATCHERS if pattern.search(query)]
    if topics:
        return topics

    # Interpret ambiguous terms only in context. "How long can I pause?" and
    # "How long is a session?" have different answers.
    words = set(query.split())
    if words & {"session", "sessions", "mentor", "mentors", "check"} and (
        words & {"length", "duration", "minutes", "last", "long"}
    ):
        return [{"long", "session"}]
    if query in {"whatsapp", "whatsapp availability", "customer service hours"}:
        return [{"support"}]
    if query in {"progress", "student progress"}:
        return [{"progress", "tracked"}]
    return []


def search_faqs_for_role(
    faqs: list[dict[str, Any]], query: str, role: Role
) -> list[dict[str, Any]]:
    """Prefer exact questions, then return only visible, supported topics."""
    normalized = _normalize(query)
    visible = [
        (_normalize(faq["question"]), faq)
        for faq in faqs
        if faq["audience"] == "all" or (role == "coach" and faq["audience"] == "internal")
    ]
    for question, faq in visible:
        if normalized == question:
            return [serialize_faq(faq)]

    matches = []
    for topic in _topics(normalized):
        for question, faq in visible:
            if topic.issubset(question.split()) and faq not in matches:
                matches.append(faq)
    return [serialize_faq(faq) for faq in matches]
