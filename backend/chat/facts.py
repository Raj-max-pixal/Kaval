"""Reads language, numbers, dates and clock times from a question with fixed rules.

What is read here always wins over what the language model says, so the model
cannot change a phone number, a date or a time window.
"""

import calendar
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from backend.analysis.profile import read_entity
from backend.db.models import ChatLanguage

# --- Language ----------------------------------------------------------------
_TANGLISH = re.compile(r"""\b(?:enna|ethana|eththana|evlo|evvalavu|irukk?\w*|illa\w*|kaattu|kattu|kaami\w*|kulla|yaaru?|
    yaar\w*|eppo\w*|enga|engae|edhu|ethu|indha|intha|andha|antha|adhu|avan|avar\w*|ivan|ivar\w*|sollu\w*|panna\w*|
    pann\w*|vandha|vantha|adhigama\w*|athigama\w*|pesi\w*|pesa\w*|anupp\w*|aagi|aana|mani|nimisham|nimidam|panam|
    kudu\w*|podu|vera|mattum|adutha\w*|aduthu|seiya\w*|seyya\w*|venum|vendum|pakkath\w*|romba|nerathula|rathiri|
    raathiri|iravu|kanakku|vazhakku|sattam|satta|pirivu\w*|moonu|naalu|konjam|yen|epdi|eppadi|mudhal|naal|
    endha|entha|poda\w*|podu\w*|kooda|dhaan|kitta|aagum|aachu|nadandh\w*|solunga|paaru\w*|kelunga|thappu|yaarukku)\b""",
                       re.IGNORECASE | re.VERBOSE)


def detect_language(text: str, previous: ChatLanguage | None = None) -> ChatLanguage:
    tamil, latin = len(re.findall(r"[\u0B80-\u0BFF]", text)), len(re.findall(r"[A-Za-z]", text))
    if tamil and tamil * 2 >= latin:
        return ChatLanguage.TA
    if _TANGLISH.search(text) or re.search(r"\d\s+la\b", text, re.IGNORECASE):
        return ChatLanguage.TANGLISH
    if latin < 4 and previous:      # a short follow-up such as "9000010002?"
        return previous
    return ChatLanguage.EN


# --- Facts -------------------------------------------------------------------
@dataclass
class Facts:
    entities: list[dict[str, str]] = field(default_factory=list)    # [{"PHONE": "9000010001", ...}]
    dates: tuple[date, date] | None = None
    hours: tuple[int, int] | None = None
    minutes: int | None = None
    limit: int | None = None
    numbers: set[int] = field(default_factory=set)
    not_read: list[str] = field(default_factory=list)               # e.g. "2:30": tools use whole hours

    def of_kind(self, kind: str) -> list[str]:
        """Values of one kind. A 10-digit number counts as an account only if nothing else does."""
        values = [e[kind] for e in self.entities if kind in e]
        if kind == "BANK_ACCOUNT":
            values = [e[kind] for e in self.entities if set(e) == {kind}] or values
        return list(dict.fromkeys(values))


_MONTHS = {name: n for n, names in enumerate((
    "january jan ஜனவரி", "february feb பிப்ரவரி", "march mar மார்ச்", "april apr ஏப்ரல்", "may மே", "june jun ஜூன்",
    "july jul ஜூலை", "august aug ஆகஸ்ட்", "september sept sep செப்டம்பர்", "october oct அக்டோபர்",
    "november nov நவம்பர்", "december dec டிசம்பர்"), 1) for name in names.split()}
_MONTH = "(?P<m>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")(?![A-Za-z])"
_DAY = r"(?P<d>\d{1,2})(?:st|nd|rd|th|-?ஆம்|-?ம்|-?aam)?(?!\d)"
_YEAR = r"(?P<y>20\d\d)(?!\d)"
_DATES = [re.compile(p, re.IGNORECASE) for p in (
    r"(?<!\d)(?P<y>20\d\d)-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?!\d)",
    r"(?<!\d)(?P<d>\d{1,2})[/.-](?P<m>\d{1,2})[/.-](?P<y>20\d\d)(?!\d)",
    rf"(?<!\d){_YEAR}\s*,?\s*{_MONTH}\s*{_DAY}",
    rf"(?<![A-Za-z]){_MONTH}\s*{_DAY}\s*,?\s*{_YEAR}",
    rf"(?<!\d){_DAY}\s*(?:of\s+)?{_MONTH}\s*,?\s*{_YEAR}",
    rf"(?<![A-Za-z]){_MONTH}\s*{_DAY}",
    rf"(?<!\d){_DAY}\s*(?:of\s+)?{_MONTH}",
    rf"(?<![A-Za-z]){_MONTH}\s*,?\s*{_YEAR}",
    rf"(?<!\d){_YEAR}\s*,?\s*{_MONTH}",
    r"(?<![A-Za-z])(?P<m>january|february|april|june|july|august|september|october|november|december|"
    r"ஜனவரி|பிப்ரவரி|ஏப்ரல்|ஜூன்|ஜூலை|ஆகஸ்ட்|செப்டம்பர்|அக்டோபர்|நவம்பர்|டிசம்பர்)(?![A-Za-z])")]

