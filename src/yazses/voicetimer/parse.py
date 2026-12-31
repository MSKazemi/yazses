"""Voice-timer duration parsing + command grammar (pure) — ADR-v2-093.

Turn "set a timer for 25 minutes" into seconds and a command tuple. Pure and deterministic; the
daemon schedules the alert and the TTS speaks it.
"""
from __future__ import annotations

import re

_UNIT_SECONDS = {
    "second": 1, "seconds": 1, "sec": 1, "secs": 1,
    "minute": 60, "minutes": 60, "min": 60, "mins": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600,
}
_NUM_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "half": 0.5, "quarter": 0.25,
}
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_ONES = "one|two|three|four|five|six|seven|eight|nine"
# "twenty five" / "forty-five" is one number. Reading only its last word set a 5 minute
# timer for a 25 minute request.
_COMPOUND = re.compile(rf"\b({_TENS})[\s-]+({_ONES})\b", re.IGNORECASE)
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_QUANTITY = r"\d+(?:\.\d+)?|" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True))
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?)"
_THREE_QUARTERS = r"(?:three|3)[\s-]+quarters?"
# What may stand between "N and" and the unit.
_FRACTION = rf"(?:{_THREE_QUARTERS}|(?:a[\s-]+)?(?:half|quarter))"
_UNIT_AHEAD = rf"[\s-]+(?:of\s+)?(?:an?\s+)?{_UNIT}"
_TERM = re.compile(
    # "three quarters of an hour" is one quantity, not a "quarter" with "three" ignored
    rf"\b({_THREE_QUARTERS}|{_QUANTITY})"
    rf"(?:[\s-]+and[\s-]+({_FRACTION}))?"  # "one and three quarter hours"
    # "5 minutes", "five-minute", "5min". Only digits may touch the unit: "asec" is a word.
    rf"(?:\s+(?:of\s+)?(?:an?\s+)?|-|(?<=\d))({_UNIT})\b"
    # "an hour and a half", but not "an hour and a half minute"
    rf"(?:[\s-]+and[\s-]+({_THREE_QUARTERS}|a[\s-]+(?:half|quarter))\b(?!{_UNIT_AHEAD}))?",
    re.IGNORECASE,
)
# The three below find a fraction that _TERM would drop or misread; no timer beats a wrong one.
# "two quarter hours", "one and two quarter hours": the count before the fraction is unread.
_UNREAD_COUNT = re.compile(
    rf"\b(?:(?!(?:a|an|one|half|quarter)\b)(?:{_QUANTITY})|(?:{_QUANTITY})[\s-]+and(?:[\s-]+an?)?)"
    r"[\s-]+$",
    re.IGNORECASE,
)
# "an hour and a third", "an hour and two quarters"
_UNREAD_TAIL = re.compile(
    rf"[\s-]+and[\s-]+(?:(?:{_QUANTITY})[\s-]+)?(?:half|quarters?|thirds?|fourths?)\b"
    rf"(?!{_UNIT_AHEAD})",
    re.IGNORECASE,
)
# "1 1/2 hours" would otherwise be read as "2 hours"
_SLASH_FRACTION = re.compile(rf"\d\s*/\s*\d+(?:{_UNIT_AHEAD}|[\s-]*{_UNIT})\b", re.IGNORECASE)
# "a hundred and twenty minutes" is not read; refusing beats a 20 minute timer. Only number
# words may stand before the unit: "pay five hundred dollars in 10 minutes" is 10 minutes.
_TOO_BIG = re.compile(
    rf"\b(?:hundred|thousand)(?:[\s-]+(?:and|of|\d+|{_QUANTITY}))*[\s-]*{_UNIT}\b",
    re.IGNORECASE,
)


def _quantity(token: str) -> float:
    token = token.lower()
    if token in _NUM_WORDS:
        return _NUM_WORDS[token]
    if token.endswith(("quarter", "quarters")):
        return 0.75 if token.startswith(("three", "3")) else 0.25
    if token.endswith("half"):
        return 0.5
    return float(token)


def parse_duration(text: str):
    """Parse a spoken duration into whole seconds, or ``None``. Pure.

    Handles "25 minutes", "2 hours 30 minutes", "an hour", "half an hour",
    "one and three quarter hours". A fraction it cannot place gives ``None``.
    """
    spoken = _THOUSANDS.sub("", text or "")
    if _TOO_BIG.search(spoken) or _SLASH_FRACTION.search(spoken):
        return None
    spoken = _COMPOUND.sub(
        lambda m: str(_NUM_WORDS[m.group(1).lower()] + _NUM_WORDS[m.group(2).lower()]), spoken
    )
    total = 0.0
    found = False
    for m in _TERM.finditer(spoken):
        quantity = _quantity(m.group(1))
        if quantity < 1 and _UNREAD_COUNT.search(spoken[: m.start()]):
            return None
        if _UNREAD_TAIL.match(spoken, m.end()):
            return None
        for fraction in (m.group(2), m.group(4)):
            if fraction:
                quantity += _quantity(fraction)
        total += quantity * _UNIT_SECONDS[m.group(3).lower()]
        found = True
    return int(round(total)) if found else None


def format_duration(seconds: int) -> str:
    """Render seconds as a spoken-ready string ("1 hour 30 minutes"). Pure."""
    seconds = max(0, int(seconds))
    parts = []
    for label, size in (("hour", 3600), ("minute", 60), ("second", 1)):
        n, seconds = divmod(seconds, size)
        if n:
            parts.append(f"{n} {label}" + ("s" if n != 1 else ""))
    return " ".join(parts) if parts else "0 seconds"


