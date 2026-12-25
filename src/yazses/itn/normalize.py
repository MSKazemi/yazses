"""Entity inverse text normalization (pure) — ADR-v2-045.

A conservative, false-positive-averse rule set (stdlib ``re`` only) covering the two
highest-value, lowest-ambiguity entities: email addresses and version numbers. Higher-ambiguity
entities (URLs, dates, currency) are deferred to the neural ITN tier.
"""
from __future__ import annotations

import re

# Number words → value, enough to normalize spoken version components.
_NUM = {
    "zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

# An email: local-part "at" dotted-domain. The domain MUST contain a spoken "dot" so a plain
# "at" in ordinary speech ("meet at noon") never matches. The local part may also say
# "underscore", "dash" or "hyphen"; reading only its tail would leave the head unmasked.
_EMAIL_RE = re.compile(
    r"\b(\w+(?:\s+(?:dot|underscore|dash|hyphen)\s+\w+)*)\s+at\s+(\w+(?:\s+dot\s+\w+)+)\b",
    re.IGNORECASE,
)
# "email me at john dot doe at example dot com" has two "at"s, and the first one reads the
# local part as a domain. The second reading is tried only right after one of these cues.
_CONTACT_CUE_RE = re.compile(
    r"(?:\b(?:e-?mail|mail|reach|contact|message|ping)(?:\s+(?:me|us|him|her|them))?"
    r"|\b(?:send|write|forward)\s+(?:\w+\s+){0,3}(?:me|us|him|her|them))"
    r"\s+at\s+$",
    re.IGNORECASE,
)
# How far back a cue is looked for. Searching the whole text made a long transcript with many
# addresses take quadratic time.
_CUE_WINDOW = 120
_LOCAL_SEPARATOR_RE = re.compile(r"\s+(dot|underscore|dash|hyphen)\s+", re.IGNORECASE)
_SEPARATORS = {"dot": ".", "underscore": "_", "dash": "-", "hyphen": "-"}
# "look at example dot com" and "it is at example dot com" are sentences, not mailboxes.
# Only words nobody names a mailbox after: "info", "go", "work" or "me" stay addresses.
_COPULAS = frozenset({"is", "are", "was", "were"})
_PROSE_VERBS = frozenset("""
    look looks looked looking stare stares stared staring glance glances glanced glancing
    point points pointed pointing aim aims aimed aiming arrive arrives arrived
    available located listed hosted
""".split())
# The same verb right after one of these is the local part being dictated.
_ADDRESS_CUE_RE = re.compile(r"\b(?:e-?mail|mail|address(?:\s+is)?):?\s+$", re.IGNORECASE)
# A version: the leading word "version" anchors it, avoiding false positives on bare numbers.
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_UNITS = "one|two|three|four|five|six|seven|eight|nine"
# One version component: a compound ("twenty one", "twenty-one") or a single word.
_PART = rf"(?:(?:{_TENS})(?:\s+|-)(?:{_UNITS})\b|\w+)"
_VERSION_RE = re.compile(rf"\bversion\s+({_PART}(?:\s+point\s+{_PART})*)\b", re.IGNORECASE)
_MAGNITUDE_RE = re.compile(r"[\s-]+(?:hundred|thousand)\b", re.IGNORECASE)
_COMPOUND_RE = re.compile(rf"({_TENS})(?:\s+|-)({_UNITS})", re.IGNORECASE)
_DOT_RE = re.compile(r"\s+dot\s+", re.IGNORECASE)
_POINT_RE = re.compile(r"\s+point\s+", re.IGNORECASE)


def _num_token(tok: str):
    """One number (digits, a number word or a compound) → digit string, or None. Pure."""
    t = tok.lower()
    compound = _COMPOUND_RE.fullmatch(t)
    if compound:
        return str(_NUM[compound.group(1)] + _NUM[compound.group(2)])
    if t.isdigit():
        return t
    if t in _NUM:
        return str(_NUM[t])
    return None


#: Top-level domains a person actually speaks. A spoken address ends in one of these;
#: "at the dot matrix printer" does not. Not exhaustive on purpose -- the cost of missing
#: a rare TLD is that the user types one address by hand, and the cost of being too
#: permissive is ordinary dictation silently rewritten into an email address.
_TLDS = frozenset("""
    com org net edu gov mil int io co ai app dev me info biz tv cc us uk de fr it es
    nl be ch at se no fi dk pl cz ru ua tr gr pt ie nz au ca jp cn kr in br mx ar za
    eu xyz online site tech cloud page blog wiki news email
""".split())

#: A domain never starts with one of these; a sentence very often does. "look at **the**
#: dot com boom" is prose, and its "domain" opens with an article.
_DOMAIN_STOPWORDS = frozenset(
    "the a an this that these those my your our their his her its and or but".split()
)


def _looks_like_a_domain(domain: str) -> bool:
    """Is this dotted phrase a spoken domain rather than ordinary English? Pure.

    The original rule was "the domain must contain a spoken dot", which its comment
    justified as stopping "meet at noon". It does -- and it does not stop the far commoner
    shape, an ordinary sentence containing "at <word> dot <word>":

        "look at the dot com boom"           -> "look@the.com boom"
        "point at the dot on the screen"     -> "point@the.on the screen"
        "meet me at the dot matrix printer"  -> "meet me@the.matrix printer"

    Eight of eight realistic sentences were rewritten. Two extra conditions, both of which
    every spoken address satisfies and ordinary prose rarely does: the last label must be
    a real TLD, and the first must not be an article.
    """
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    if labels[-1] not in _TLDS:
        return False
    return labels[0] not in _DOMAIN_STOPWORDS


def _written_address(m: re.Match) -> str | None:
    """The address an ``_EMAIL_RE`` match spells, or None if it is ordinary prose. Pure."""
    domain = _DOT_RE.sub(".", m.group(2)).lower()
    if not _looks_like_a_domain(domain):
        return None
    local = _LOCAL_SEPARATOR_RE.sub(lambda s: _SEPARATORS[s.group(1).lower()], m.group(1))
    return f"{local.lower()}@{domain}"


def _is_prose_at(m: re.Match) -> bool:
    """True when the word before "at" is a verb of the sentence, not a local part. Pure.

    Only a single whole word counts: "john dot look" and "j.look" are local parts.
    """
    word = m.group(1).lower()
    before = m.string[max(0, m.start() - 24) : m.start()]
    if before.endswith(("'", "\u2019")):
        return word in ("s", "re")  # "it's at", "they're at"
    if before.endswith((".", "-", "+", "@")):
        return False
    if word in _COPULAS:
        return True
    return word in _PROSE_VERBS and not _ADDRESS_CUE_RE.search(before)


def _second_reading(text: str, m: re.Match) -> re.Match | None:
    """The address that starts where ``m``'s domain does, after a contact cue. Pure."""
    at = m.start(2)
    if not _CONTACT_CUE_RE.search(text, max(0, at - _CUE_WINDOW), at):
        return None
    later = _EMAIL_RE.match(text, at)
    if later is None or _written_address(later) is None:
        return None
    if later.group(1).split()[0].lower() in _DOMAIN_STOPWORDS:
        return None
    return later


def _emails(text: str) -> str:
    out: list[str] = []
    done = pos = 0
    while m := _EMAIL_RE.search(text, pos):
        m = _second_reading(text, m) or m
        written = None if _is_prose_at(m) else _written_address(m)
        # None leaves the words exactly as spoken. A missed address costs one hand-typed
        # line; a false one silently corrupts a sentence the user dictated.
        if written is not None:
            out += [text[done:m.start()], written]
            done = m.end()
        pos = m.end()
    return "".join(out) + text[done:]


def _versions(text: str) -> str:
    def repl(m: re.Match) -> str:
        parts = _POINT_RE.split(m.group(1))
        nums = [_num_token(p) for p in parts]
        if not nums or any(n is None for n in nums):
            return m.group(0)  # not a version number — leave "version control" etc. untouched
        if _MAGNITUDE_RE.match(m.string, m.end()):
            return m.group(0)  # "two hundred" read only in part would be a wrong number
        return "v" + ".".join(nums)

    return _VERSION_RE.sub(repl, text)


def normalize_entities(text: str) -> str:
    """Normalize spoken emails and version numbers into written form. Pure.

    Conservative by design: emails need an "at" with a dotted domain; versions need the leading
    word "version". Non-matching text is returned unchanged.
    """
    if not text:
        return text
    return _versions(_emails(text))