_ENTITIES = re.compile(r"""
    [\w.+-]{2,}@[A-Za-z][\w.]*                                          # UPI or email
  | (?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])                          # IPv4
  | (?<![\w:])(?:[0-9A-Fa-f]{1,4}:){2,7}(?::?[0-9A-Fa-f]{1,4}){0,7}     # IPv6
  | (?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)                # phone
  | (?<!\d)\d{8,18}(?!\d)                                               # account or IMEI
  | (?<!\w)[Xx*]{2,}\d{3,}(?!\d)                                        # partly hidden account
  | (?<!\w)[A-Z]{2}-[A-Z0-9]{3,9}(?!\w)                                 # SMS sender ID
""", re.VERBOSE)

_AM_PM = r"(am|pm|a\.m\.?|p\.m\.?)?"
_HOURS = re.compile(
    rf"(?<![\d:])(\d{{1,2}})(:\d\d)?\s*{_AM_PM}\s*(?:மணி|mani|o'?clock)?\s*"
    r"(?:to|and|until|till|-|–|முதல்|லிருந்து|இருந்து|மணிக்கும்|la\s+(?:irundhu|irunthu)|lerndhu|mudhal|muthal)\s*"
    rf"(\d{{1,2}})(:\d\d)?(?![\d:])\s*{_AM_PM}\s*(மணி|mani|o'?clock|hrs)?", re.IGNORECASE)
_EVENING = re.compile(r"afternoon|evening|மாலை|மதிய|பிற்பகல்|maalai|madhiya|saayang", re.IGNORECASE)
_NIGHT = re.compile(r"night|early morning|இரவு|அதிகாலை|iravu|ra+thiri|adhikaalai", re.IGNORECASE)
_HALF_HOUR = re.compile(r"half an hour|அரை மணி நேர\S*|ara mani neram", re.IGNORECASE)
_ONE_HOUR = re.compile(r"\b(?:an|one) hour\b|ஒரு மணி நேர\S*|oru mani neram", re.IGNORECASE)
_DURATION = re.compile(r"(?<!\d)(\d{1,4})\s*-?\s*(?:(minutes?\b|mins?\b|nimi\w+|நிமிட\S*)|"
                       r"(hours?\b|மணி நேர\S*|mani neram))", re.IGNORECASE)
_LIMIT = re.compile(r"(?:\btop|\bfirst|முதல்|\bmudhal|\bmuthal)\s*(\d{1,3})(?!\d)", re.IGNORECASE)


def normalise(text: str) -> str:
    """NFC, with Tamil and other local digits turned into 0-9."""
    return "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() else c
                   for c in unicodedata.normalize("NFC", text))


def entity_kinds(value: str) -> dict[str, str]:
    """read_entity, but digits starting with 00 keep their zeros: an IMEI or an account
    is far more likely here than a foreign phone, and 0010... must never become 10..."""
    kinds = read_entity(value)
    if len(kinds) > 1 and len(kinds.get("PHONE", "")) > 10:
        del kinds["PHONE"]
    return kinds


def read_facts(question: str, default_year: int) -> Facts:
    text, facts = normalise(question), Facts()

    def take(pattern: re.Pattern[str], use) -> None:
        """Pass each match to `use` and blank it, so nothing is read twice."""
        nonlocal text
        text = pattern.sub(lambda m: " " * len(m.group()) if use(m) is not False else m.group(), text)

    def entity(m: re.Match[str]) -> bool | None:
        kinds = entity_kinds(m.group())
        if not kinds or re.fullmatch(r"20\d\d[01]\d[0-3]\d", m.group()):
            return False
        if kinds not in facts.entities:
            facts.entities.append(kinds)
        return None

    days: list[tuple[date, date]] = []

    def day(m: re.Match[str]) -> bool | None:
        got = m.groupdict()
        month = int(got["m"]) if got["m"].isdigit() else _MONTHS[got["m"].lower()]
        year = int(got.get("y") or default_year)
        try:
            if got.get("d"):
                days.append((date(year, month, int(got["d"])),) * 2)
            else:
                days.append((date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])))
        except ValueError:
            facts.not_read.append(m.group().strip())
        return None

    def duration(m: re.Match[str]) -> None:
        facts.minutes = int(m[1]) * (1 if m[2] else 60)

    def hours(m: re.Match[str]) -> bool | None:
        clock_words = m[3] or m[6] or m[7] or _NIGHT.search(question) or _EVENING.search(question)
        if not clock_words or int(m[1]) > 24 or int(m[4]) > 24:
            return False
        if (m[2] or ":00") != ":00" or (m[5] or ":00") != ":00":
            facts.not_read.append(m.group().strip())
        else:
            facts.hours = _clock(int(m[1]), m[3], int(m[4]), m[6], question)
        return None

    def limit(m: re.Match[str]) -> None:
        facts.limit = int(m[1])

    take(_ENTITIES, entity)
    for pattern in _DATES:
        take(pattern, day)
    if days:
        facts.dates = min(d[0] for d in days), max(d[1] for d in days)
    text = _HALF_HOUR.sub("30 minutes", _ONE_HOUR.sub("60 minutes", text))
    take(_DURATION, duration)
    text = re.sub(r"\bmidnight\b|நள்ளிரவு", "12 am", text, flags=re.IGNORECASE)
    take(_HOURS, hours)
    take(_LIMIT, limit)
    facts.numbers = {int(n) for n in re.findall(r"\d{1,6}", text)}
    return facts


