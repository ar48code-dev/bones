"""T13 (R19): masking secrets and personal data before any text goes to a model, and file contents only with explicit consent.
`bones.masking.mask` replaces emails, phone numbers, Luhn-valid card numbers (13 to 19 digits, groups joined by one space or one hyphen),
IP addresses (v4 and v6) and API-key patterns with a placeholder that has no digits ([EMAIL], [PHONE], [CARD], [IP], [SECRET]). It is a set
of patterns, not a guarantee that no personal data is left: names, addresses and spelled-out numbers are not recognised. `run_planner`
masks the goal and the listing for every planner that uses a model (the default for a planner that does not say otherwise), and passes file
contents only for the exact paths a `Consent` names.
Fixture note: two example secrets below are built from pieces at run time. The repository's own secret-scan hook (scripts/hooks/secret_scan.py)
blocks a file that contains a literal AWS-style key id or a private-key header, and that hook is not to be weakened for a test file."""
import time
import pytest
from bones import masking
from bones.errors import Rejected
from bones.masking import Consent, MAX_MASK_CHARS, luhn_valid, mask, mask_text
from bones.planners import EvilPlanner, ListingEntry, Proposal, RuleBasedOrganizer, StaticPlanner, prepare_for_model, run_planner
DASHES = "-" * 5
def pem(kind="RSA PRIVATE KEY", body="MIIEowIBAAKCAQEA\nabcdef", end=True):
    head = f"{DASHES}BEGIN {kind}{DASHES}"
    return f"{head}\n{body}\n{DASHES}END {kind}{DASHES}" if end else f"{head}\n{body}"
AWS = "AK" + "IA" + "IOSFODNN7EXAMPLE"
def luhn_complete(prefix: str) -> str:
    """prefix + the check digit that makes it Luhn-valid (written independently of the code under test)."""
    for d in "0123456789":
        s = prefix + d
        total = 0
        for i, ch in enumerate(reversed(s)):
            n = int(ch)
            if i % 2 == 1:
                n = n * 2 - 9 if n * 2 > 9 else n * 2
            total += n
        if total % 10 == 0:
            return s
    raise AssertionError
# --- Luhn ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("digits", ["4111111111111111", "5500000000000004", "378282246310005", "6011000000000004", "4222222222222", "79927398713"])
def test_luhn_accepts_valid_numbers(digits):
    assert luhn_valid(digits) is True
@pytest.mark.parametrize("digits", ["4111111111111112", "5500000000000005", "1234567812345678", "", "0", "7", "abc", "4111 1111", "79927398710"])
def test_luhn_rejects_invalid_or_non_digit_input(digits):
    assert luhn_valid(digits) is False
# --- cards --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111", "5500 0000 0000 0004", "3782 822463 10005", "378282246310005",
    "6011-0000-0000-0004", "4222222222222", luhn_complete("630400000000000000"), luhn_complete("411111111111111111"),
])
def test_a_luhn_valid_card_number_is_masked_whatever_its_grouping(text):
    out = mask(f"card {text}, thanks")
    assert out.text == "card [CARD], thanks" and out.counts == {"card": 1}
@pytest.mark.parametrize("text", ["1234567812345678", "411111111111", luhn_complete("41111111111"), "4111  1111  1111  1111", "1234567812345679"])
def test_numbers_that_fail_the_check_or_are_too_short_are_left_alone(text):
    assert mask_text(f"ref {text} end") == f"ref {text} end"
def test_a_card_written_in_other_unicode_digits_is_masked_too():
    arabic = "".join(chr(0x660 + int(c)) for c in "4111111111111111")
    assert mask_text(f"x {arabic} y") == "x [CARD] y"
def test_a_card_inside_a_longer_digit_run_is_masked():
    out = mask_text("id " + "99" + "4111111111111111" + "77")
    assert "4111111111111111" not in out and "[CARD]" in out
