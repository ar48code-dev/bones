"""Planted bugs for T22 (approval), T23 (receipts) and T16 (access rules and the MCP server), on throwaway copies (the repository is never
touched).   python tests/mutation/run_prompt4_mutants.py [M1,M2,...]
KILLED = a named test fails with an assertion, pytest.fail or an error the runtime raised; anything else is ERROR and not counted. A patch
must match the source exactly as often as it declares: a stale patch is reported, never skipped. Runs against the whole named test files."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

AP, EN = "bones/approval.py", "bones/engine.py"
AT = ["tests/unit/test_approval.py", "tests/properties/test_p16_token_accepted_once_for_its_plan.py"]
RC, VR = "bones/receipts.py", "scripts/verify_receipt.py"
RT = ["tests/unit/test_receipts.py"]
AC = "bones/access.py"
AX = ["tests/unit/test_access.py"]
VT, MS = "bones/verifier_tools.py", "mcp/bones_mcp.py"
VX = ["tests/unit/test_verifier_tools.py"]
MX = ["tests/unit/test_mcp_server.py"]
MK, PL = "bones/masking.py", "bones/planners.py"
KT = ["tests/unit/test_masking.py", "tests/properties/test_p13_masking_leaves_no_card_or_email.py"]
# (file, old, new, tests, declared count)
MUTANTS: dict[str, tuple] = {
    "A1 approval: the MAC is not compared (any well-formed token passes)": (AP, "or not hmac.compare_digest(mac, self._mac(payload)):", "or False:", AT, 1),
    "A2 approval: the MAC is compared with == (not constant time) and ignores the payload": (AP, "not hmac.compare_digest(mac, self._mac(payload))", "mac != self._mac(b'')", AT, 1),
    "A3 approval: the plan hash is not checked": (AP, "        if not hmac.compare_digest(payload[:32].hex(), plan_hash_hex):", "        if False:", AT, 1),
    "A4 approval: expiry is checked with > instead of >= (a token lives one tick too long)": (AP, "        if self._clock() >= expires:", "        if self._clock() > expires:", AT, 1),
    "A5 approval: a used nonce is not remembered": (AP, "        self._used.add(nonce_sha256)", "        pass", AT, 1),
    "A6 approval: reuse is checked after the plan (the wrong rule name is reported)": (AP, '        if nonce_hash in self._used:\n            raise Rejected("R27.reused", "this approval was already used; a new one is needed")\n', "", AT, 1),
    "A7 approval: the token text may be non-canonical (padding bits are ignored)": (AP, "    if _b64(raw) != text:\n        raise ValueError(\"not canonical\")\n", "", AT, 1),
    "A8 approval: the MAC has no domain tag": (AP, "hmac.new(self._secret, MAC_DOMAIN + payload, hashlib.sha256).digest()", "hmac.new(self._secret, payload, hashlib.sha256).digest()", AT, 1),
    "A9 engine: the nonce is written to the journal AFTER the plan starts": (EN, '        if checked is not None:                                      # the nonce is written down BEFORE the plan starts: a crash cannot make it reusable\n            self.journal.append("approval", {"plan_id": plan_id, "nonce_sha256": checked.nonce_sha256, "plan_hash": checked.plan_hash})\n            self.approver.consume(checked.nonce_sha256)\n', "", AT, 1),
    "A10 engine: a restart forgets the approvals the journal remembers": (EN, '                if rec.kind == "approval":\n                    self.approver.consume(rec.data["nonce_sha256"])', '                if False:\n                    self.approver.consume(rec.data["nonce_sha256"])', AT, 1),
    "A11 engine: the approval is not required even when the engine says it is": (EN, "                if self.require_approval:\n", "                if False:\n", AT, 1),
    "A12 engine: the state root is read again from the disk instead of from the simulated snapshot": (EN, "        root = compute_state_root(manifest_from_snapshot(snap))", "        from .manifest import build_manifest\n        root = compute_state_root(build_manifest(self.scope, 'deep'))", AT, 1),
    "R1 receipts: the hash leaves out the previous receipt's hash": (RC, "    return hashlib.sha256(HASH_DOMAIN + canonical({k: v for k, v in body.items() if k not in (\"hash\", \"sig\")})).hexdigest()", "    return hashlib.sha256(HASH_DOMAIN + canonical({k: v for k, v in body.items() if k not in (\"hash\", \"sig\", \"prev\")})).hexdigest()", RT, 1),
    "R2 verifier: the signature is not checked": (VR, "        if problem is None and not ed25519_verify(", "        if problem is None and False and not ed25519_verify(", RT, 1),
    "R3 verifier: the chain link (prev) is not checked": (VR, "        if problem is None and r[\"prev\"] != prev:", "        if False:", RT, 1),
    "R4 verifier: the receipt hash is not recomputed": (VR, "                if hashlib.sha256(HASH_DOMAIN + canonical(body)).hexdigest() != r[\"hash\"]:", "                if False:", RT, 1),
    "R5 verifier: a signature with S at or above the group order is accepted": (VR, "        if a_point is None or r_point is None or s >= L:", "        if a_point is None or r_point is None:", RT, 1),
    "R6 verifier: the position number n is not checked": (VR, "    if type(r[\"n\"]) is not int or r[\"n\"] != index:", "    if type(r[\"n\"]) is not int:", RT, 1),
    "R7 verifier: the expected count is ignored (a cut-off tail goes unnoticed)": (VR, "    if expected_count is not None and len(chain) != expected_count:", "    if False:", RT, 1),
    "R8 verifier: a missing public key falls back to the key in the file": (VR, "    if not args.public_key:\n        print(\"no public key given", "    if False:\n        print(\"no public key given", RT, 1),
    "R9 writer: a broken chain on disk is extended anyway": (RC, "        if not verdict.ok:\n            raise ReceiptError(", "        if False:\n            raise ReceiptError(", RT, 1),
    "R10 writer: the signature has no domain tag": (RC, "    return SIG_DOMAIN + str(receipt[\"hash\"]).encode(\"ascii\")", "    return str(receipt[\"hash\"]).encode(\"ascii\")", RT, 1),
    "R11 engine: an aborted plan gets no receipt": (EN, "        self._write_receipt(plan_dict, result, started, root_before)", "        if result.status == \"applied\":\n            self._write_receipt(plan_dict, result, started, root_before)", RT, 1),
    "R12 engine: the receipt stores the approval token instead of the hash of the nonce": (EN, "\"approval_nonce_sha256\": approval.data[\"nonce_sha256\"] if approval else None", "\"approval_nonce_sha256\": approval.data[\"plan_hash\"] if approval else None", RT, 1),
    "K1 access: the agent credential may approve": (AC, '        if route == "approve":\n            return Decision(403, "agent", "agent_credential_cannot_approve")\n', "", AX, 1),
    "K2 access: a bearer token that is only a prefix of the agent token passes": (AC, "not _same(token, self._agent)", "not self._agent.startswith(token)", AX, 1),
    "K3 access: the Origin check is a prefix match": (AC, "origin not in self._origins", "not any(origin.startswith(o) for o in self._origins)", AX, 1),
    "K4 access: the CSRF header is not compared": (AC, 'not _same(h.get(CSRF_HEADER.lower()), session.csrf_token)', "False", AX, 1),
    "K5 access: a missing Origin is allowed": (AC, "(not isinstance(origin, str) or origin not in self._origins)", "(isinstance(origin, str) and origin not in self._origins)", AX, 1),
    "K6 access: sessions never expire": (AC, "if now >= s.expires_ns]", "if False]", AX, 1),
    "K7 access: the session cap is not enforced": (AC, "        while len(self._sessions) >= self._max:\n", "        while False:\n", AX, 1),
    "K8 access: a human may approve with a GET": (AC, '            if method != "POST":\n                return Decision(405, "none", "method")', "            pass", AX, 1),
    "K9 access: the session cookie is not HttpOnly": (AC, '"Path=/", "HttpOnly", "SameSite=Strict"', '"Path=/", "SameSite=Strict"', AX, 1),
    "K10 access: a bad Authorization header is ignored and the human path runs": (AC, 'if "authorization" in h:', 'if "authorization" in h and _same(str(h["authorization"])[7:], self._agent):', AX, 1),
    "V1 tools: the state-root check is a string prefix (a sibling named state-evil passes)": (VT, 'return path == root or path.startswith(root + os.sep)', "return path.startswith(root)", VX, 1),
    "V2 tools: the state-root check is skipped": (VT, "        if not _inside(root, target):\n", "        if False:\n", VX, 1),
    "V3 tools: the fuzz trial cap is gone": (VT, "trials = _int(trials, 1, MAX_FUZZ_TRIALS, \"trials\")", "trials = _int(trials, 1, 10**9, \"trials\")", VX, 1),
    "V4 tools: a skipped test counts as passing": (VT, 'total = {k: sum(counts[f][k] for f in ran) for k in ("passed", "failed", "skipped")}', 'total = {k: sum(counts[f][k] + (counts[f]["skipped"] if k == "passed" else 0) for f in ran) for k in ("passed", "failed", "skipped")}', VX, 1),
    "V5 tools: a failing test file does not make the requirement fail": (VT, 'status = "failing" if total["failed"] else', 'status = "failing" if False else', VX, 1),
    "V6 tools: simulate reports the state before the plan, not after": (VT, "after: Snapshot = sim.final", "after: Snapshot = before", VX, 1),
    "V7 tools: R numbers are read from comments and code, not only the docstring": (VT, 'doc = ast.get_docstring(ast.parse(handle.read())) or ""', 'doc = handle.read()', VX, 1),
    "V8 tools: a root that is not a folder is accepted": (VT, '        raise ToolError("bad_config", f"{name} is not a folder")', "        pass", VX, 1),
    "V9 tools: verify_journal says ok whatever the journal": (VT, '"ok": result.ok,', '"ok": True,', VX, 1),
    "V10 tools: the simulation rejection is reported as ok": (VT, '        return {"ok": False, "rule": step.rule or "R3.rejected"', '        return {"ok": True, "rule": step.rule or "R3.rejected"', VX, 1),
    "S1 server: the tools are not marked read-only": (MS, "READ_ONLY = ToolAnnotations(readOnlyHint=True,", "READ_ONLY = ToolAnnotations(readOnlyHint=False,", MX, 1),
    "S2 server: a request error is raised instead of returned with its reason": (MS, "    except vt.ToolError as exc:\n        return {\"ok\": False, \"error\": exc.code, \"message\": exc.message}", "    except vt.ToolError as exc:\n        raise", MX, 1),
    "S3 server: a bad start folder gives a traceback and exit code 1": (MS, "        return 2\n", "        raise\n", MX, 1),
    "C1 masking: the Luhn doubling rule is wrong in luhn_valid (digits above 5, not above 4, are reduced)": (MK, "            n = n * 2 - 9 if n > 4 else n * 2", "            n = n * 2 - 9 if n > 5 else n * 2", KT, 1),
    "C19 masking: the Luhn doubling rule is wrong in the window sums": (MK, "twice = d * 2 - 9 if d > 4 else d * 2", "twice = d * 2 - 9 if d > 5 else d * 2", KT, 1),
    "C2 masking: cards of 12 digits are masked and 19-digit ones are not": (MK, "CARD_MIN, CARD_MAX = 13, 19", "CARD_MIN, CARD_MAX = 12, 18", KT, 1),
    "C3 masking: only the whole digit run is checked, not the windows inside it": (MK, "        windows = _luhn_windows(digits)\n", "        windows = [(0, len(digits))] if luhn_valid(''.join(map(str, digits))) and len(digits) <= CARD_MAX else []\n", KT, 1),
    "C4 masking: IPv6 addresses are not masked": (MK, "    text = _IPV6_CANDIDATE.sub(lambda m: _mask_ipv6(m, counts), text)\n", "", KT, 1),
    "C5 masking: a private-key block with no end line is not masked": (MK, "(?:-----END [A-Z ]*PRIVATE KEY-----|\\Z)", "(?:-----END [A-Z ]*PRIVATE KEY-----)", KT, 1),
    "C6 masking: the file-extension rule is gone (the extension is swallowed by the email)": (MK, "    if len(labels) >= 3 and labels[-1].lower() in FILE_EXTENSIONS:", "    if False:", KT, 1),
    "C7 masking: a secret assignment masks the name too": (MK, 'm.group("name") + m.group("sep") + m.group("quote") + _count(counts, "secret")', 'm.group("quote") + _count(counts, "secret")', KT, 1),
    "C8 masking: international numbers of any length are masked": (MK, "        if not 8 <= sum(c.isdecimal() for c in text) <= 15:\n            return text\n", "        pass\n", KT, 1),
    "C9 masking: the listing names are not masked": (PL, "        m = mask(e.path)\n", "        m = type('M', (), {'text': e.path, 'counts': {}})()\n", KT, 1),
    "C10 masking: a planner is treated as local unless it says it uses a model": (PL, 'getattr(planner, "uses_model", True) is not False', 'getattr(planner, "uses_model", False) is not False', KT, 1),
    "C11 masking: contents are passed to a planner that did not ask for them": (PL, 'consent if getattr(planner, "accepts_contents", False) is True else None', "consent", KT, 1),
    "C12 masking: the content is read as text without the NUL check": (PL, '        if b"\\0" in data:\n', "        if False:\n", KT, 1),
    "C13 masking: the one-byte-over read that detects a cut is missing": (PL, "read(path, consent.max_bytes_per_file + 1)", "read(path, consent.max_bytes_per_file)", KT, 1),
    "C14 masking: the total content cap is ignored": (PL, "        if total + len(data) > consent.max_total_bytes:", "        if False:", KT, 1),
    "C15 masking: an ambiguous masked name is mapped back to one of the real names (a guess)": (PL, "if len(paths) == 1}", "if len(paths) >= 1}", KT, 1),
    "C16 masking: a masked folder prefix is not mapped back": (PL, "        if head in table:\n", "        if False:\n", KT, 1),
    "C17 masking: a placeholder contains a digit": (MK, '"card": "[CARD]"', '"card": "[CARD1]"', KT, 1),
    "C18 masking: a consent may name a folder-escaping path": (MK, 'or ".." in p.split("/"):', ":", KT, 1),
    "C20 masking: only the first round of passes runs and the result is returned as it is": (MK, "        if not counts:\n            return Masked(text, total)\n        total = merge_counts(total, counts)\n", "        total = merge_counts(total, counts)\n        return Masked(text, total)\n", KT, 1),
    "C21 masking: a text that has not settled is returned instead of refused": (MK, '    raise MaskingError(f"masking did not settle after {MAX_ROUNDS} rounds")', "    return Masked(text, total)", KT, 1),
    "C22 masking: the key shape with a distinctive prefix needs a look-behind again (back-to-back keys settle one per round)": (MK, '    r"AKIA[0-9A-Z]{16}",', '    _B + r"AKIA[0-9A-Z]{16}",', KT, 1),
    "C23 masking: a text that cannot be masked is not turned into a named refusal": (PL, "        except MaskingError:\n", "        except ZeroDivisionError:\n", KT, 1),
}


def main() -> int:
    only = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else None
    killed = ran = 0
    problems: list[str] = []
    for label, (path, old, new, tests, count) in MUTANTS.items():
        if only and label.split(" ")[0] not in only:
            continue
        ran += 1
        work = tempfile.mkdtemp(prefix="bones-p4-mutant-")
        try:
            for folder in ("bones", "tests", "scripts", "mcp"):
                if os.path.isdir(os.path.join(REPO, folder)):
                    shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
            target = os.path.join(work, path)
            source = open(target, encoding="utf-8").read()
            if source.count(old) != count:
                print(f"STALE PATCH ({source.count(old)} matches, declared {count}): {label}")
                problems.append(label + " (stale patch)")
                continue
            open(target, "w", encoding="utf-8").write(source.replace(old, new))
            code, reason = run_tests(work, tests, [])
            status = "KILLED" if (code == 1 and reason) else ("ERROR?" if code else "SURVIVED")
            killed += status == "KILLED"
            if status != "KILLED":
                problems.append(f"{label} ({status})")
            print(f"{status:8} {label}", flush=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    print(f"\nkilled: {killed} of {ran}")
    for p in problems:
        print(f"NOT KILLED: {p}")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
