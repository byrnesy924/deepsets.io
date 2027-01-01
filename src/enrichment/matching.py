"""Name and title matching shared by the enrichment sources (docs/enrichment_design.md)."""

from __future__ import annotations

import hashlib
import re
import unicodedata


def _fold(text: str) -> str:
    """Lower case, accents removed, ``&`` read as ``and``, punctuation to spaces."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"\s*&\s*", " and ", text)
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def artist_keys(name: str) -> set[str]:
    """Forms of an artist name that count as the same artist: as folded, without a leading
    "the", and without a trailing disambiguation such as "(NL)" or "(UK)"."""
    base = name.strip()
    forms = {base, re.sub(r"\s*\([^)]*\)\s*$", "", base)}
    keys = {_fold(f) for f in forms if f}
    keys |= {k[4:] for k in keys if k.startswith("the ")}
    return {k for k in keys if k}


def artists_match(a: str, b: str) -> bool:
    return bool(artist_keys(a) & artist_keys(b))


_VERSION_TAIL = re.compile(r"\s+-\s+.*$")  # "Title - Extended Mix" / "- Remastered"
_BRACKETS = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_FEAT = re.compile(r"\b(feat|ft|featuring)\b.*$")


def title_key(title: str) -> str:
    """A title without versions, bracketed parts and featured artists."""
    text = _VERSION_TAIL.sub("", title.strip())
    text = _BRACKETS.sub(" ", text)
    return _FEAT.sub("", _fold(text)).strip()


def titles_match(a: str, b: str) -> bool:
    ka, kb = title_key(a), title_key(b)
    return bool(ka) and ka == kb


def spread_days(key: str, window: float, spread: float) -> float:
    """A fixed offset in days, within ``±window * spread``, from a hash of ``key``: the same on
    every run, so answers fetched on one day go stale over a stretch of days, not all at once."""
    unit = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:4], "big") / 2**32
    return (unit * 2 - 1) * window * spread
