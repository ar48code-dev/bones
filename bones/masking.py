"""T13 (R19): mask secrets and personal data in text before it goes to a model; pass file contents only with explicit consent.

`mask(text)` replaces, in this order: private-key blocks and known API-key shapes and `password=...` style assignments ([SECRET]); email
addresses ([EMAIL]); IPv4 and IPv6 addresses ([IP]); Luhn-valid card numbers of 13 to 19 digits, groups joined by ONE space or ONE hyphen
([CARD]); phone numbers ([PHONE]). The placeholders contain no digits and no text any pattern matches, so masking twice changes nothing.

This is a set of patterns. It is NOT a promise that no personal data is left: names, street addresses, spelled-out numbers, card numbers with
other separators, and secrets with no recognisable shape pass through. Every 13 to 19 digit window of a digit run is checked, so a card written
after or inside a longer number is found. The price is false alarms: a random digit string of 16 digits that is NOT a card is masked more often
than not (measured in docs/BUILD_LOG.md). The check errs towards hiding; masked file names are mapped back to the real names in the plan.

Every pattern is anchored with a look-behind so a match cannot restart inside a long run of the same characters; running time is linear in
the text per round, and `MAX_MASK_CHARS` bounds the text; rounds repeat until nothing more is masked (at most MAX_ROUNDS). Pure standard library, no disk, no clock."""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

MAX_MASK_CHARS = 1_000_000
MAX_ROUNDS = 8
PLACEHOLDERS: Mapping[str, str] = {"email": "[EMAIL]", "phone": "[PHONE]", "card": "[CARD]", "ip": "[IP]", "secret": "[SECRET]"}
CARD_MIN, CARD_MAX = 13, 19
DEFAULT_FILE_BYTES = 64 * 1024
MAX_FILE_BYTES = 1_000_000
DEFAULT_TOTAL_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 4_000_000
MAX_CONSENT_FILES = 50
FILE_EXTENSIONS = frozenset("pdf txt doc docx xls xlsx ppt pptx csv json xml html htm md rtf odt ods png jpg jpeg gif bmp svg zip tar gz mp3 mp4 mov wav eml msg log".split())


class MaskingError(ValueError):
    """The text could not be masked safely (it did not settle, or it is too large). Nothing is returned: the caller must refuse, never pass the text on."""


@dataclass(frozen=True)
class Masked:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


# --- the patterns ------------------------------------------------------------------------------------------------------------
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")
_B = r"(?<![A-Za-z0-9_])"
_KEYS = re.compile("|".join([
    r"AKIA[0-9A-Z]{16}",                       # these shapes start with a prefix nothing else uses: no look-behind, so keys written back to back are all found at once,
    r"gh[pousr]_[A-Za-z0-9]{36,}",             # and a key glued to letters is still hidden (hiding too much is the safe direction)
    r"github_pat_[A-Za-z0-9_]{22,}",
    r"xox[abprs]-[A-Za-z0-9-]{10,}",
    r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",
    r"AIza[0-9A-Za-z_\-]{35}",
    _B + r"sk-[A-Za-z0-9_\-]{20,}",           # a short, common prefix: keep the look-behind so it does not match inside ordinary words
    r"eyJ[A-Za-z0-9_\-]{5,}\.eyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}",
]))
_ASSIGN = re.compile(
    r"(?<![A-Za-z0-9])(?P<name>password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?key|auth[_-]?token|client[_-]?secret|token)"
    r"(?P<sep>[ \t]*[:=][ \t]*)(?P<quote>[\"']?)(?!\[SECRET\])(?P<value>[^\s\"',;]{8,})", re.I)