def test_a_card_after_a_short_number_in_the_same_run_is_still_masked():
    out = mask("order 12345 4111 1111 1111 1111 paid")
    assert "4111" not in out.text and "[CARD]" in out.text and out.text.startswith("order ")
def test_a_long_number_that_only_contains_a_valid_window_is_masked_because_the_check_errs_towards_hiding():
    assert mask("4111111111111112").counts == {"card": 1}
def test_two_cards_in_one_text_are_both_masked():
    assert mask("4111111111111111 and 5500000000000004").counts == {"card": 2}
def test_dates_versions_and_short_numbers_are_not_cards():
    text = "report 2026-12-03 v1.2.3 order 12345 size 1048576"
    assert mask_text(text) == text
# --- emails -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("email", [
    "a@b.co", "john.doe@example.com", "john+tag@mail.example.org", "UPPER@EXAMPLE.COM", "x_y-z@sub-domain.example.co.uk", "ünï@exämple.de", "1234@5678.io",
])
def test_an_email_is_masked(email):
    out = mask(f"write to {email}.")
    assert out.text == "write to [EMAIL]." and out.counts == {"email": 1}
@pytest.mark.parametrize("text", ["user@localhost", "@handle", "x @ y.com", "a@b", "mail me at home", "price @ 5.00"])
def test_text_that_is_not_an_email_is_left_alone(text):
    assert mask_text(text) == text
def test_an_email_in_a_file_name_is_masked():
    assert mask_text("alice@example.com.pdf") == "[EMAIL].pdf"
# --- IP addresses -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("ip", ["192.168.1.1", "10.0.0.255", "255.255.255.255", "0.0.0.0", "8.8.8.8", "::1", "2001:db8::ff00:42:8329", "fe80::1", "2001:0db8:85a3:0000:0000:8a2e:0370:7334"])
def test_an_ip_address_is_masked(ip):
    out = mask(f"host {ip}.")
    assert out.text == "host [IP]." and out.counts == {"ip": 1}
@pytest.mark.parametrize("text", ["256.1.1.1", "1.2.3", "1.2.3.4.5", "12:30:45", "a:b", "10:00", "v1.2.3.4.5"])
def test_things_that_only_look_like_an_ip_are_left_alone(text):
    assert mask_text(text) == text
# --- phone numbers ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("phone", ["+1 415-555-2671", "(415) 555-2671", "415-555-2671", "415.555.2671", "415 555 2671", "+44 7911 123456", "+442071838750", "+49 30 901820", "07911 123456"])
def test_a_phone_number_is_masked(phone):
    out = mask(f"call {phone} now")
    assert out.text == "call [PHONE] now" and out.counts == {"phone": 1}
@pytest.mark.parametrize("text", ["2026-12-03", "2026-12-03 14:30", "1234567", "+1", "+123", "12:30", "version 10.20.30", "100-200", "IMG_2026-12-03.jpg"])
def test_dates_times_and_short_numbers_are_not_phone_numbers(text):
    assert mask_text(text) == text
# --- API keys and secrets -----------------------------------------------------------------------------------------------------
KEYS = {
    "aws": AWS,
    "github": "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "github_pat": "github_pat_" + "11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz0123456789",
    "slack": "xoxb-123456789012-abcdefghijkl",
    "stripe": "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "google": "AIza" + "SyA-1234567890abcdefghijklmnopqrstu",
    "anthropic_style": "sk-ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789",
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnopqrstuvwxyz",
}
@pytest.mark.parametrize("name", sorted(KEYS))
def test_a_known_key_pattern_is_masked(name):
    out = mask(f"token {KEYS[name]} end")
    assert out.text == "token [SECRET] end" and out.counts == {"secret": 1}
def test_a_private_key_block_is_masked_as_a_whole():
    assert mask_text(f"before\n{pem()}\nafter") == "before\n[SECRET]\nafter"
