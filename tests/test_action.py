"""Structural and security checks for CI and the two Seam Action workflow templates."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"
CHECK = ROOT / "action" / "seam-check.yml"
PUBLISH = ROOT / "action" / "seam-publish.yml"
README = ROOT / "action" / "README.md"

BANNED = re.compile(r"equivalent|proven|verified|guaranteed", re.IGNORECASE)


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def _split_flow(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    quote = ""
    current: list[str] = []
    for ch in text:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            current.append(ch)
        elif ch in "[{":
            depth += 1
            current.append(ch)
        elif ch in "]}":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(text: str):
    text = text.strip()
    if text == "":
        return None
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [] if not inner else [_parse_scalar(part) for part in _split_flow(inner)]
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _key_colon(text: str) -> int | None:
    quote = ""
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch == ":" and (i + 1 == len(text) or text[i + 1] == " "):
            return i
    return None


class _Yaml:
    def __init__(self, text: str) -> None:
        self.raw = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.i = 0

    def _skip(self) -> None:
        while self.i < len(self.raw):
            line = self.raw[self.i]
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                self.i += 1
                continue
            break

    def _indent(self, line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def parse(self):
        self._skip()
        if self.i >= len(self.raw):
            return None
        return self._parse_block(self._indent(self.raw[self.i]))

    def _parse_block(self, level: int):
        self._skip()
        content = _strip_comment(self.raw[self.i]).strip()
        if content.startswith("- ") or content == "-":
            return self._parse_sequence(level)
        return self._parse_mapping(level)

    def _parse_block_scalar(self, parent_indent: int) -> str:
        lines: list[str] = []
        min_indent: int | None = None
        while self.i < len(self.raw):
            line = self.raw[self.i]
            if not line.strip():
                lines.append("")
                self.i += 1
                continue
            indent = self._indent(line)
            if indent <= parent_indent:
                break
            if min_indent is None:
                min_indent = indent
            lines.append(line[min_indent:] if len(line) >= min_indent else line.lstrip())
            self.i += 1
        while lines and lines[-1] == "":
            lines.pop()
        return "\n".join(lines)

    def _parse_value_after_key(self, key_indent: int, value: str):
        if value in ("|", ">"):
            return self._parse_block_scalar(key_indent)
        if value != "":
            return _parse_scalar(value)
        self._skip()
        if self.i < len(self.raw):
            nxt = self.raw[self.i]
            nindent = self._indent(nxt)
            if nindent > key_indent:
                return self._parse_block(nindent)
        return None

    def _parse_mapping(self, level: int, initial: dict | None = None) -> dict:
        result: dict = dict(initial or {})
        while True:
            self._skip()
            if self.i >= len(self.raw):
                break
            line = self.raw[self.i]
            indent = self._indent(line)
            if indent < level:
                break
            if indent > level:
                raise ValueError(f"unexpected indent at line {self.i + 1}: {line!r}")
            content = _strip_comment(line).strip()
            if content.startswith("- ") or content == "-":
                break
            colon = _key_colon(content)
            if colon is None:
                raise ValueError(f"missing key colon at line {self.i + 1}: {line!r}")
            key = content[:colon].strip()
            value = content[colon + 1:].strip()
            self.i += 1
            result[key] = self._parse_value_after_key(level, value)
        return result

    def _parse_sequence(self, level: int) -> list:
        items: list = []
        while True:
            self._skip()
            if self.i >= len(self.raw):
                break
            line = self.raw[self.i]
            indent = self._indent(line)
            if indent < level:
                break
            if indent > level:
                break
            content = _strip_comment(line).strip()
            if not (content.startswith("- ") or content == "-"):
                break
            rest = content[1:].strip()
            self.i += 1
            if rest == "":
                self._skip()
                if self.i < len(self.raw):
                    nindent = self._indent(self.raw[self.i])
                    items.append(self._parse_block(nindent) if nindent > level else None)
                else:
                    items.append(None)
                continue
            colon = _key_colon(rest)
            if colon is None:
                items.append(_parse_scalar(rest))
                continue
            key = rest[:colon].strip()
            value = rest[colon + 1:].strip()
            key_indent = level + 2
            item = {key: self._parse_value_after_key(key_indent, value)}
            self._skip()
            if self.i < len(self.raw):
                nxt_indent = self._indent(self.raw[self.i])
                if nxt_indent > level:
                    item = self._parse_mapping(nxt_indent, initial=item)
            items.append(item)
        return items


def _parse_yaml(path: Path) -> dict:
    doc = _Yaml(path.read_text(encoding="utf-8")).parse()
    assert isinstance(doc, dict), f"{path} did not parse to a mapping"
    return doc


def _job(doc: dict) -> dict:
    assert len(doc["jobs"]) == 1
    return next(iter(doc["jobs"].values()))


def _steps(doc: dict) -> list[dict]:
    return _job(doc)["steps"]


def _step_by_id(steps: list[dict], step_id: str) -> dict:
    return next(step for step in steps if step.get("id") == step_id)


def _run_texts(doc: dict) -> list[str]:
    return [step.get("run", "") for step in _steps(doc) if "run" in step]


def _extract_python(run_text: str) -> str:
    lines = run_text.splitlines()
    for i, line in enumerate(lines):
        if "python3 - <<'PY'" in line:
            body: list[str] = []
            for line2 in lines[i + 1:]:
                if line2 == "PY":
                    return "\n".join(body)
                body.append(line2)
            raise AssertionError("unterminated python heredoc")
    raise AssertionError("no python heredoc in run step")


def _outputs(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key] = value
    return result


def _run_script(code: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    full_env = {**os.environ, **env}
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=cwd,
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _gate_script() -> str:
    steps = _steps(_parse_yaml(CHECK))
    return _extract_python(_step_by_id(steps, "gate")["run"])


def _config_script() -> str:
    steps = _steps(_parse_yaml(CHECK))
    return _extract_python(_step_by_id(steps, "config")["run"])


def _publish_config_script() -> str:
    steps = _steps(_parse_yaml(PUBLISH))
    return _extract_python(_step_by_id(steps, "config")["run"])


def _resolve_script() -> str:
    steps = _steps(_parse_yaml(PUBLISH))
    return _extract_python(_step_by_id(steps, "resolve")["run"])


def _meta_script() -> str:
    steps = _steps(_parse_yaml(CHECK))
    step = next(s for s in steps if s.get("name") == "Write artifact metadata")
    return _extract_python(step["run"])


def _download_script() -> str:
    steps = _steps(_parse_yaml(PUBLISH))
    return _extract_python(_step_by_id(steps, "download")["run"])


def _publish_head_flag_script() -> str:
    steps = _steps(_parse_yaml(PUBLISH))
    step = next(s for s in steps if s.get("name") == "Publish receipt")
    return _extract_python(step["run"])


class _Handler(BaseHTTPRequestHandler):
    routes: dict[str, dict] = {}

    def do_GET(self) -> None:
        payload = self.routes.get(self.path)
        if payload is None:
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        return


class _GitHubAPI:
    def __init__(self, routes: dict[str, dict]) -> None:
        _Handler.routes = routes
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def test_ci_triggers_permissions_and_matrix():
    doc = _parse_yaml(CI)
    on = doc["on"]
    assert on["push"]["branches"] == ["main"]
    assert "pull_request" in on
    assert doc["permissions"] == {"contents": "read"}
    job = _job(doc)
    assert job["runs-on"] == "${{ matrix.os }}"
    assert job["strategy"]["matrix"]["os"] == ["ubuntu-latest", "windows-latest"]
    assert job["strategy"]["matrix"]["python-version"] == ["3.11"]
    assert isinstance(job["timeout-minutes"], int) and job["timeout-minutes"] > 0


def test_ci_runs_full_suite_with_uv_and_pytest():
    doc = _parse_yaml(CI)
    steps = _steps(doc)
    uses = [step.get("uses") for step in steps]
    assert "actions/checkout@v4" in uses
    assert "actions/setup-python@v5" in uses
    assert "astral-sh/setup-uv@v5" in uses
    runs = "\n".join(_run_texts(doc))
    assert "uv sync" in runs
    assert "pytest -v" in runs
    assert "-m " not in runs
    assert "--ignore" not in runs
    assert "--deselect" not in runs
    assert " -k " not in runs
    assert "skip" not in runs.lower()


def test_check_trigger_permissions_and_concurrency():
    doc = _parse_yaml(CHECK)
    assert doc["on"]["pull_request"]["types"] == ["opened", "synchronize", "reopened", "labeled", "edited"]
    assert doc["permissions"] == {"contents": "read"}
    assert all(value == "read" for value in doc["permissions"].values())
    concurrency = doc["concurrency"]
    assert concurrency["group"] == "seam-check-${{ github.event.pull_request.number }}"
    assert concurrency["cancel-in-progress"] is True
    job = _job(doc)
    assert "permissions" not in job


def test_check_run_scripts_never_interpolate_untrusted_pr_data():
    doc = _parse_yaml(CHECK)
    for script in _run_texts(doc):
        assert "${{" not in script
        for needle in ("github.event.pull_request.title", "github.event.pull_request.body", "github.head_ref"):
            assert needle not in script
    gate = _step_by_id(_steps(doc), "gate")
    assert gate["env"]["PR_TITLE"] == "${{ github.event.pull_request.title }}"
    assert "labels" in gate["env"]["PR_LABELS"]


def test_check_gate_runs_before_checkout_and_dependency_install():
    doc = _parse_yaml(CHECK)
    steps = _steps(doc)
    gate_index = next(i for i, step in enumerate(steps) if step.get("id") == "gate")
    config_index = next(i for i, step in enumerate(steps) if step.get("id") == "config")
    assert "uses" not in steps[gate_index]
    assert gate_index < config_index
    for i, step in enumerate(steps):
        if i <= config_index:
            continue
        if step.get("name") == "Skip notice":
            assert "should_run" in step.get("if", "")
            continue
        assert "should_run" in step.get("if", ""), step.get("name")
        assert "== 'true'" in step.get("if", ""), step.get("name")
    first_uses = next(i for i, step in enumerate(steps) if "uses" in step)
    assert gate_index < first_uses
    assert config_index < next(i for i, step in enumerate(steps) if step.get("uses") == "astral-sh/setup-uv@v5")
    assert config_index < next(i for i, step in enumerate(steps) if step.get("uses") == "actions/setup-python@v5")
    for step_id in ("gate", "config"):
        script = _extract_python(_step_by_id(steps, step_id)["run"])
        assert "pip install" not in script
        assert "uv " not in script
    assert "tomllib" in _step_by_id(steps, "config")["run"]
    assert "seam.toml" in _step_by_id(steps, "config")["env"]["SEAM_TOML"]


def test_check_gate_script_title_and_label_logic(tmp_path):
    script = _gate_script()
    cases = [
        ("refactor: simplify parser", [], "true", "false"),
        ("  Refactor: leading space", [], "true", "false"),
        ("chore(refactor): tidy helper", [], "true", "false"),
        ("Chore(Refactor) tidy helper", [], "true", "false"),
        ("fix: unrelated", ["bug"], "false", "true"),
        ("fix: unrelated", ["Refactor"], "true", "false"),
        ("fix: unrelated", [" refactor "], "true", "false"),
        ("fix: unrelated", ["refactoring"], "false", "true"),
        ("fix: unrelated", [], "false", "true"),
    ]
    for title, labels, want_run, want_config in cases:
        out = tmp_path / "out.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(
            script,
            {"PR_TITLE": title, "PR_LABELS": json.dumps(labels), "GITHUB_OUTPUT": str(out)},
            tmp_path,
        )
        assert proc.returncode == 0, proc.stderr
        parsed = _outputs(out)
        assert parsed["should_run"] == want_run, title
        assert parsed["needs_config"] == want_config, title
    out = tmp_path / "bad.txt"
    out.write_text("", encoding="utf-8")
    proc = _run_script(
        script,
        {"PR_TITLE": "fix", "PR_LABELS": "{not json", "GITHUB_OUTPUT": str(out)},
        tmp_path,
    )
    assert proc.returncode == 0
    assert _outputs(out) == {"should_run": "false", "needs_config": "true"}


def test_check_config_gate_script_always_flag(tmp_path):
    script = _config_script()
    cases = [
        ("always = true\n", "true"),
        ("always = false\n", "false"),
        ('always = "true"\n', "false"),
        ("max_examples = 50\n", "false"),
        ("not = [valid\n", "false"),
        (None, "false"),
    ]
    for text, expected in cases:
        config = tmp_path / "seam.toml"
        if text is None:
            config.unlink(missing_ok=True)
        else:
            config.write_text(text, encoding="utf-8")
        out = tmp_path / "out.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(
            script,
            {"SEAM_TOML": str(config), "GITHUB_OUTPUT": str(out)},
            tmp_path,
        )
        assert proc.returncode == 0, proc.stderr
        assert _outputs(out)["should_run"] == expected, text


def test_check_fetches_base_and_head_and_checks_out_pr():
    doc = _parse_yaml(CHECK)
    steps = _steps(doc)
    checkouts = [step for step in steps if step.get("uses") == "actions/checkout@v4"]
    full = [step for step in checkouts if step.get("with", {}).get("fetch-depth") == 0]
    assert len(full) == 1
    assert full[0]["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    assert full[0]["with"]["persist-credentials"] is False
    sparse = [step for step in checkouts if step.get("with", {}).get("sparse-checkout") == "seam.toml"]
    assert len(sparse) == 1
    assert sparse[0]["with"]["path"] == ".seam-gate"
    assert sparse[0]["with"]["sparse-checkout-cone-mode"] is False
    assert sparse[0]["if"] == "steps.gate.outputs.needs_config == 'true'"
    fetch = next(step for step in steps if step.get("name") == "Ensure base and head commits are available")
    assert fetch["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert fetch["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert "git fetch" in fetch["run"]
    assert 'git cat-file -e "$BASE_SHA^{commit}"' in fetch["run"]
    assert 'git cat-file -e "$HEAD_SHA^{commit}"' in fetch["run"]


def test_check_installs_seam_and_target_dependencies():
    doc = _parse_yaml(CHECK)
    steps = _steps(doc)
    seam_step = next(step for step in steps if step.get("name") == "Install seam-diff")
    assert seam_step["env"]["SEAM_INSTALL_SPEC"] == "${{ vars.SEAM_INSTALL_SPEC }}"
    assert seam_step["env"]["SEAM_WHEEL_RELEASE"] == "${{ vars.SEAM_WHEEL_RELEASE }}"
    assert "gh release download" in seam_step["run"]
    assert "git+https://github.com/Versa03/seam.git" in seam_step["run"]
    assert '-- "$seam_spec"' in seam_step["run"]
    assert '-- "$SEAM_WHEEL_RELEASE"' in seam_step["run"]
    assert "uv venv .seam-venv" in seam_step["run"]
    target = next(step for step in steps if step.get("name") == "Install target repository dependencies")
    assert "seam.toml" in target["run"]
    assert "pyproject.toml" in target["run"]
    assert "setup.py" in target["run"]
    assert "-e ." in target["run"]
    assert ".seam-venv/bin/python" in target["run"]
    assert "set -f" in target["run"]
    assert "set +f" in target["run"]
    assert "-- $install_spec" in target["run"]


def test_check_cache_check_exit_codes_and_artifact():
    doc = _parse_yaml(CHECK)
    steps = _steps(doc)
    cache = next(step for step in steps if step.get("uses") == "actions/cache@v4")
    assert cache["with"]["path"] == ".seam-cache/strategies"
    assert "seam-strategies-" in cache["with"]["key"]
    run_step = next(step for step in steps if step.get("name") == "Run seam check")
    assert run_step["env"]["FIREWORKS_API_KEY"] == "${{ secrets.FIREWORKS_API_KEY }}"
    assert run_step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert run_step["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    script = run_step["run"]
    assert '.seam-venv/bin/seam check --base "$BASE_SHA" --head "$HEAD_SHA" --out .seam-out' in script
    assert '[ "$code" -eq 0 ] || [ "$code" -eq 1 ]' in script
    assert "! -f .seam-out/receipt.json" in script
    assert "exit 1" in script
    upload = next(step for step in steps if step.get("uses") == "actions/upload-artifact@v4")
    assert upload["with"]["name"] == "seam-receipt"
    assert upload["with"]["path"] == ".seam-out/"
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["retention-days"] == 7
    assert upload["with"]["if-no-files-found"] == "error"


def test_check_meta_script_writes_expected_keys(tmp_path):
    script = _meta_script()
    (tmp_path / ".seam-out").mkdir()
    proc = _run_script(
        script,
        {
            "PR_NUMBER": "12",
            "BASE_SHA": "a" * 40,
            "HEAD_SHA": "b" * 40,
            "REPO": "owner/name",
        },
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    meta = json.loads((tmp_path / ".seam-out" / "meta.json").read_text(encoding="utf-8"))
    assert meta == {
        "pr_number": 12,
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "repo": "owner/name",
    }


def test_publish_trigger_and_permissions():
    doc = _parse_yaml(PUBLISH)
    trigger = doc["on"]["workflow_run"]
    assert trigger["workflows"] == ["Seam Check"]
    assert trigger["types"] == ["completed"]
    assert doc["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pull-requests": "write",
        "checks": "write",
    }
    job = _job(doc)
    assert "permissions" not in job
    assert job["if"] == "github.event.workflow_run.event == 'pull_request'"


def test_publish_never_checks_out_pr_or_uses_model_key():
    doc = _parse_yaml(PUBLISH)
    text = PUBLISH.read_text(encoding="utf-8")
    assert "FIREWORKS_API_KEY" not in text
    steps = _steps(doc)
    checkouts = [step for step in steps if step.get("uses") == "actions/checkout@v4"]
    assert len(checkouts) == 1
    checkout = checkouts[0]
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["sparse-checkout"] == "seam.toml"
    assert checkout["with"]["sparse-checkout-cone-mode"] is False
    assert checkout["with"]["persist-credentials"] is False
    for needle in ("workflow_run.head_sha", "workflow_run.head_branch", "pull_request", "head.sha"):
        assert needle not in checkout["with"]["ref"]
    for script in _run_texts(doc):
        assert "${{" not in script
        assert "pyproject.toml" not in script
        assert "setup.py" not in script
        assert "-e ." not in script
        assert "uv sync" not in script
        assert "pip install -e" not in script


def test_publish_downloads_artifact_and_exits_cleanly_when_absent():
    doc = _parse_yaml(PUBLISH)
    steps = _steps(doc)
    download = _step_by_id(steps, "download")
    assert download["env"]["RUN_ID"] == "${{ github.event.workflow_run.id }}"
    assert download["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    script = download["run"]
    assert "actions/runs/$RUN_ID/artifacts" in script
    assert "seam-receipt" in script
    assert "found=false" in script
    assert "exit 0" in script
    assert "found=true" in script
    assert "zipfile" in script
    assert ".." in script
    for step in steps[steps.index(download) + 1:]:
        assert "steps.download.outputs.found == 'true'" in step.get("if", "")


def test_publish_resolves_pr_and_checks_head_sha_via_api(tmp_path):
    doc = _parse_yaml(PUBLISH)
    steps = _steps(doc)
    resolve = _step_by_id(steps, "resolve")
    assert resolve["env"]["EVENT_HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert resolve["env"]["EVENT_PR_NUMBER"] == "${{ github.event.workflow_run.pull_requests[0].number }}"
    script = _extract_python(resolve["run"])
    assert "/pulls/" in script
    assert "meta.json" in script
    assert "refusing to publish" in script

    (tmp_path / ".seam-artifact").mkdir()
    head_sha = "c" * 40
    meta = {"pr_number": 7, "base_sha": "a" * 40, "head_sha": head_sha, "repo": "o/r"}
    (tmp_path / ".seam-artifact" / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    routes = {
        "/repos/o/r/pulls/7": {"head": {"sha": head_sha}},
        "/repos/o/r/pulls/8": {"head": {"sha": "d" * 40}},
    }
    with _GitHubAPI(routes) as api_url:
        out = tmp_path / "out1.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(
            script,
            {
                "REPO": "o/r",
                "GITHUB_TOKEN": "secret-token-value",
                "EVENT_HEAD_SHA": head_sha,
                "EVENT_PR_NUMBER": "7",
                "GITHUB_API_URL": api_url,
                "GITHUB_OUTPUT": str(out),
            },
            tmp_path,
        )
        assert proc.returncode == 0, proc.stderr
        assert _outputs(out) == {"pr_number": "7", "head_sha": head_sha}
        assert "secret-token-value" not in proc.stdout + proc.stderr

        out2 = tmp_path / "out2.txt"
        out2.write_text("", encoding="utf-8")
        proc = _run_script(
            script,
            {
                "REPO": "o/r",
                "GITHUB_TOKEN": "secret-token-value",
                "EVENT_HEAD_SHA": head_sha,
                "EVENT_PR_NUMBER": "",
                "GITHUB_API_URL": api_url,
                "GITHUB_OUTPUT": str(out2),
            },
            tmp_path,
        )
        assert proc.returncode == 0, proc.stderr
        assert _outputs(out2) == {"pr_number": "7", "head_sha": head_sha}

        forged = {"pr_number": 8, "base_sha": "a" * 40, "head_sha": head_sha, "repo": "o/r"}
        (tmp_path / ".seam-artifact" / "meta.json").write_text(json.dumps(forged), encoding="utf-8")
        out3 = tmp_path / "out3.txt"
        out3.write_text("", encoding="utf-8")
        proc = _run_script(
            script,
            {
                "REPO": "o/r",
                "GITHUB_TOKEN": "secret-token-value",
                "EVENT_HEAD_SHA": head_sha,
                "EVENT_PR_NUMBER": "",
                "GITHUB_API_URL": api_url,
                "GITHUB_OUTPUT": str(out3),
            },
            tmp_path,
        )
        assert proc.returncode != 0
        assert _outputs(out3) == {}
        assert "secret-token-value" not in proc.stdout + proc.stderr

    bad_meta = {"pr_number": 7, "base_sha": "a" * 40, "head_sha": "e" * 40, "repo": "o/r"}
    (tmp_path / ".seam-artifact" / "meta.json").write_text(json.dumps(bad_meta), encoding="utf-8")
    out4 = tmp_path / "out4.txt"
    out4.write_text("", encoding="utf-8")
    proc = _run_script(
        script,
        {
            "REPO": "o/r",
            "GITHUB_TOKEN": "secret-token-value",
            "EVENT_HEAD_SHA": head_sha,
            "EVENT_PR_NUMBER": "7",
            "GITHUB_API_URL": "http://127.0.0.1:1",
            "GITHUB_OUTPUT": str(out4),
        },
        tmp_path,
    )
    assert proc.returncode != 0
    assert _outputs(out4) == {}


def test_publish_reads_fail_on_divergence_from_default_branch_config(tmp_path):
    script = _publish_config_script()
    cases = [
        ("fail_on_divergence = true\n", "true"),
        ("fail_on_divergence = false\n", "false"),
        ('fail_on_divergence = "true"\n', "false"),
        ("max_examples = 50\n", "false"),
        (None, "false"),
    ]
    for text, expected in cases:
        config = tmp_path / "seam.toml"
        if text is None:
            config.unlink(missing_ok=True)
        else:
            config.write_text(text, encoding="utf-8")
        out = tmp_path / "out.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(script, {"GITHUB_OUTPUT": str(out)}, tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert _outputs(out)["fail_on_divergence"] == expected, text


def test_publish_reads_fail_on_resource_regression_from_default_branch_config(tmp_path):
    script = _publish_config_script()
    cases = [
        ("fail_on_resource_regression = true\n", "true", "false"),
        ("fail_on_resource_regression = false\n", "false", "false"),
        ('fail_on_resource_regression = "true"\n', "false", "false"),
        ("fail_on_resource_regression = 1\n", "false", "false"),
        ("fail_on_divergence = true\n", "false", "true"),
        ("fail_on_divergence = true\nfail_on_resource_regression = true\n", "true", "true"),
        ("max_examples = 50\n", "false", "false"),
        ("not = [valid\n", "false", "false"),
        (None, "false", "false"),
    ]
    for text, expected_resource, expected_divergence in cases:
        config = tmp_path / "seam.toml"
        if text is None:
            config.unlink(missing_ok=True)
        else:
            config.write_text(text, encoding="utf-8")
        out = tmp_path / "out.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(script, {"GITHUB_OUTPUT": str(out)}, tmp_path)
        assert proc.returncode == 0, proc.stderr
        outputs = _outputs(out)
        assert outputs["fail_on_resource_regression"] == expected_resource, text
        assert outputs["fail_on_divergence"] == expected_divergence, text


def test_publish_installs_only_seam_and_runs_publish_command():
    doc = _parse_yaml(PUBLISH)
    steps = _steps(doc)
    install = next(step for step in steps if step.get("name") == "Install seam-diff")
    assert install["env"]["SEAM_INSTALL_SPEC"] == "${{ vars.SEAM_INSTALL_SPEC }}"
    assert install["env"]["SEAM_WHEEL_RELEASE"] == "${{ vars.SEAM_WHEEL_RELEASE }}"
    assert "gh release download" in install["run"]
    assert "git+https://github.com/Versa03/seam.git" in install["run"]
    assert '-- "$seam_spec"' in install["run"]
    assert '-- "$SEAM_WHEEL_RELEASE"' in install["run"]
    assert ".seam-venv" in install["run"]
    publish = next(step for step in steps if step.get("name") == "Publish receipt")
    env = publish["env"]
    assert env["REPO"] == "${{ github.repository }}"
    assert env["PR_NUMBER"] == "${{ steps.resolve.outputs.pr_number }}"
    assert env["HEAD_SHA"] == "${{ steps.resolve.outputs.head_sha }}"
    assert env["FAIL_ON_DIVERGENCE"] == "${{ steps.config.outputs.fail_on_divergence }}"
    assert env["FAIL_ON_RESOURCE_REGRESSION"] == (
        "${{ steps.config.outputs.fail_on_resource_regression }}"
    )
    assert "github.event.workflow_run.id" in env["ARTIFACT_URL"]
    assert "steps.download.outputs.artifact_id" in env["ARTIFACT_URL"]
    assert env["GITHUB_TOKEN"] == "${{ github.token }}"
    script = publish["run"]
    assert "publish --receipt .seam-artifact/receipt.json" in script
    assert "--head-sha" in script
    assert "--artifact-url" in script
    assert "--fail-on-divergence" in script
    assert 'if [ "$FAIL_ON_DIVERGENCE" = "true" ]' in script
    assert "--fail-on-resource-regression" in script
    assert 'if [ "$FAIL_ON_RESOURCE_REGRESSION" = "true" ]' in script
    assert ".seam-venv/bin/seam" in script


def test_publish_template_is_byte_identical_to_workflow_copy():
    workflow = ROOT / ".github" / "workflows" / "seam-publish.yml"
    assert PUBLISH.read_bytes() == workflow.read_bytes()


def _write_artifact(path: Path, members: list[tuple[str, bytes, int]]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = (mode & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)


def _run_download(tmp_path: Path, members: list[tuple[str, bytes, int]]):
    archive = tmp_path / ".seam-artifact.zip"
    _write_artifact(archive, members)
    return _run_script(_download_script(), {}, tmp_path)


def test_publish_download_extracts_only_allowlisted_root_members(tmp_path):
    regular = stat.S_IFREG | 0o644
    proc = _run_download(
        tmp_path,
        [
            ("receipt.json", b'{"schema": "seam/v1"}', regular),
            ("meta.json", b'{"pr_number": 7}', regular),
            ("receipt.md", b"# receipt", regular),
            ("extra.txt", b"ignored", regular),
        ],
    )
    assert proc.returncode == 0, proc.stderr
    destination = tmp_path / ".seam-artifact"
    assert (destination / "receipt.json").read_bytes() == b'{"schema": "seam/v1"}'
    assert (destination / "meta.json").read_bytes() == b'{"pr_number": 7}'
    assert not (destination / "receipt.md").exists()
    assert not (destination / "extra.txt").exists()


def test_publish_download_rejects_zip_bombs_and_lying_headers(tmp_path):
    regular = stat.S_IFREG | 0o644
    proc = _run_download(
        tmp_path,
        [
            ("receipt.json", b"\0" * 2_000_001, regular),
            ("meta.json", b"{}", regular),
        ],
    )
    assert proc.returncode != 0
    assert not (tmp_path / ".seam-artifact" / "receipt.json").exists()

    proc = _run_download(
        tmp_path,
        [
            ("receipt.json", b"{}", regular),
            ("meta.json", b"\0" * 65_537, regular),
        ],
    )
    assert proc.returncode != 0
    assert not (tmp_path / ".seam-artifact" / "meta.json").exists()

    archive = tmp_path / ".seam-artifact.zip"
    _write_artifact(
        archive,
        [
            ("receipt.json", b"\0" * 2_000_001, regular),
            ("meta.json", b"{}", regular),
        ],
    )
    raw = bytearray(archive.read_bytes())
    signature = b"PK\x01\x02"
    index = raw.find(signature)
    assert index != -1
    raw[index + 24:index + 28] = (10).to_bytes(4, "little")
    archive.write_bytes(bytes(raw))
    proc = _run_script(_download_script(), {}, tmp_path)
    assert proc.returncode != 0


def test_publish_download_rejects_symlinks_traversal_and_directories(tmp_path):
    regular = stat.S_IFREG | 0o644
    link = stat.S_IFLNK | 0o777
    proc = _run_download(
        tmp_path,
        [
            ("receipt.json", b"{}", link),
            ("meta.json", b"{}", regular),
        ],
    )
    assert proc.returncode != 0

    proc = _run_download(
        tmp_path,
        [
            ("../evil", b"{}", regular),
            ("receipt.json", b"{}", regular),
            ("meta.json", b"{}", regular),
        ],
    )
    assert proc.returncode != 0
    assert not (tmp_path / "evil").exists()

    proc = _run_download(
        tmp_path,
        [
            ("/abs", b"{}", regular),
            ("receipt.json", b"{}", regular),
            ("meta.json", b"{}", regular),
        ],
    )
    assert proc.returncode != 0

    proc = _run_download(
        tmp_path,
        [
            ("sub/receipt.json", b"{}", regular),
            ("receipt.json", b"{}", regular),
            ("meta.json", b"{}", regular),
        ],
    )
    assert proc.returncode != 0

    proc = _run_download(
        tmp_path,
        [
            ("nested/", b"", stat.S_IFDIR | 0o755),
            ("receipt.json", b"{}", regular),
            ("meta.json", b"{}", regular),
        ],
    )
    assert proc.returncode != 0


def test_publish_download_requires_receipt_and_meta(tmp_path):
    regular = stat.S_IFREG | 0o644
    proc = _run_download(tmp_path, [("receipt.json", b"{}", regular)])
    assert proc.returncode != 0
    proc = _run_download(tmp_path, [("meta.json", b"{}", regular)])
    assert proc.returncode != 0


def test_publish_head_flag_detection_does_not_confuse_expected_flag(tmp_path):
    script = _publish_head_flag_script()
    cases = [
        ("options:\n  --head-sha SHA\n", "--head-sha"),
        ("options:\n  --expected-head-sha SHA\n", "--expected-head-sha"),
        ("options:\n  --expected-head-sha SHA\n  --head-sha SHA\n", "--expected-head-sha"),
        ("options:\n  --unrelated SHA\n", "--head-sha"),
        ("", "--head-sha"),
    ]
    for help_text, expected in cases:
        proc = _run_script(script, {"HELP_TEXT": help_text}, tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == expected, help_text


def test_publish_resolve_rejects_invalid_pr_numbers(tmp_path):
    script = _resolve_script()
    head_sha = "c" * 40
    (tmp_path / ".seam-artifact").mkdir()
    base_env = {
        "REPO": "o/r",
        "GITHUB_TOKEN": "secret-token-value",
        "EVENT_HEAD_SHA": head_sha,
        "EVENT_PR_NUMBER": "",
        "GITHUB_API_URL": "http://127.0.0.1:1",
    }
    for bad in (True, 0, -1, "7"):
        meta = {"pr_number": bad, "base_sha": "a" * 40, "head_sha": head_sha, "repo": "o/r"}
        (tmp_path / ".seam-artifact" / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        out = tmp_path / "out.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(script, {**base_env, "GITHUB_OUTPUT": str(out)}, tmp_path)
        assert proc.returncode != 0, bad
        assert _outputs(out) == {}
    meta = {"pr_number": 7, "base_sha": "a" * 40, "head_sha": head_sha, "repo": "o/r"}
    (tmp_path / ".seam-artifact" / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    for bad_event in ("0", "-1", "abc"):
        out = tmp_path / "out.txt"
        out.write_text("", encoding="utf-8")
        proc = _run_script(
            script,
            {**base_env, "EVENT_PR_NUMBER": bad_event, "GITHUB_OUTPUT": str(out)},
            tmp_path,
        )
        assert proc.returncode != 0, bad_event
        assert _outputs(out) == {}


def test_action_and_workflow_files_have_no_banned_words_or_long_dashes():
    files = [CI, CHECK, PUBLISH, README]
    for path in files:
        text = path.read_text(encoding="utf-8")
        hits = [line for line in text.splitlines() if BANNED.search(line)]
        assert hits == [], f"{path.name}: {hits}"
        assert "\u2014" not in text, path.name
        assert "\u2013" not in text, path.name