_BEARER = re.compile(r"(?<![A-Za-z0-9])(?P<name>bearer)(?P<sep>[ \t]+)(?!\[SECRET\])(?P<value>[A-Za-z0-9._~+/=\-]{16,})", re.I)
_EMAIL = re.compile(r"(?<![\w.%+\-])[\w.%+\-]+@(?P<domain>(?:\w[\w\-]*\.)+[^\W\d_]{2,})")
_IPV4 = re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w]|\.\d)")
_IPV6_CANDIDATE = re.compile(r"(?<![\w:.])[0-9A-Fa-f:.]{3,45}(?![\w:.])")
_DIGIT_RUN = re.compile(r"\d(?:[ \-]?\d)*")
_PHONE = re.compile("|".join([
    r"(?<![\w+])\+\d{1,3}(?:[ .\-]?\(?\d{1,4}\)?){2,5}(?!\d)",                       # international: needs 8 to 15 digits (checked below)
    r"(?<![\w.+\-])(?:\(\d{3}\)[ ]?|\d{3}[ .\-])\d{3}[ .\-]\d{4}(?![\w\-])",         # (415) 555-2671, 415-555-2671, 415.555.2671
    r"(?<![\w.+\-])0\d{3,4} \d{5,6}(?!\d)",                                          # 07911 123456
]))


# --- helpers -----------------------------------------------------------------------------------------------------------------
def luhn_valid(digits: str) -> bool:
    """The Luhn checksum of a string of decimal digits (at least two). False for anything else."""
    if len(digits) < 2 or not all(c.isdecimal() for c in digits):
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _luhn_windows(digits: Sequence[int]) -> list[tuple[int, int]]:
    """Non-overlapping (start, end) windows of 13 to 19 digits whose Luhn sum is valid: leftmost start first, longest at that start.
    Prefix sums make every window O(1), so a very long digit run costs linear time."""
    n = len(digits)
    plain = [[0] * (n + 1), [0] * (n + 1)]       # plain[p][k]: sum of digits j < k with j % 2 == p, as written
    dbl = [[0] * (n + 1), [0] * (n + 1)]         # the same, each digit doubled (minus 9 when above 9)
    for j, d in enumerate(digits):
        twice = d * 2 - 9 if d > 4 else d * 2
        for p in (0, 1):
            plain[p][j + 1] = plain[p][j] + (d if j % 2 == p else 0)
            dbl[p][j + 1] = dbl[p][j] + (twice if j % 2 == p else 0)
    def valid(i: int, e: int) -> bool:           # window [i, e): the last digit has weight 1, the one before it is doubled, and so on
        keep = (e - 1) % 2
        total = plain[keep][e] - plain[keep][i] + dbl[1 - keep][e] - dbl[1 - keep][i]
        return total % 10 == 0
    out: list[tuple[int, int]] = []
    i = 0
    while i + CARD_MIN <= n:
        for length in range(min(CARD_MAX, n - i), CARD_MIN - 1, -1):
            if valid(i, i + length):
                out.append((i, i + length))
                i += length
                break
        else:
            i += 1
    return out


def _mask_cards(text: str, counts: dict[str, int]) -> str:
    def repl(m: re.Match[str]) -> str:
        positions = [k for k, c in enumerate(m.group()) if c.isdecimal()]
        if len(positions) < CARD_MIN:
            return m.group()
        digits = [int(m.group()[k]) for k in positions]
        windows = _luhn_windows(digits)
        if not windows:
            return m.group()
        out, cursor = [], 0
        for start, end in windows:
            a, b = positions[start], positions[end - 1] + 1
            out.append(m.group()[cursor:a])
            out.append(PLACEHOLDERS["card"])
            cursor = b
            counts["card"] = counts.get("card", 0) + 1
        out.append(m.group()[cursor:])
        return "".join(out)
    return _DIGIT_RUN.sub(repl, text)


def _count(counts: dict[str, int], kind: str) -> str:
    counts[kind] = counts.get(kind, 0) + 1
    return PLACEHOLDERS[kind]


def _mask_email(m: re.Match[str], counts: dict[str, int]) -> str:
    labels = m.group("domain").split(".")
    if len(labels) >= 3 and labels[-1].lower() in FILE_EXTENSIONS:        # alice@example.com.pdf is an address followed by a file extension
        keep = "." + labels[-1]
        return _count(counts, "email") + keep
    return _count(counts, "email")


