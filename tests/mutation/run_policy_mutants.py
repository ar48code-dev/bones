"""Planted bugs for the signed policy and the protected-path rule (T11), on throwaway copies in /tmp (the repository is never touched).
    python tests/mutation/run_policy_mutants.py
KILLED = at least one of the policy / protected-path unit tests or the P12 properties FAILS WITH AN ASSERTION OR A RUNTIME ERROR
(a collection error or anything else is reported as ERROR? and never counted). The three columns say which group caught it."""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_engine_mutants import REPO, run_tests  # noqa: E402

POLICY, SIM, ENGINE = "bones/policy.py", "bones/simulate.py", "bones/engine.py"
MUTANTS: dict[str, tuple[str, str, str]] = {
    "Y1 the signature is checked but the result is ignored": (POLICY, "    if not ok:\n        raise PolicyInvalid(\"the policy signature", "    if False:\n        raise PolicyInvalid(\"the policy signature"),
    "Y2 a policy without a 'sig' is accepted": (POLICY, "    if not isinstance(sig, str):\n        raise PolicyInvalid(\"the policy is unsigned (no 'sig' field)\")\n",
        "    if not isinstance(sig, str):\n        v, r, pr, li, al, cr = _validate(doc)\n        return Policy(v, r, pr, li, al, cr, 'unsigned')\n"),
    "Y3 field validation is skipped after the signature check": (POLICY, "    version, roots, protected, limits, allow, created = _validate(doc)\n", "    version, roots, protected, limits, allow, created = 1, tuple(doc.get('scope_roots', ())), tuple(doc.get('protected_paths', ())), dict(doc.get('limits', {})), {k: tuple(v) for k, v in doc.get('allowlists', {}).items()}, doc.get('created_at', '')\n"),
    "Y4 unknown fields are accepted": (POLICY, "    if unknown:\n        raise PolicyInvalid(f\"unknown field(s)", "    if False:\n        raise PolicyInvalid(f\"unknown field(s)"),
    "Y5 the signature does not cover the domain tag": (POLICY, "    return DOMAIN + canonical(", "    return b'' + canonical("),
    "Y6 the signature does not cover the protected paths": (POLICY, "    return DOMAIN + canonical({k: v for k, v in doc.items() if k != \"sig\"})", "    return DOMAIN + canonical({k: v for k, v in doc.items() if k not in (\"sig\", \"protected_paths\")})"),
    "Y7 a private key readable by others is accepted": (POLICY, "    if before.st_mode & 0o077:", "    if False:"),
    "Y8 no pinned key means the runtime trusts any key": (POLICY, "        if not value:\n            raise PolicyInvalid(f\"no pinned public key", "        if not value:\n            return Ed25519.derive_public_key(bytes(32))\n            raise PolicyInvalid(f\"no pinned public key"),
    "Y9 duplicate keys in the file are accepted": (POLICY, "        if key in out:\n            raise PolicyInvalid(f\"duplicate key", "        if False:\n            raise PolicyInvalid(f\"duplicate key"),
    "Y10 the key file is created without fchmod (umask decides the mode)": (POLICY, "        os.fchmod(fd, 0o600)", "        pass"),
    "Y11 the key may be created inside the repository": (POLICY, "    if _inside_repo(os.path.dirname(os.path.abspath(path)) or \".\"):", "    if False:"),
    "Y12 the policy hash does not depend on the signed bytes": (POLICY, "hashlib.sha256(signed_bytes).hexdigest())", "hashlib.sha256(b'policy').hexdigest())"),
    "E1 protected paths are compared by string prefix": (SIM, "            if parts[:len(guarded)] == guarded:", "            if \"/\".join(parts).startswith(\"/\".join(guarded)):"),
    "E2 moving or trashing a folder that contains a protected path is allowed": (SIM, "if name != \"dst\" and carries and parts and len(parts)", "if False and parts and len(parts)"),
    "E3 the destination of a move or copy is not checked": (SIM, "        if rel is None:\n            continue\n        parts = resolve(rel).parts", "        if rel is None or name == \"dst\":\n            continue\n        parts = resolve(rel).parts"),
    "E4 the check looks at the raw text, not the resolved path": (SIM, "        parts = resolve(rel).parts\n        for guarded", "        parts = tuple(p for p in rel.split(\"/\") if p not in (\"\", \".\"))\n        for guarded"),
    "E5 the engine does not hand the protected paths to the simulator": (ENGINE, "enforce_permissions=self.enforce, protected=self.protected)", "enforce_permissions=self.enforce)"),
    "E6 the executor does not re-check at apply time": (ENGINE, "        if self.protected:\n            check_protected(self.protected, action, self.scope.resolve)", "        if False:\n            check_protected(self.protected, action, self.scope.resolve)"),
    "E7 a protected path that does not exist yet is ignored": (SIM, "        parts = resolve(rel).parts\n        for guarded in protected:", "        resolved = resolve(rel)\n        parts = resolved.parts\n        if not resolved.exists:\n            continue\n        for guarded in protected:"),
}


def main() -> int:
    groups = {"unit": ["tests/unit/test_policy.py", "tests/unit/test_protected_paths.py"], "P12": ["tests/properties/test_p12_policy_tamper.py"]}
    killed = 0
    survivors: list[str] = []
    for label, (path, old, new) in MUTANTS.items():
        work = "/tmp/bones-policy-mutant"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        for folder in ("bones", "tests"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns("__pycache__", "mutation"))
        source = open(os.path.join(work, path), encoding="utf-8").read()
        if old not in source:
            print(f"PATCH NOT APPLIED: {label}")
            survivors.append(label + " (patch not applied)")
            continue
        open(os.path.join(work, path), "w", encoding="utf-8").write(source.replace(old, new, 1))
        verdicts = {}
        for name, targets in groups.items():
            code, reason = run_tests(work, targets, [])
            verdicts[name] = "kill" if (code and reason) else ("ERROR?" if code else "-")
        hit = any(v == "kill" for v in verdicts.values())
        status = "KILLED" if hit else ("ERROR?" if any(v == "ERROR?" for v in verdicts.values()) else "SURVIVED")
        killed += status == "KILLED"
        if status != "KILLED":
            survivors.append(label)
        print(f"{status:8} unit={verdicts['unit']:6} P12={verdicts['P12']:6} {label}", flush=True)
    print(f"\nkilled: {killed} of {len(MUTANTS)}")
    for s in survivors:
        print(f"NOT KILLED: {s}")
    shutil.rmtree("/tmp/bones-policy-mutant", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
