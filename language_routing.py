"""Conservative, offline, opt-in English routing. Never an accuracy guarantee.

All supported languages compete; no document-wide English shortcut. Short,
ambiguous, mixed-script and mixed-language text stays on the provider path.
Confidence is a model score, not a calibrated probability of correctness.
"""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import re
import unicodedata

PACKAGE_VERSION="2.1.1"
CONTRACT="lingua-all-high-accuracy-en-strict-v1"
MIN_LETTERS=120
MIN_WORDS=12
MIN_CONFIDENCE=.90
MIN_SPAN_WORDS=8
WORD=re.compile(r"[^\W\d_]+",re.UNICODE)
BREAK=re.compile(r"[\r\n]+|(?<=[.!?;])\s+")


def make_router():
    if version("lingua-language-detector")!=PACKAGE_VERSION:
        raise RuntimeError("Install the qualified pinned local language detector")
    from lingua import LanguageDetectorBuilder,Language
    detector=LanguageDetectorBuilder.from_all_languages().build()
    return EnglishRouter(detector,Language.ENGLISH)


class EnglishRouter:
    fingerprint=hashlib.sha256((CONTRACT+"|"+PACKAGE_VERSION).encode()).hexdigest()

    def __init__(self,detector,english):
        self.detector=detector
        self.english=english

    def _confident(self,text):
        values=self.detector.compute_language_confidence_values(text)
        return bool(values and values[0].language==self.english
                    and values[0].value>=MIN_CONFIDENCE)

    def is_english(self,text):
        if not isinstance(text,str) or not text.strip():
            return False
        # Non-ASCII letters (including scientific symbols with language
        # ambiguity) go to the existing translation route. Never normalize
        # the source or change the exact string sent to retrieval.
        if any(c.isalpha() and not c.isascii() for c in text):
            return False
        if any(unicodedata.category(c) in ("Cc","Cf") and c not in "\t\r\n"
               for c in text):
            return False
        words=WORD.findall(text)
        if len(words)<MIN_WORDS or sum(map(len,words))<MIN_LETTERS:
            return False
        if not self._confident(text):
            return False
        # No ignoring a small foreign-language note at the end of a long
        # English passage. Short alphabetic fragments are uncertain, so fall
        # back (including headings, form labels and scientific table rows).
        for span in BREAK.split(text):
            n=len(WORD.findall(span))
            if n and (n<MIN_SPAN_WORDS or not self._confident(span)):
                return False
        # The mixed-language detector can still miss very short inserts; this
        # is a qualified heuristic, not a proof of all-English source content.
        spans=self.detector.detect_multiple_languages_of(text)
        return bool(spans and all(s.language==self.english for s in spans))
