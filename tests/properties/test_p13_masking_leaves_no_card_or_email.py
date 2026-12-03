"""P13 (R19): (A colon is left out of the last test's alphabet on purpose: "::a" is a valid IPv6 address, so masking it is correct.)
P13 (R19): after masking, no Luhn-valid card number and none of the emails that were put into the text are left, whatever surrounds them.
The checker below is written separately from the masking code: it takes every run of digits that is joined by single spaces or hyphens and
tests every 13 to 19 digit window of it with its own Luhn sum. It also checks that masking twice changes nothing and that text which is
only letters, spaces and punctuation without digits or '@' is returned unchanged."""
import re
from hypothesis import given, settings, strategies as st
from bones.masking import mask, mask_text
RUN = re.compile(r"\d(?:[ \-]?\d)*")
def luhn_sum_ok(ds):
    total = 0
    for i, d in enumerate(reversed(ds)):
        d = d * 2 - 9 if i % 2 and d * 2 > 9 else (d * 2 if i % 2 else d)
        total += d
    return total % 10 == 0
def leftover_cards(text):
    found = []
    for m in RUN.finditer(text):
        ds = [int(c) for c in m.group() if c.isdigit()]
        for n in range(13, 20):
            for i in range(len(ds) - n + 1):
                if luhn_sum_ok(ds[i:i + n]):
                    found.append("".join(map(str, ds[i:i + n])))
    return found
def with_check_digit(prefix):
    for d in range(10):
        if luhn_sum_ok([int(c) for c in prefix] + [d]):
            return prefix + str(d)
digits = st.text("0123456789", min_size=12, max_size=18).map(with_check_digit)
def grouped(number, sep, size):
    return sep.join(number[i:i + size] for i in range(0, len(number), size))
cards = st.builds(grouped, digits, st.sampled_from(["", " ", "-"]), st.integers(3, 8))
noise = st.text(st.sampled_from(list("abc xyz.,:;()[]/-\n\t") + list("0123456789")), max_size=25)
emails = st.builds(lambda l, d, t: f"{l}@{d}.{t}", st.text("abcdefgh0123._%+-", min_size=1, max_size=10),
                   st.text("abcxyz0123", min_size=1, max_size=8), st.text("abcdefgh", min_size=2, max_size=5).filter(lambda t: t not in ("pdf", "txt", "doc", "png", "jpg", "gif", "csv", "xml", "eml", "msg", "odt", "ods", "xls", "mp3", "mp4")))
@settings(max_examples=400, deadline=None)
@given(cards=st.lists(cards, min_size=1, max_size=3), pieces=st.lists(noise, min_size=4, max_size=4))
def test_p13_no_luhn_valid_card_survives_masking(cards, pieces):
    text = pieces[0]
    for c, p in zip(cards, pieces[1:]):
        text += c + p
    out = mask_text(text)
    assert leftover_cards(out) == [], (text, out)
    assert mask_text(out) == out
@settings(max_examples=300, deadline=None)
@given(address=emails, before=noise, after=noise)
def test_p13_an_email_put_into_text_does_not_survive_masking(address, before, after):
    out = mask_text(f"{before} {address} {after}")
    assert address not in out and "[EMAIL]" in out
@settings(max_examples=200, deadline=None)
@given(text=st.text(st.sampled_from(list("abcdefgh ,.\n-;")), max_size=80))
def test_p13_text_with_nothing_to_mask_is_returned_unchanged(text):
    assert mask(text).text == text and mask(text).counts == {}
PIECES = st.sampled_from(["4111111111111111", "5500 0000 0000 0004", "a@b.co", "x.y@z.org", "10.0.0.1", "::1", "0::", "fe80::1", "+1 415-555-2671", "(415) 555-2671",
                          "password=hunter2secret", "Bearer abcdefghijklmnop1234", "AK" + "IA" + "IOSFODNN7EXAMPLE", ":", ".", "@", " ", "-", "0", "1", "9", "\n", "[CARD]", "[IP]", "ab"])
@settings(max_examples=500, deadline=None)
@given(parts=st.lists(PIECES, min_size=1, max_size=14))
def test_p13_masking_twice_changes_nothing_for_any_mix_of_pieces(parts):
    text = "".join(parts)
    once = mask(text)
    again = mask(once.text)
    assert again.text == once.text and again.counts == {}, (text, once.text, again.text)
    assert leftover_cards(once.text) == []