# A timer command has to *open* the utterance. A match anywhere made "change 5 minute
# break to 10 minute break" set a timer, and this runs before spoken editing.
_LEAD = (  # politeness and fillers before the command
    r"^[\W_]*(?:(?:hey|ok|okay|so|um|uh|and|now|then|also|please|kindly|yazses|computer"
    r"|alright|all\s+right|yeah|yes|oh|hmm|well|actually|just|maybe|never\s*mind|thank\s+you"
    r"|go\s+ahead\s+and|let\s+me|(?:can|could|would|will)\s+you"
    # "i need to stop the timer", "i'd like you to set one"
    r"|(?:i|we)(?:\s+(?:want|need)|(?:'d|’d|\s+would)\s+like)(?:\s+you)?\s+to)\b[\s,.!:;-]*)*"
)
_WORD = r"[\w'’.-]+[\s,:]+"
_ARTICLE = r"(?:a|an|another)"
_DETERMINER = r"(?:the|my|our|your|this|that|all|a|an)"
_AMOUNT = rf"(?:(?:{_QUANTITY}|{_TENS}|{_UNIT}|quarters|hundred|thousand|and|of)(?![a-z])[\s,-]*)"
_KEYWORD = r"(?:timer|alarm|break)\b"
# Words between "take a" and the keyword: not "take a look at the timer"
_GAP = r"(?:(?!(?:the|at|about|of|to|that)\b)[\w'’.-]+[\s,:]+)"
# "replace timer 5 minutes with ...": not a word that names a kind of timer
_EDIT_VERB = (
    r"(?:change|replace|delete|remove|erase|undo|redo|insert|type|write|select|copy|cut|paste"
    r"|move|rename|fix|correct|edit|update|rewrite|append|scratch)\b"
)
_SET_COMMAND = re.compile(
    _LEAD
    + "(?:"
    # "remind me in an hour", "in 10 minutes remind me to stretch"
    + rf"(?:(?:in|after)\s+)?(?:{_AMOUNT}+(?:from\s+now[\s,]+)?)?remind(?:er)?\b"
    # "set a timer for ...", "in 5 minutes set an alarm"
    + rf"|(?:(?:in|after|for)\s+{_AMOUNT}+)?"
    + r"(?:set|start|begin|create|launch|schedule|let(?:'s|’s|\s+us)\s+(?:set|start))\b[\s,]+"
    + rf"(?:(?:me|us|up)\s+)*(?:{_WORD}){{0,8}}?{_KEYWORD}"
    # "let's take a 5 minute break", "I need a 5 minute timer". These verbs open ordinary
    # sentences too, so an article or an amount has to follow.
    + r"|(?:(?:i|we)\s+(?:need|want)|i(?:'d|’d|\s+would)\s+like|let(?:'s|’s|\s+us)\s+(?:take|have|do)"
    + r"|run|give\s+me|get\s+me|take|have)\b[\s,]+"
    + rf"(?:(?:me|us)\s+)*(?=(?:{_ARTICLE}\b|{_AMOUNT})){_GAP}{{0,6}}?{_KEYWORD}"
    # "make" and "add" also open edits ("make the 5 minute break ..."), so they need "a"
    + rf"|(?:make|add|put)\s+(?:(?:me|us|in|on)\s+)*{_ARTICLE}\s+{_GAP}{{0,6}}?{_KEYWORD}"
    # "timer 5min", "break in 20 minutes", "pomodoro timer for 25 minutes"
    + rf"|(?:{_ARTICLE}\s+)?(?:(?!{_DETERMINER}\b|{_EDIT_VERB})[a-z'-]+\s+){{0,2}}?{_KEYWORD}"
    + rf"(?=\W*$|[\s,:.-]+(?:(?:for|in|of|after)\b|please\b|\d|{_AMOUNT}))"
    # "a half-hour timer", "25 minute pomodoro timer please"
    + rf"|(?:(?:{_ARTICLE}|one\s+more|new|quick|short)\s+)*{_AMOUNT}+(?:[a-z']+[\s-]+){{0,2}}?{_KEYWORD}"
    + r"(?=\W*$|[\s,.!-]+(?:please|for|to|from\s+now|starting|now|thanks|thank\s+you)\b)"
    + ")",
    re.IGNORECASE,
)
_CANCEL_COMMAND = re.compile(
    _LEAD
    + "(?:"
    # "cancel the timer", "stop my 5 minute timer"
    + rf"(?:cancel|stop|clear|turn\s+off|switch\s+off)\s+(?:{_DETERMINER}\s+)*"
    + rf"(?:(?!{_DETERMINER}\b)[\w'-]+[\s-]+){{0,4}}?timer\b"
    # "timer off", "turn the timer off", "the timer, stop"
    + rf"|(?:(?:turn|switch)\s+)?(?:{_DETERMINER}\s+)?(?:(?!{_EDIT_VERB})[\w'-]+\s+){{0,2}}?timer[\s,]+(?:cancel|stop|off)\b"
    + ")",
    re.IGNORECASE,
)


def parse_timer_command(text: str):
    """Parse a spoken timer command → ``("set", seconds)`` / ``("cancel", None)``, or None. Pure."""
    t = _THOUSANDS.sub("", (text or "").lower())
    if _CANCEL_COMMAND.search(t):
        return ("cancel", None)
    if _SET_COMMAND.search(t):
        secs = parse_duration(t)
        if secs:
            return ("set", secs)
    return None