def _mask_ipv6(m: re.Match[str], counts: dict[str, int]) -> str:
    text = m.group()
    tail = ""
    if text.endswith("."):                                                  # a full stop after the address
        text, tail = text[:-1], "."
    if text.count(":") < 2:
        return m.group()
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return m.group()
    return _count(counts, "ip") + tail


def _mask_phone(m: re.Match[str], counts: dict[str, int]) -> str:
    text = m.group()
    if text.startswith("+"):
        if not 8 <= sum(c.isdecimal() for c in text) <= 15:
            return text
    return _count(counts, "phone")


def _one_round(text: str, counts: dict[str, int]) -> str:
    text = _PEM.sub(lambda m: _count(counts, "secret"), text)
    text = _KEYS.sub(lambda m: _count(counts, "secret"), text)
    text = _ASSIGN.sub(lambda m: m.group("name") + m.group("sep") + m.group("quote") + _count(counts, "secret"), text)
    text = _BEARER.sub(lambda m: m.group("name") + m.group("sep") + _count(counts, "secret"), text)
    text = _EMAIL.sub(lambda m: _mask_email(m, counts), text)
    text = _IPV4.sub(lambda m: _count(counts, "ip"), text)
    text = _IPV6_CANDIDATE.sub(lambda m: _mask_ipv6(m, counts), text)
    text = _mask_cards(text, counts)
    return _PHONE.sub(lambda m: _mask_phone(m, counts), text)


def mask(text: str) -> Masked:
    """Run the passes again until a round masks nothing: one replacement can uncover a match for an earlier pass (the digits before `0::` hide
    it from the IPv6 pass until the card pass has replaced them). That makes masking twice change nothing by construction. If the text has not
    settled after MAX_ROUNDS the call fails (nothing is returned) rather than return text that may still hold something."""
    if not isinstance(text, str):
        raise TypeError("mask needs text")
    if len(text) > MAX_MASK_CHARS:
        raise MaskingError(f"text longer than {MAX_MASK_CHARS} characters")
    total: dict[str, int] = {}
    for _ in range(MAX_ROUNDS):
        counts: dict[str, int] = {}
        text = _one_round(text, counts)
        if not counts:
            return Masked(text, total)
        total = merge_counts(total, counts)
    raise MaskingError(f"masking did not settle after {MAX_ROUNDS} rounds")


def mask_text(text: str) -> str:
    return mask(text).text


def merge_counts(*parts: Mapping[str, int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in parts:
        for kind, n in part.items():
            out[kind] = out.get(kind, 0) + n
    return out


# --- consent for file contents -------------------------------------------------------------------------------------------------
def _limit(value: object, high: int, what: str) -> int:
    if type(value) is not int or not 1 <= value <= high:
        raise ValueError(f"{what} must be a whole number from 1 to {high}")
    return value


@dataclass(frozen=True)
class Consent:
    """The person's explicit, per-file permission to show the CONTENT of named files to a model. Names are exact relative paths: no patterns,
    no folders. Without a Consent, no content is read at all."""
    paths: tuple[str, ...]
    max_bytes_per_file: int = DEFAULT_FILE_BYTES
    max_total_bytes: int = DEFAULT_TOTAL_BYTES

    @classmethod
    def grant(cls, paths: Sequence[str], *, max_bytes_per_file: int = DEFAULT_FILE_BYTES, max_total_bytes: int = DEFAULT_TOTAL_BYTES) -> "Consent":
        if not isinstance(paths, (list, tuple)) or len(paths) > MAX_CONSENT_FILES:
            raise ValueError(f"paths must be a list of at most {MAX_CONSENT_FILES} relative file paths")
        for p in paths:
            if not isinstance(p, str) or not p or "\0" in p or p.startswith("/") or ".." in p.split("/"):
                raise ValueError("each path must be a non-empty relative path with no '..' and no NUL")
        if len(set(paths)) != len(paths):
            raise ValueError("a path is named twice")
        return cls(tuple(paths), _limit(max_bytes_per_file, MAX_FILE_BYTES, "max_bytes_per_file"), _limit(max_total_bytes, MAX_TOTAL_BYTES, "max_total_bytes"))