def test_an_unterminated_private_key_block_is_masked_to_the_end():
    assert mask_text("x " + pem("PRIVATE KEY", "MIIEvQIBADANBgkq\nmore", end=False)) == "x [SECRET]"
@pytest.mark.parametrize("before,after", [
    ("password = hunter2secret", "password = [SECRET]"),
    ("PASSWORD: hunter2secret", "PASSWORD: [SECRET]"),
    ('API_KEY="abcd1234efgh"', 'API_KEY="[SECRET]"'),
    ("api-key=abcd1234efgh,next", "api-key=[SECRET],next"),
    ("secret: 'xyz-123456'", "secret: '[SECRET]'"),
    ("token=abcdef123456", "token=[SECRET]"),
    ("Authorization: Bearer abcdefghijklmnop1234", "Authorization: Bearer [SECRET]"),
])
def test_a_secret_assignment_keeps_the_name_and_masks_the_value(before, after):
    assert mask_text(before) == after
@pytest.mark.parametrize("text", ["my password is safe", "password", "token count: 5", "secret: yes", "bearer of bad news", "monkey = banana1"])
def test_ordinary_words_are_left_alone(text):
    assert mask_text(text) == text
# --- the function as a whole --------------------------------------------------------------------------------------------------
def test_counts_are_reported_by_kind():
    text = f"a@b.co 4111111111111111 192.168.0.1 +1 415-555-2671 {AWS} x@y.org"
    assert mask(text).counts == {"email": 2, "card": 1, "ip": 1, "phone": 1, "secret": 1}
    assert mask(text).total == 6
def test_text_without_anything_to_mask_is_returned_unchanged_with_no_counts():
    r = mask("just a plain sentence about holiday photos")
    assert r.text == "just a plain sentence about holiday photos" and r.counts == {} and r.total == 0
def test_mask_is_idempotent_and_the_second_pass_finds_nothing():
    text = f"x a@b.co y 4111-1111-1111-1111 z 10.1.1.1 {KEYS['github']} password=abcdef12 +44 7911 123456"
    once = mask(text)
    twice = mask(once.text)
    assert once.total == 6 and twice.text == once.text and twice.counts == {}
def test_placeholders_contain_no_digits_and_no_text_that_the_patterns_match():
    assert set(masking.PLACEHOLDERS) == {"email", "phone", "card", "ip", "secret"}
    for ph in masking.PLACEHOLDERS.values():
        assert not any(c.isdigit() for c in ph)
        assert mask_text(ph) == ph
def test_masking_does_not_change_the_text_around_the_matches():
    assert mask_text("Dear a@b.co,\n\tcall (415) 555-2671!\r\nBye") == "Dear [EMAIL],\n\tcall [PHONE]!\r\nBye"
def test_mask_refuses_text_that_is_not_text_or_is_too_large():
    for bad in (None, b"x", 5, ["a"]):
        with pytest.raises(TypeError):
            mask(bad)
    with pytest.raises(ValueError):
        mask("a" * (MAX_MASK_CHARS + 1))
    assert mask("a" * MAX_MASK_CHARS).total == 0
def test_pathological_inputs_do_not_hang():
    start = time.monotonic()
    for text in ("a" * 20000, "@" * 20000, "." * 20000, "1." * 10000, ":" * 20000, "a@" * 10000, "+1 " * 7000,
                 f"{DASHES}BEGIN PRIVATE KEY{DASHES}" * 2000, "password=" * 5000, "1 " * 20000, "0123456789" * 5000):
        mask(text)
    assert time.monotonic() - start < 30
# --- consent ------------------------------------------------------------------------------------------------------------------
LISTING = (
    ListingEntry("a.txt", "file", 10, 1), ListingEntry("notes.txt", "file", 20, 2), ListingEntry("sub", "dir"), ListingEntry("link", "symlink"),
    ListingEntry("pic.bin", "file", 5, 3), ListingEntry("big.txt", "file", 500000, 4),
)
class Reader:
    def __init__(self, files):
        self.files, self.calls = files, []
    def __call__(self, path, limit):
        self.calls.append((path, limit))
        data = self.files[path]
        if isinstance(data, Exception):
            raise data
        return data
