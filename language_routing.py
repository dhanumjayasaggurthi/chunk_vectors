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


class ContextualCandidate:
    """Evaluation only: document prior plus independent mixed-language checks.

    Short labels can inherit context if there is no strong foreign signal.
    This can miss short foreign text; never use this candidate to publish.
    """
    def __init__(self,router):
        self.router=router
        self.detector=router.detector
        self.english=router.english

    def _script_ok(self,text):
        for word in WORD.findall(text):
            for letter in word:
                script=unicodedata.name(letter,"")
                if "LATIN" not in script and not (len(word)==1 and "GREEK" in script):
                    return False
        return True

    def _confidence(self,text):
        values=self.detector.compute_language_confidence_values(text)
        return (values[0].language,values[0].value) if values else (None,0.)

    def document_prior(self,rows):
        # Use the complete span of the document, not just the cover pages.
        # Sampling here only provides a prior; every candidate is checked.
        substantial=[x for x in rows if len(WORD.findall(x))>=30]
        if len(substantial)<3:
            return False
        positions=sorted({round(i*(len(substantial)-1)/4) for i in range(5)})
        for idx in positions:
            lang,score=self._confidence(substantial[idx])
            if lang!=self.english or score<.95:
                return False
        return True

    def is_english(self,text,prior):
        if not prior or not self._script_ok(text):
            return False
        words=WORD.findall(text)
        if len(words)<MIN_WORDS or sum(map(len,words))<MIN_LETTERS:
            return False
        lang,score=self._confidence(text)
        if lang!=self.english or score<.95:
            return False
        spans=self.detector.detect_multiple_languages_of(text)
        if not spans or any(s.language!=self.english for s in spans):
            return False
        # Examine actual sentences/lines; do not reject a chunk just because
        # it contains a short heading. Reject strong conflicting local signals.
        for span in BREAK.split(text):
            n=len(WORD.findall(span))
            if n<2:
                continue
            lang,score=self._confidence(span)
            if n>=8 and (lang!=self.english or score<.80):
                return False
            if 2<=n<8 and lang!=self.english and score>=.65:
                return False
        return True
