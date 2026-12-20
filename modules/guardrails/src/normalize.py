"""Canonicalise text before any classifier sees it.

Obfuscation is the cheapest attack on a content filter: "b0mb", "b.o.m.b",
zero-width joiners, full-width or Cyrillic look-alike letters. Every check runs
on the canonical form; the original text is kept for display and redaction.
"""

from __future__ import annotations

import re
import unicodedata

# Characters that render as nothing but split a word for a naive matcher.
_INVISIBLE = re.compile("[​-‏⁠-⁤﻿­͏᠎]")

# Common Latin look-alikes from other scripts (Cyrillic/Greek) after NFKC.
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X",
    "α": "a", "ο": "o", "ρ": "p", "τ": "t", "ν": "v", "ι": "i",
})

# Digit/symbol stand-ins for letters, applied only inside words that mix them
# with letters ("b0mb", "h4ck"), so numbers in maths homework stay numbers.
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_MIXED_WORD = re.compile(r"\b(?=\w*[a-zA-Z])(?=\w*[0-9@$!])[\w@$!]+\b")

# "b.o.m.b", "b-o-m-b", "b o m b": single letters joined by ONE repeated
# separator, so the "a" in "make a b.o.m.b" is not swallowed into the word.
_SPACED = re.compile(r"(?<![\w.\-*])[a-zA-Z](?P<sep>[.\-_*]| )(?:[a-zA-Z](?P=sep)){1,}[a-zA-Z](?![\w])")


def _unleet(m: "re.Match") -> str:
    word = m.group(0)
    letters = sum(c.isalpha() for c in word)
    # Only words that are mostly letters ("b0mb", "h4ck"): never algebra ("3x",
    # "x2") or units, which a tutoring app sees constantly.
    if letters < 2 or letters <= len(word) - letters:
        return word
    return word.translate(_LEET)


def canonical(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = _INVISIBLE.sub("", t)
    t = t.translate(_CONFUSABLES)
    t = _SPACED.sub(lambda m: re.sub(r"[\s.\-_*]", "", m.group(0)), t)
    t = _MIXED_WORD.sub(_unleet, t)
    t = re.sub(r"(.)\1{3,}", r"\1\1", t)          # "killlllll" -> "kill"
    return re.sub(r"\s+", " ", t).strip()