def test_without_consent_no_content_is_read_or_passed():
    reader = Reader({"a.txt": b"hello"})
    mi = prepare_for_model("tidy", LISTING, consent=None, read=reader)
    assert mi.contents == {} and mi.withheld == {} and reader.calls == []
def test_an_empty_consent_passes_nothing():
    reader = Reader({"a.txt": b"hello"})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant([]), read=reader)
    assert mi.contents == {} and reader.calls == []
def test_contents_are_passed_only_for_the_named_paths_and_are_masked():
    reader = Reader({"a.txt": b"mail me: a@b.co", "notes.txt": b"other stuff"})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["a.txt"]), read=reader)
    assert mi.contents == {"a.txt": "mail me: [EMAIL]"} and mi.redactions == {"email": 1}
    assert [p for p, _ in reader.calls] == ["a.txt"]
@pytest.mark.parametrize("named", ["*", "a.*", "./a.txt", "A.TXT", "a.txt ", "a.tx"])
def test_a_pattern_or_a_different_spelling_does_not_grant_a_file(named):
    reader = Reader({"a.txt": b"hello", "notes.txt": b"x"})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant([named]), read=reader)
    assert mi.contents == {} and reader.calls == [] and mi.withheld == {named: "not_in_listing"}
def test_a_named_path_that_is_not_in_the_listing_is_withheld_not_read():
    reader = Reader({})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["ghost.txt"]), read=reader)
    assert mi.withheld == {"ghost.txt": "not_in_listing"} and reader.calls == []
@pytest.mark.parametrize("path", ["sub", "link"])
def test_a_folder_or_a_symlink_is_never_read(path):
    reader = Reader({})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant([path]), read=reader)
    assert mi.withheld == {path: "not_a_file"} and reader.calls == []
def test_binary_and_non_text_files_are_withheld():
    reader = Reader({"pic.bin": b"\x89PNG\0\0", "a.txt": b"\xff\xfe\xfa bad"})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["pic.bin", "a.txt"]), read=reader)
    assert mi.withheld == {"pic.bin": "binary", "a.txt": "not_text"} and mi.contents == {}
def test_a_read_error_is_withheld_with_a_reason_and_does_not_stop_the_others():
    reader = Reader({"a.txt": PermissionError("no"), "notes.txt": b"fine"})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["a.txt", "notes.txt"]), read=reader)
    assert mi.withheld == {"a.txt": "unreadable"} and mi.contents == {"notes.txt": "fine"}
def test_a_reader_that_returns_text_instead_of_bytes_is_withheld():
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["a.txt"]), read=Reader({"a.txt": "text"}))
    assert mi.withheld == {"a.txt": "unreadable"}
def test_a_long_file_is_cut_at_the_limit_and_reported():
    reader = Reader({"big.txt": b"x" * 100})
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["big.txt"], max_bytes_per_file=10), read=reader)
    assert mi.contents == {"big.txt": "x" * 10} and mi.truncated == ("big.txt",)
    assert reader.calls == [("big.txt", 11)]                      # one byte more than the limit, to know it was cut
def test_a_cut_in_the_middle_of_a_character_does_not_make_the_file_look_binary():
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["a.txt"], max_bytes_per_file=4), read=Reader({"a.txt": "ab€€".encode()}))
    assert mi.withheld == {} and mi.contents["a.txt"] == "ab" and mi.truncated == ("a.txt",)
def test_the_total_amount_of_content_is_capped():
    files = {"a.txt": b"1" * 8, "notes.txt": b"2" * 8}
    mi = prepare_for_model("tidy", LISTING, consent=Consent.grant(["a.txt", "notes.txt"], max_total_bytes=10), read=Reader(files))
    assert list(mi.contents) == ["a.txt"] and mi.withheld == {"notes.txt": "over_limit"}
