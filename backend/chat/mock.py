"""OLLAMA_MOCK=true: choose the tool by keywords, without a language model.

For tests and frontend work. It understands far fewer ways of asking than a model,
and answers say so through model_version "mock-keywords-1".
"""

import re
from typing import Any

# First match wins, so specific patterns come before general ones.
_WORDS: list[tuple[str, str]] = [
    ("next_steps", r"what next|next step|what should i do|what (?:is|are) missing|\bgaps?\b|அடுத்த|adutha|aduthu|next enna"),
    ("cross_case_graph", r"other cases?|another case|across cases|மற்ற வழக்கு|வேறு வழக்கு|(?:vera|matha) case"),
    ("account_balance", r"balance|இருப்பு|iruppu"),
    ("call_to_cash", r"(?:calls?|அழைப்பு).*(?:transfer|bank|money|cash|பரிமாற்ற|பண)|(?:transfer|bank|money|பரிமாற்ற|பண).*"
                     r"(?:calls?\b|அழைப்பு)"),
    ("money_counterparties", r"\b(?:pay|paid)\b|sent money|got money|where did the money|money (?:go|went|come|came)|"
                             r"யாருக்கு.*(?:பண|அனுப்ப)|panam.*(?:yaaru|enga)|yaaru\w* panam"),
    ("rapid_transfers", r"moved out|quick|rapid|within \d+ min|credit.*debit|வெளியே அனுப்ப|உடனே|\d+ நிமிட|odane|\d+ min\w* kulla"),
    ("round_amount_transfers", r"round|முழுத்?\s?தொகை"),
    ("call_forwarding_indicators", r"forward|divert|திருப்பி"),
    ("activity_spikes", r"spike|unusual|வழக்கத்தை விட|vazhakkam"),
    ("busiest_days", r"busiest|which day|எந்த நாள|endha naal|busy"),
    ("first_last_calls", r"first.*last|last call|first call|முதல் அழைப்பு|கடைசி அழைப்பு|kadaisi|mudhal call"),
    ("unique_vs_repeat_contacts", r"unique|repeat|how many (?:different )?(?:contacts|numbers)|எத்தனை எண்"),
    ("top_contacts", r"top|most|contacts|அதிகம்|அதிகமாக|adhigama"),
    ("night_calls", r"night|\d\s*(?:am|pm)\b|இரவு|அதிகாலை|மணி|\bmani\b|iravu"),
    ("identity_links", r"link|belongs?|இணைப்பு|சொந்த"),
    ("case_records", r"which files|what (?:records|files|data)|கோப்பு|enna files|enna records"),
    ("timeline", r"timeline|what happened|sequence|காலவரிசை|என்ன நடந்த|enna nadandh"),
    ("suspect_profile", r"\bwho\b|profile|details|about|யார்|விவரம்|yaar|pathi"),
]
_PATTERNS = [(tool, re.compile(p, re.IGNORECASE)) for tool, p in _WORDS]

_SAME = re.compile(r"\b(?:that|this|same|his|her|their|its|he|she|him|andha|antha|adhe|avar\w*|avan\w*)\b|அந்த|அதே|அவர",
                   re.IGNORECASE)


def choose_by_keywords(question: str, last_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for tool, pattern in _PATTERNS:
        if pattern.search(question):
            # agent.py checks these like any other model output.
            earlier = last_calls[0]["arguments"] if last_calls and _SAME.search(question) else {}
            return [{"tool": tool, "arguments": earlier}]
    return last_calls[:1] if re.search(r"\d", question) else []     # "and 9000010002?"