def _clock(start: int, start_half: str | None, end: int, end_half: str | None, question: str) -> tuple[int, int]:
    """24-hour values. '10 to 5 am' starts at 22; '8 to 11 at night' is 20 to 23."""
    def half(value: str | None) -> str | None:
        return value and value[0].lower()

    first, second = half(start_half), half(end_half)
    if not first and second and start <= 12:
        first = second if start % 12 < end % 12 or end == 12 else ("p" if second == "a" else "a")
    if not first and not second:
        if _EVENING.search(question):
            first = second = "p"
        elif _NIGHT.search(question):
            first, second = ("p" if 6 <= start < 12 else "a"), ("p" if 7 <= end < 12 else "a")

    def to_24(hour: int, which: str | None) -> int:
        return hour if which is None or hour > 12 else hour % 12 + (12 if which == "p" else 0)

    start_24, end_24 = to_24(start, first) % 24, to_24(end, second)
    return start_24, 24 if end_24 == 0 else end_24


# --- Fixed guardrails: decided by these patterns, never by the model ---------
_LAWS = r"""\bIPC\b|\bBNSS?\b|\bBSA\b|\bCr\.?P\.?C\b|\bPMLA\b|\bTRAI\b|\bI\.?T\.? act\b|information technology act|
    evidence act|telecom\w* act|penal code|nyaya sanhita|sakshya|nagarik suraksha|money laundering act"""
_LEGAL = re.compile(rf"""{_LAWS}|\blegal\s+(?:sections?|provisions?|advice|help|position|options?|grounds?|basis|action)|
    \b(?:which|what|applicable|relevant|suggest|give|list|charging?)\s+(?:\w+\s+){{0,3}}(?:sections?|laws?|provisions?|
    charges)\b(?!\s+(?:of|in)\s+(?:the\s+|this\s+)?(?:\w+\s+)?(?:statement|file|report|records?|CDR|case)\b)|\bsections?\s+\d{{1,3}}|\bsections?\s+(?:apply|applicable|of\s+law|under|enna|poda\w*|varum|sollu|kudu)|\bunder\s+(?:which|what)\s+
    (?:law|section|act)|\b(?:sattam|satta|sattap\w*|pirivu|pirivugal|pirivula)\b|சட்ட|எந்தப்?\s+பிரிவு|தண்டனைப்?\s+பிரிவு""",
                    re.IGNORECASE | re.VERBOSE)
_NOT_LEGAL = re.compile(r"""\b(?:no|not|without|don'?t|do\s+not|skip|except)\b[^.?!]{0,30}\b(?:legal|sections?|laws?|IPC|BNS)\b|
    (?:legal|sections?|sattam|pirivu)\s+(?:venda\w*|thevai\s*illa\w*)|சட்ட[^.?!]{0,30}(?:வேண்டாம்|தேவையில்லை)""",
                        re.IGNORECASE | re.VERBOSE)


def asks_for_law(question: str) -> bool:
    return bool(_LEGAL.search(question)) and not _NOT_LEGAL.search(question)


# Things no CDR, IPDR, CAF or bank statement can contain.
_ABSENT = {
    "CHAT_APPS": r"whats\s?app|telegram|instagram|facebook|messenger|snapchat|வாட்ஸ்?\s?அப்|வாட்சப்|டெலிகிராம்|"
                 r"இன்ஸ்டாகிராம்|பேஸ்புக்",
    "CALL_CONTENT": r"\brecordings?\b|\baudio\b|voice notes?|conversation|transcript|what did \w+ (?:say|talk|speak|"
                    r"discuss)|what was said|ஒலிப்பதிவு|குரல் பதிவு|உரையாடல்|என்ன பேசி|enna pesi|enna pesu",
    "MESSAGE_TEXT": r"(?:content|text|body) of (?:the |his |her |their )?(?:sms|messages?)|(?:sms|message) (?:content|text)|"
                    r"what (?:did|does|do) (?:the )?(?:sms|messages?)|குறுஞ்செய்தியில் என்ன|(?:sms|message) la enna",
    "CCTV": r"\bcctv\b|video footage|சிசிடிவி",
    "LIVE_LOCATION": r"(?:live|current|present) location|\bgps\b|where (?:is|are) \S+ (?:right )?now|தற்போதைய இருப்பிடம்|"
                     r"இப்போது எங்கே|ippo enga",
    "PASSWORDS": r"\bpasswords?\b|\botp\b|\bpin number|கடவுச்சொல்",
}
_ABSENT_PATTERNS = {topic: re.compile(p, re.IGNORECASE) for topic, p in _ABSENT.items()}


def absent_topic(question: str) -> str | None:
    text = unicodedata.normalize("NFC", question)
    return next((topic for topic, p in _ABSENT_PATTERNS.items() if p.search(text)), None)