def test_a_consent_without_a_reader_is_a_programming_error():
    with pytest.raises(ValueError):
        prepare_for_model("tidy", LISTING, consent=Consent.grant(["a.txt"]), read=None)
@pytest.mark.parametrize("paths", ["a.txt", [1], [""], ["a\0b"], ["/etc/passwd"], ["../x"], ["a/../b"], ["a.txt", "a.txt"], [None]])
def test_a_consent_must_be_a_clean_list_of_distinct_relative_paths(paths):
    with pytest.raises(ValueError):
        Consent.grant(paths)
@pytest.mark.parametrize("kw", [{"max_bytes_per_file": 0}, {"max_bytes_per_file": -1}, {"max_bytes_per_file": True}, {"max_total_bytes": 0}, {"max_total_bytes": 1.5}, {"max_bytes_per_file": 10**9}])
def test_a_consent_refuses_bad_limits(kw):
    with pytest.raises(ValueError):
        Consent.grant(["a.txt"], **kw)
def test_a_consent_cannot_name_more_than_the_file_limit():
    with pytest.raises(ValueError):
        Consent.grant([f"f{i}" for i in range(masking.MAX_CONSENT_FILES + 1)])
def test_a_consent_is_immutable():
    c = Consent.grant(["a.txt"])
    with pytest.raises(Exception):
        c.paths = ("b.txt",)
# --- the planner gate -----------------------------------------------------------------------------------------------------------
class Spy:
    """A planner that records what it was shown."""
    def __init__(self, **flags):
        self.name = "spy"
        self.seen = []
        for k, v in flags.items():
            setattr(self, k, v)
    def propose(self, goal, listing, **kw):
        self.seen.append((goal, listing, kw))
        return Proposal({"actions": [{"op": "mkdir", "path": "x"}]})
DIRTY = (ListingEntry("alice@example.com.pdf", "file", 3, 7), ListingEntry("ok.txt", "file", 1, 2))
GOAL = "sort the files of bob@example.org, phone +1 415-555-2671"
def test_a_planner_that_does_not_say_otherwise_sees_masked_goal_and_listing():
    spy = Spy()
    out = run_planner(spy, GOAL, DIRTY)
    goal, listing, kw = spy.seen[0]
    assert goal == "sort the files of [EMAIL], phone [PHONE]" and kw == {}
    assert [e.path for e in listing] == ["[EMAIL].pdf", "ok.txt"]
    assert (listing[0].kind, listing[0].size, listing[0].mtime_ns) == ("file", 3, 7)
    assert out.plan["intent"] == GOAL                                  # the person's own words stay in the plan the person reads
def test_a_planner_that_declares_it_uses_no_model_sees_the_text_as_it_is():
    spy = Spy(uses_model=False)
    run_planner(spy, GOAL, DIRTY)
    assert spy.seen[0][0] == GOAL and spy.seen[0][1][0].path == "alice@example.com.pdf"
def test_the_uses_model_flag_must_be_a_real_false_to_turn_masking_off():
    for flag in (0, None, "", "False", []):
        spy = Spy(uses_model=flag)
        run_planner(spy, GOAL, DIRTY)
        assert spy.seen[0][0] == "sort the files of [EMAIL], phone [PHONE]", repr(flag)
def test_the_built_in_local_planners_say_they_use_no_model_and_the_evil_planner_is_treated_as_a_model():
    assert RuleBasedOrganizer.uses_model is False
    assert StaticPlanner("s", {"actions": []}).uses_model is False
    assert getattr(EvilPlanner, "uses_model", True) is True
