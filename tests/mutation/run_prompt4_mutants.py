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
