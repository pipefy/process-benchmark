"""Text and number normalization shared by every check."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_NUMBER = re.compile(r"[-+]?\d[\d.,]*")
MAX_NUMBER_LENGTH = 24


def clean(value: str) -> str:
    """NFC text with Unix line ends and no outer blanks."""
    return unicodedata.normalize("NFC", value.replace("\r\n", "\n")).strip()


def fold(value: str) -> str:
    """Case, accent and punctuation free form, for comparing names."""
    plain = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    return " ".join(_WORD.findall(plain))


def words(value: str) -> list[str]:
    return fold(value).split()


def contains_phrase(text: str, phrase: str) -> bool:
    """True when ``phrase`` appears in ``text`` as whole words."""
    needle = fold(phrase)
    return bool(needle) and f" {needle} " in f" {fold(text)} "


def parse_number(value: str) -> Decimal | None:
    """Read a number in either decimal convention; None when it is ambiguous.

    ``5.000`` is five in one convention and five thousand in the other, so it has no
    reading here.
    """
    match = _NUMBER.search(value)
    if match is None or _NUMBER.search(value, match.end()):
        return None
    raw = match.group().rstrip(".,")
    if len(raw) > MAX_NUMBER_LENGTH:
        return None
    dots, commas = raw.count("."), raw.count(",")
    if dots and commas:
        decimal_mark = "." if raw.rfind(".") > raw.rfind(",") else ","
        if raw.count(decimal_mark) > 1:
            return None
        raw = raw.replace("," if decimal_mark == "." else ".", "")
        raw = raw.replace(",", ".")
    elif dots > 1 or commas > 1:
        raw = raw.replace(".", "").replace(",", "")
    elif dots or commas:
        whole, _, tail = raw.partition("." if dots else ",")
        if len(tail) == 3 and whole.lstrip("+-") != "0":
            return None
        raw = f"{whole}.{tail}"
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None