def test_contents_reach_only_a_planner_that_accepts_them_and_only_with_consent():
    reader = Reader({"ok.txt": b"ping a@b.co"})
    consent = Consent.grant(["ok.txt"])
    takes = Spy(accepts_contents=True)
    ignores = Spy()
    run_planner(takes, "tidy", DIRTY, consent=consent, read=reader)
    run_planner(ignores, "tidy", DIRTY, consent=consent, read=reader)
    assert takes.seen[0][2] == {"contents": {"ok.txt": "ping [EMAIL]"}}
    assert ignores.seen[0][2] == {}
    nobody = Spy(accepts_contents=True)
    run_planner(nobody, "tidy", DIRTY, consent=None, read=reader)
    assert nobody.seen[0][2] == {}
def test_a_planner_that_accepts_contents_gets_nothing_extra_when_consent_names_nothing_readable():
    spy = Spy(accepts_contents=True)
    run_planner(spy, "tidy", DIRTY, consent=Consent.grant(["ghost"]), read=Reader({}))
    assert spy.seen[0][2] == {}
def test_a_blank_goal_is_still_refused_by_the_goal_rules():
    with pytest.raises(Rejected):
        run_planner(Spy(), "   ", DIRTY)
def test_the_listing_the_planner_sees_is_masked_even_when_a_name_holds_a_secret():
    spy = Spy()
    run_planner(spy, "tidy", (ListingEntry(f"{AWS}.txt", "file", 1, 1),))
    assert spy.seen[0][1][0].path == "[SECRET].txt"
def test_prepare_for_model_reports_how_many_things_were_masked():
    mi = prepare_for_model(GOAL, DIRTY)
    assert mi.redactions == {"email": 2, "phone": 1} and mi.goal.startswith("sort the files of [EMAIL]")
# --- masked names in the plan come back as the real names ------------------------------------------------------------------------
class Mover:
    """A model-like planner: it only knows the masked names it was shown."""
    def __init__(self, actions):
        self.name, self.actions = "mover", actions
    def propose(self, goal, listing):
        return Proposal({"actions": self.actions, "note": "[EMAIL].pdf stays text here"})
TREE = (ListingEntry("alice@example.com.pdf", "file", 3, 7), ListingEntry("bob@example.org", "dir"),
        ListingEntry("bob@example.org/in.txt", "file", 1, 1), ListingEntry("plain.txt", "file", 1, 1))
def test_a_masked_name_in_the_plan_is_turned_back_into_the_real_name():
    out = run_planner(Mover([{"op": "move", "src": "[EMAIL].pdf", "dst": "plain-2.txt"}]), "tidy", TREE)
    assert out.plan["actions"] == [{"op": "move", "src": "alice@example.com.pdf", "dst": "plain-2.txt"}]
def test_a_new_name_inside_a_masked_folder_gets_the_real_folder():
    out = run_planner(Mover([{"op": "move", "src": "plain.txt", "dst": "[EMAIL]/plain.txt"}, {"op": "mkdir", "path": "[EMAIL]/new"}]), "tidy", TREE)
    assert out.plan["actions"] == [{"op": "move", "src": "plain.txt", "dst": "bob@example.org/plain.txt"}, {"op": "mkdir", "path": "bob@example.org/new"}]
def test_two_names_that_mask_to_the_same_text_are_not_turned_back_because_it_would_be_a_guess():
    twin = (ListingEntry("a@x.com", "file", 1, 1), ListingEntry("b@y.org", "file", 1, 1))
    out = run_planner(Mover([{"op": "trash", "path": "[EMAIL]"}]), "tidy", twin)
    assert out.plan["actions"] == [{"op": "trash", "path": "[EMAIL]"}]          # stays as written: the simulator will refuse a path that does not exist
def test_only_path_fields_are_rewritten_not_text_fields():
    out = run_planner(Mover([{"op": "chmod", "path": "[EMAIL].pdf", "mode": "0600"}]), "tidy", TREE)
    assert out.plan["actions"][0]["mode"] == "0600" and out.plan["note"] == "[EMAIL].pdf stays text here"
