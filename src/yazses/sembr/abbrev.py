"""Which full stops belong to an abbreviation rather than end a sentence. Pure.

The rule is deliberately lopsided: a missing line break is cosmetic, a wrong one is typed
into the user's text as Enter. So a doubtful full stop does not break.
"""
from __future__ import annotations

import re


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# All entries are written without the final dot.

# A title before a name. Matched only when capitalised, so "5 ms." still ends a sentence.
_TITLES = {
    "en": _words("Dr Mr Mrs Ms Prof Rev Gen Sgt Capt Lt Col Sen Gov Hon Fr Mt"),
    "de": _words("Dr Prof Hr Fr"),
    "fr": _words("Dr Pr Mme Mlle Me"),
    "es": _words("Dr Dra Sr Sra Srta Prof Profa"),
    "tr": _words("Dr Prof Doç Av Sn"),
    "ar": _words("د أ"),
}

# Always followed by more of the same sentence (compared in lower case).
_NEVER_FINAL = {
    "en": _words("e.g i.e cf vs viz approx incl"),
    "de": _words("z.b d.h u.a bzw vgl ca ggf"),
    "fr": _words("p.ex c.-à-d cf"),
    "es": _words("p.ej cf"),
    "tr": _words("örn bkz yak"),
}

# An abbreviation only when a number follows: "No. 5", but "The answer is no. Then".
_BEFORE_NUMBER = {
    "en": _words("no fig figs eq sec ch vol p pp art jan feb mar apr jun jul aug sep sept oct nov dec"),
    "de": _words("nr abb s bd kap"),
    "fr": _words("no n p fig art chap vol"),
    "es": _words("no núm pág p fig art cap vol"),
    "tr": _words("no s md"),
}

# Can close a sentence or sit inside one (compared in lower case).
_MAY_END = {
    "en": _words("etc jr sr inc ltd co corp st al"),
    "de": _words("usw etc"),
    "fr": _words("etc"),
    "es": _words("etc"),
    "tr": _words("vb vs"),
}

# A capitalised word from this list after an ambiguous full stop starts a new sentence.
# Names, weekdays and German nouns are capitalised mid-sentence, so a capital is not enough.
_STARTERS = {
    "en": _words(
        "The This That These Those Then There They We He She It I You But And So However "
        "Also Now If When What Why How Please Thanks"
    ),
    "de": _words("Der Die Das Dies Dann Er Sie Es Wir Ich Aber Und Also Jetzt Wenn Was Wie Bitte"),
    "fr": _words("Le La Les Ce Cette Il Elle Ils Elles On Nous Je Mais Et Puis Donc Ensuite"),
    "es": _words("El La Los Las Este Esta Él Ella Ellos Nosotros Yo Pero Y Luego Entonces Ahora"),
    "tr": _words("Bu Şu O Ben Biz Sonra Ama Ve Şimdi"),
}

# "p.m", "U.S", "a.m": single letters joined by dots.
_DOTTED = re.compile(r"(?:[^\W\d_]\.)+[^\W\d_]")
_OPENERS = "([{\"'“‘«¿¡"


def ends_sentence(before: str, after: str, language: str = "en") -> bool:
    """Whether the full stop closing *before* ends a sentence, given the text *after* it.

    *before* includes the dot. A language without its own tables, ``auto`` included,
    uses the English ones.
    """
    words = before.split()
    last = words[-1].lstrip(_OPENERS) if words else ""
    if not last.endswith(".") or last.endswith(".."):
        return True
    stem = last[:-1]
    low = stem.lower()
    lang = (language or "").lower().split("-")[0]
    if lang not in _TITLES:
        lang = "en"
    following = after.split(None, 1)
    nxt = following[0].lstrip(_OPENERS) if following else ""

    never = _NEVER_FINAL.get(lang, ())
    # Written with a space too: "p. ej.", "z. B.".
    previous = words[-2].lstrip(_OPENERS).lower() if len(words) > 1 else ""
    spaced = {f"{low}.{nxt.rstrip('.,;:').lower()}", f"{previous}{low}"}
    if stem in _TITLES[lang] or low in never or not spaced.isdisjoint(never):
        return False
    if low in _BEFORE_NUMBER.get(lang, ()) and nxt[:1].isdigit():
        return False
    initial = len(stem) == 1 and stem.isupper() and stem != "I"
    if initial or low in _MAY_END.get(lang, ()) or _DOTTED.fullmatch(stem):
        return nxt.rstrip(".,;:!?").split("'")[0].split("’")[0] in _STARTERS.get(lang, ())
    return True
