"""O14: the deploy files for ORBIT. Checks what can be checked without building an image: Python 3.11, a non-root user, only the folders the app needs,
no secret copied in, a health check, the app started through its factory, and requirements that match what the code imports."""
import os
import re
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOCKER = open(os.path.join(REPO, "Dockerfile"), encoding="utf-8").read()
IGNORE = open(os.path.join(REPO, ".dockerignore"), encoding="utf-8").read().split()
def test_the_image_is_python_311_and_runs_as_a_non_root_user():
    assert re.search(r"^FROM python:3\.11-slim$", DOCKER, re.M)
    assert re.search(r"^USER orbit$", DOCKER, re.M) and "--uid 1000" in DOCKER
def test_only_the_runtime_and_the_app_are_copied_and_no_secret_or_key():
    copies = re.findall(r"^COPY (\S+) ", DOCKER, re.M)
    assert set(copies) == {"requirements-app.txt", "bones", "apps/__init__.py", "apps/orbit", "docs/scorecard.json"}
    for pattern in (".env", ".env.*", "*.key", ".git", "_reference", ".kiro"):
        assert pattern in IGNORE, pattern
    assert not re.search(r"(?i)(secret|token|password|api[_-]?key)\s*=\s*\S{8,}", DOCKER)
def test_the_container_starts_the_app_factory_listens_on_all_interfaces_and_has_a_health_check():
    assert "apps.orbit.server:make_app --factory" in DOCKER and "--host 0.0.0.0" in DOCKER and "${PORT:-8000}" in DOCKER and "HEALTHCHECK" in DOCKER and "/health" in DOCKER
def test_state_goes_to_a_data_folder_owned_by_the_app_user():
    assert "ORBIT_BASE_DIR=/data/orbit" in DOCKER and "chown orbit:orbit /data" in DOCKER
def test_the_app_requirements_cover_what_the_code_imports():
    req = open(os.path.join(REPO, "requirements-app.txt"), encoding="utf-8").read().lower()
    for package in ("fastapi", "uvicorn", "jsonschema"):
        assert package in req
    for forbidden in ("pytest", "hypothesis", "httpx", "mcp", "cryptography"):
        assert forbidden not in req, forbidden
def test_the_modules_in_the_image_import_only_what_the_image_installs():
    import ast
    allowed = {"fastapi", "starlette", "uvicorn", "jsonschema", "pydantic", "bones", "apps"}
    stdlib = set(__import__("sys").stdlib_module_names)
    for folder in ("apps/orbit", "bones"):
        for base, _, files in os.walk(os.path.join(REPO, folder)):
            for name in files:
                if not name.endswith(".py"):
                    continue
                tree = ast.parse(open(os.path.join(base, name), encoding="utf-8").read())
                for node in ast.walk(tree):
                    mods = [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else ([node.module.split(".")[0]] if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module else [])
                    for m in mods:
                        assert m in stdlib or m in allowed, (os.path.join(base, name), m)
# --- Staged Pay has its own image ----------------------------------------------------------------------------------------------------
SC = open(os.path.join(REPO, "Dockerfile.second_chance"), encoding="utf-8").read()
def test_the_second_chance_image_is_python_311_non_root_and_copies_only_its_own_app():
    assert re.search(r"^FROM python:3\.11-slim$", SC, re.M) and re.search(r"^USER sc$", SC, re.M)
    assert set(re.findall(r"^COPY (\S+) ", SC, re.M)) == {"requirements-app.txt", "bones", "apps/__init__.py", "apps/second_chance", "docs/scorecard.json"}
    assert "apps/orbit" not in SC and "apps.second_chance.server:make_app --factory" in SC and "HEALTHCHECK" in SC and "SC_BASE_DIR=/data/second-chance" in SC
    assert not re.search(r"(?i)(secret|token|password|api[_-]?key)\s*=\s*\S{8,}", SC)
def test_neither_app_imports_the_other_and_bones_imports_neither():
    import ast
    for folder, banned in (("apps/orbit", "apps.second_chance"), ("apps/second_chance", "apps.orbit"), ("bones", "apps")):
        for base, _, files in os.walk(os.path.join(REPO, folder)):
            for name in files:
                if name.endswith(".py"):
                    tree = ast.parse(open(os.path.join(base, name), encoding="utf-8").read())
                    for node in ast.walk(tree):
                        mods = [a.name for a in node.names] if isinstance(node, ast.Import) else ([node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else [])
                        assert not [m for m in mods if m == banned or m.startswith(banned + ".")], (base, name, mods)
def test_second_chance_modules_import_only_what_its_image_installs():
    import ast
    allowed = {"fastapi", "starlette", "uvicorn", "jsonschema", "pydantic", "bones", "apps"}
    stdlib = set(__import__("sys").stdlib_module_names)
    for base, _, files in os.walk(os.path.join(REPO, "apps", "second_chance")):
        for name in files:
            if name.endswith(".py"):
                tree = ast.parse(open(os.path.join(base, name), encoding="utf-8").read())
                for node in ast.walk(tree):
                    mods = [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else ([node.module.split(".")[0]] if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module else [])
                    for m in mods:
                        assert m in stdlib or m in allowed, (name, m)

def test_the_images_carry_exactly_the_result_files_and_the_contract_the_scorecard_page_reads_and_no_other_docs():
    for text in (DOCKER, SC):
        assert "COPY docs/scorecard.json docs/mutants.json docs/skeleton.json docs/CONTRACT.md ./docs/" in text
    assert "docs/*" in IGNORE and {"!docs/scorecard.json", "!docs/mutants.json", "!docs/skeleton.json", "!docs/CONTRACT.md"} <= set(IGNORE) and "docs" not in IGNORE
    for name in ("scorecard.json", "mutants.json", "skeleton.json", "CONTRACT.md"):
        assert os.path.isfile(os.path.join(REPO, "docs", name))