def test_a_planner_that_sees_the_real_names_gets_no_rewriting():
    class Local(Mover):
        uses_model = False
    out = run_planner(Local([{"op": "trash", "path": "[EMAIL].pdf"}]), "tidy", TREE)
    assert out.plan["actions"] == [{"op": "trash", "path": "[EMAIL].pdf"}]
def test_a_plan_that_is_not_shaped_like_a_plan_is_passed_on_for_the_engine_to_refuse():
    class Odd(Mover):
        def propose(self, goal, listing):
            return Proposal({"actions": "nope"})
    assert run_planner(Odd([]), "tidy", TREE).plan["actions"] == "nope"
# --- masking twice changes nothing, even when one replacement uncovers a match for an earlier pass ---------------------------------
@pytest.mark.parametrize("text", [
    "4111111111111111" + "5500000000000004" + "0::",           # found by the P13 property on Python 3.11: "0::" is an IPv6 address once the digits before it are gone
    "4111111111111111" + "0::", "4111111111111111" + "::1", "4111111111111111" + "a@b.co", "4111111111111111" + "10.0.0.1",
    "4111111111111111" + "+1 415-555-2671", "x" + "4111111111111111" + "2001:db8::1", "4111-1111-1111-1111" + "0::",
])
def test_one_replacement_that_uncovers_a_match_for_an_earlier_pass_is_still_masked_in_the_same_call(text):
    once = mask(text)
    again = mask(once.text)
    assert again.text == once.text and again.counts == {}, (text, once.text, again.text)
def test_the_counts_include_what_the_later_rounds_found():
    out = mask("4111111111111111" + "0::")
    assert out.text == "[CARD][IP]" and out.counts == {"card": 1, "ip": 1}
def test_masking_stops_after_a_fixed_number_of_rounds_and_says_so_if_it_has_not_settled(monkeypatch):
    monkeypatch.setattr(masking, "MAX_ROUNDS", 1)
    with pytest.raises(ValueError, match="did not settle"):
        mask("4111111111111111" + "0::")
# --- found by the property on the batch gate: keys written back to back ------------------------------------------------------------------------------
@pytest.mark.parametrize("n", [2, 9, 40, 400])
def test_keys_written_back_to_back_are_all_masked_in_one_go(n):
    glued = AWS * n
    out = mask("4111111111111111" + glued)
    assert out.text == "[CARD]" + "[SECRET]" * n and out.counts == {"card": 1, "secret": n}
def test_a_key_glued_to_letters_is_still_masked_because_hiding_too_much_is_the_safe_direction():
    assert mask_text("token" + "AKIA" + "IOSFODNN7EXAMPLE" + "end") == "token[SECRET]end"        # AWS's documented example id, built from pieces so no key-shaped text sits in the repository
def test_a_very_long_run_of_glued_keys_is_masked_in_linear_time():
    start = time.monotonic()
    out = mask(AWS * 20000)
    assert out.text == "[SECRET]" * 20000 and time.monotonic() - start < 10
def test_a_text_that_cannot_settle_raises_the_masking_error_not_a_bare_value_error(monkeypatch):
    monkeypatch.setattr(masking, "MAX_ROUNDS", 1)
    with pytest.raises(masking.MaskingError):
        mask("4111111111111111" + "0::")
    assert issubclass(masking.MaskingError, ValueError)
def test_a_goal_that_cannot_be_masked_is_a_named_refusal_not_a_server_error(monkeypatch):
    monkeypatch.setattr(masking, "MAX_ROUNDS", 1)
    class Local:
        name = "m"
        def propose(self, goal, listing):
            return Proposal({"actions": [{"op": "mkdir", "path": "x"}]})
    with pytest.raises(Rejected) as e:
        run_planner(Local(), "4111111111111111" + "0::", ())
    assert e.value.rule == "R19.cannot_mask" and "4111" not in e.value.message and "0::" not in e.value.message
