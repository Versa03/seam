"""Tests for seam_diff/publish.py and the `seam publish` / `seam should-run` CLI (CONTRACTS 9, 13.1)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from seam_diff.publish import (
    CHECK_RUN_NAME,
    CommentResult,
    GitHubClient,
    PublishError,
    _count_resource_regressions,
    check_conclusion,
    parse_labels_json,
    publish_receipt,
    should_trigger,
)
from seam_diff.receipt import MARKER, validate_receipt_json

ROOT = Path(__file__).resolve().parents[1]
BANNED = re.compile(r"equivalent|proven|verified|guaranteed", re.IGNORECASE)
HEAD_SHA = "d" * 40
BASE_SHA = "a" * 40
TOKEN = "ghp-test-token-value-0123456789"


# ----------------------------------------------------------------- receipt fixtures


def _result(
    fid: str = "pkg/mod.py::fn",
    status: str = "modified",
    verdict: str | None = None,
    reason: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": fid,
        "path": fid.split("::", 1)[0],
        "old_path": fid.split("::", 1)[0],
        "qualname": fid.split("::", 1)[1],
        "status": status,
        "verdict": verdict,
        "reason": reason,
        "detail": None,
        "inputs_run": 0,
        "inputs_rejected": 0,
        "inconclusive": 0,
        "coverage": None,
        "strategy": None,
        "divergence": None,
        "repro": None,
        "elapsed_s": 0.1,
        "queued_via": None,
        "purity_flags": [],
    }
    entry.update(overrides)
    return entry


def _obs(kind: str, **overrides: Any) -> dict[str, Any]:
    obs: dict[str, Any] = {
        "kind": kind,
        "value_repr": None,
        "exc_type": None,
        "exc_msg": None,
        "mutated_repr": None,
        "io_event": None,
    }
    obs.update(overrides)
    return obs


def _divergence() -> dict[str, Any]:
    return {
        "args_repr": ["'A'"],
        "kwargs_repr": {},
        "args_encoded": None,
        "field": "value",
        "old": _obs("return", value_repr="'a'"),
        "new": _obs("return", value_repr="'b'"),
        "shrunk": True,
    }


def _receipt(*, results: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if results is None:
        results = [_result(verdict="NO_DIVERGENCE_FOUND", inputs_run=500)]
    totals = {
        "divergence": sum(1 for r in results if r["verdict"] == "DIVERGENCE"),
        "no_divergence_found": sum(1 for r in results if r["verdict"] == "NO_DIVERGENCE_FOUND"),
        "unverifiable": sum(1 for r in results if r["verdict"] == "UNVERIFIABLE"),
        "skipped": sum(1 for r in results if r["status"] == "skipped"),
    }
    return {
        "schema": "seam/v1",
        "tool_version": "0.1.0",
        "repo": "owner/name",
        "base_sha": BASE_SHA,
        "head_sha": HEAD_SHA,
        "seed": 1729,
        "config": {
            "max_examples": 500,
            "time_budget_s": 20.0,
            "timeout_s": 2.0,
            "float_tol": None,
            "compare_messages": False,
        },
        "totals": totals,
        "results": results,
        "started_at": "2026-12-16T00:00:00Z",
        "elapsed_s": 1.5,
    }


def _write_receipt(tmp_path: Path, data: dict[str, Any], name: str = "receipt.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _no_div_receipt() -> dict[str, Any]:
    return _receipt()


def _div_receipt() -> dict[str, Any]:
    return _receipt(
        results=[
            _result(
                verdict="DIVERGENCE",
                inputs_run=137,
                divergence=_divergence(),
                repro="seam repro --receipt receipt.json --fn pkg/mod.py::fn",
            )
        ]
    )


def _unverifiable_receipt() -> dict[str, Any]:
    return _receipt(
        results=[_result(verdict="UNVERIFIABLE", reason="io_static", detail="old line 4: calls open()")]
    )


def _skipped_receipt() -> dict[str, Any]:
    return _receipt(results=[_result("pkg/same.py::unchanged", status="skipped", verdict=None)])


def test_fixture_receipts_pass_strict_validation() -> None:
    for data in (_no_div_receipt(), _div_receipt(), _unverifiable_receipt(), _skipped_receipt()):
        validate_receipt_json(json.dumps(data))


# --------------------------------------------------------------- local GitHub mock


class _State:
    def __init__(self) -> None:
        self.comments: list[dict[str, Any]] = []
        self.pages: list[list[dict[str, Any]]] | None = None
        self.full_pages_forever = False
        self.omit_link_header = False
        self.error_on: dict[tuple[str, str], int] = {}
        self.check_runs: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.next_comment_id = 1000
        self.next_check_run_id = 5000
        self.post_author = "github-actions[bot]"

    def writes(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] in ("POST", "PATCH")]


def _make_handler(state: _State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def _read_body(self) -> Any:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return None
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _record(self, body: Any = None) -> None:
            state.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "body": body,
                    "authorization": self.headers.get("Authorization"),
                }
            )

        def _send(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload).encode("utf-8") if payload is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _fail_if_requested(self, path: str) -> bool:
            code = state.error_on.get((self.command, path))
            if code is not None:
                self._send(code, {"message": "mock failure"})
                return True
            return False

        def do_GET(self) -> None:
            self._record()
            split = self.path.split("?", 1)
            path = split[0]
            query: dict[str, list[str]] = {}
            if len(split) == 2:
                for part in split[1].split("&"):
                    if "=" in part:
                        key, value = part.split("=", 1)
                        query.setdefault(key, []).append(value)
            if self._fail_if_requested(path):
                return
            match = re.fullmatch(r"/repos/([^/]+/[^/]+)/issues/(\d+)/comments", path)
            if match:
                pr = int(match.group(2))
                page = int(query.get("page", ["1"])[0])
                per_page = int(query.get("per_page", ["100"])[0])
                headers: dict[str, str] = {}
                if state.full_pages_forever:
                    items = [
                        {"id": 900000 + page * 100 + i, "body": "noise", "user": {"login": "someone"}}
                        for i in range(per_page)
                    ]
                    next_page = page + 1
                elif state.pages is not None:
                    items = state.pages[page - 1] if 1 <= page <= len(state.pages) else []
                    next_page = page + 1 if page < len(state.pages) else None
                else:
                    listing = [c for c in state.comments if c["pr"] == pr]
                    start = (page - 1) * per_page
                    items = listing[start : start + per_page]
                    next_page = page + 1 if start + per_page < len(listing) else None
                if next_page is not None and not state.omit_link_header:
                    headers["Link"] = (
                        f'<http://127.0.0.1/repos/o/issues/comments?per_page={per_page}&page={next_page}>; rel="next"'
                    )
                self._send(200, [c["public"] if isinstance(c, dict) and "public" in c else c for c in items], headers)
                return
            self._send(404, {"message": "Not Found"})

        def do_POST(self) -> None:
            body = self._read_body()
            self._record(body)
            path = self.path.split("?", 1)[0]
            if self._fail_if_requested(path):
                return
            match = re.fullmatch(r"/repos/([^/]+/[^/]+)/issues/(\d+)/comments", path)
            if match:
                comment_id = state.next_comment_id
                state.next_comment_id += 1
                public = {
                    "id": comment_id,
                    "body": body["body"],
                    "user": {"login": state.post_author},
                    "html_url": (
                        f"https://github.com/{match.group(1)}/issues/{match.group(2)}#issuecomment-{comment_id}"
                    ),
                }
                state.comments.append({"pr": int(match.group(2)), "public": public})
                self._send(201, public)
                return
            match = re.fullmatch(r"/repos/([^/]+/[^/]+)/check-runs", path)
            if match:
                check_run_id = state.next_check_run_id
                state.next_check_run_id += 1
                state.check_runs.append({"id": check_run_id, "payload": body})
                self._send(
                    201,
                    {
                        "id": check_run_id,
                        "html_url": f"https://github.com/{match.group(1)}/runs/{check_run_id}",
                        "conclusion": (body or {}).get("conclusion"),
                    },
                )
                return
            self._send(404, {"message": "Not Found"})

        def do_PATCH(self) -> None:
            body = self._read_body()
            self._record(body)
            path = self.path.split("?", 1)[0]
            if self._fail_if_requested(path):
                return
            match = re.fullmatch(r"/repos/([^/]+/[^/]+)/issues/comments/(\d+)", path)
            if match:
                comment_id = int(match.group(2))
                for comment in state.comments:
                    if comment["public"]["id"] == comment_id:
                        comment["public"]["body"] = body["body"]
                        self._send(200, comment["public"])
                        return
                for page in state.pages or []:
                    for public in page:
                        item = public["public"] if "public" in public else public
                        if item["id"] == comment_id:
                            item["body"] = body["body"]
                            self._send(200, item)
                            return
                self._send(404, {"message": "Not Found"})
                return
            self._send(404, {"message": "Not Found"})

    return Handler


class _GitHubServer:
    def __init__(self, state: _State) -> None:
        self.state = state
        self.server = HTTPServer(("127.0.0.1", 0), _make_handler(state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> str:
        self.thread.start()
        return self.url()

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _client(api_url: str, token: str = TOKEN) -> GitHubClient:
    return GitHubClient(token, api_url=api_url, timeout_s=5.0)


def _comment(cid: int, body: str, login: str, pr: int = 7) -> dict[str, Any]:
    return {
        "pr": pr,
        "public": {
            "id": cid,
            "body": body,
            "user": {"login": login},
            "html_url": f"https://github.com/x#issuecomment-{cid}",
        },
    }


# ----------------------------------------------------------------- should_trigger


@pytest.mark.parametrize(
    "title,labels,always,expected",
    [
        ("fix: unrelated", [], True, True),
        ("fix: unrelated", ["bug"], True, True),
        ("fix: unrelated", ["refactor"], False, True),
        ("fix: unrelated", ["Refactor"], False, True),
        ("fix: unrelated", ["  refactor  "], False, True),
        ("fix: unrelated", ["REFACTOR"], False, True),
        ("fix: unrelated", ["refactoring"], False, False),
        ("fix: unrelated", ["refactor-ish"], False, False),
        ("fix: unrelated", ["bug", "chore", "  REFACTOR "], False, True),
        ("refactor: simplify parser", [], False, True),
        ("  Refactor: leading space", [], False, True),
        ("chore(refactor): tidy helper", [], False, True),
        ("Chore(Refactor) tidy helper", [], False, True),
        ("chore(refactor) no colon", [], False, True),
        ("fix: unrelated", [], False, False),
        ("refactor", [], False, False),
        ("refactorings: many", [], False, False),
        ("revert: refactor: nested", [], False, False),
        ("prefix refactor: not a prefix", [], False, False),
        ("chore(refactoring): similar", [], False, False),
    ],
)
def test_should_trigger_combinations(title, labels, always, expected):
    triggered, reason = should_trigger(title=title, labels=labels, always=always)
    assert triggered is expected
    assert isinstance(reason, str) and reason


def test_should_trigger_reasons_mention_the_match():
    assert "always" in should_trigger(title="fix: x", labels=[], always=True)[1]
    assert "label" in should_trigger(title="fix: x", labels=["refactor"], always=False)[1]
    assert "refactor:" in should_trigger(title="refactor: x", labels=[], always=False)[1]
    assert "chore(refactor)" in should_trigger(title="chore(refactor) x", labels=[], always=False)[1]
    assert "not a refactor" in should_trigger(title="fix: x", labels=[], always=False)[1]


def test_should_trigger_ignores_non_string_labels():
    triggered, _ = should_trigger(title="fix: x", labels=[None, 3, "refactor"], always=False)
    assert triggered is True
    triggered, _ = should_trigger(title="fix: x", labels=[None, 3], always=False)
    assert triggered is False


@pytest.mark.parametrize(
    "text,labels",
    [
        ('["bug", "refactor"]', ["bug", "refactor"]),
        ('[{"name": "refactor"}, {"name": "bug"}]', ["refactor", "bug"]),
        ('["a", {"name": "b"}]', ["a", "b"]),
        ("[]", []),
        ("[ ]", []),
    ],
)
def test_parse_labels_json_accepts_strings_and_objects(text, labels):
    assert parse_labels_json(text) == labels


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "",
        "null",
        "{}",
        '"refactor"',
        "[1]",
        '[{"color": "red"}]',
        "[[",
        '["ok", 42]',
        '[{"name": 7}]',
    ],
)
def test_parse_labels_json_rejects_malformed_input(text):
    with pytest.raises(PublishError):
        parse_labels_json(text)


# ---------------------------------------------------------------- check_conclusion


@pytest.mark.parametrize(
    "totals,fail,conclusion,title",
    [
        ({"divergence": 1}, False, "neutral", "1 divergence found"),
        ({"divergence": 1}, True, "failure", "1 divergence found"),
        ({"divergence": 3}, False, "neutral", "3 divergences found"),
        ({"divergence": 3}, True, "failure", "3 divergences found"),
        ({"no_divergence_found": 2}, False, "success", "No divergence found (2 checked)"),
        ({"no_divergence_found": 2}, True, "success", "No divergence found (2 checked)"),
        ({"no_divergence_found": 1, "unverifiable": 1}, False, "success", "No divergence found (1 checked, 1 unverifiable)"),
        ({"no_divergence_found": 2, "unverifiable": 4}, False, "success", "No divergence found (2 checked, 4 unverifiable)"),
        ({"unverifiable": 1}, False, "neutral", "All 1 changed function unverifiable"),
        ({"unverifiable": 3}, False, "neutral", "All 3 changed functions unverifiable"),
        ({}, False, "neutral", "No behavior changes to check"),
        ({"skipped": 5}, False, "neutral", "No behavior changes to check"),
    ],
)
def test_check_conclusion_branches(totals, fail, conclusion, title):
    got_conclusion, got_title = check_conclusion({"totals": totals}, fail_on_divergence=fail)
    assert got_conclusion == conclusion
    assert got_title == title
    assert not BANNED.search(got_title)


def test_check_conclusion_divergence_wins_over_other_totals():
    conclusion, title = check_conclusion(
        {"totals": {"divergence": 2, "no_divergence_found": 3, "unverifiable": 1}},
        fail_on_divergence=True,
    )
    assert conclusion == "failure"
    assert title == "2 divergences found"


@pytest.mark.parametrize(
    "totals",
    [
        {"divergence": -1},
        {"divergence": True},
        {"divergence": "1"},
        {"divergence": 1.0},
        {"no_divergence_found": -3},
        {"unverifiable": None},
    ],
)
def test_check_conclusion_rejects_bad_totals(totals):
    with pytest.raises(PublishError):
        check_conclusion({"totals": totals})


def test_check_conclusion_rejects_missing_totals():
    with pytest.raises(PublishError):
        check_conclusion({})
    with pytest.raises(PublishError):
        check_conclusion(None)  # type: ignore[arg-type]


def test_check_conclusion_titles_from_real_receipts_have_no_banned_words():
    for data in (_no_div_receipt(), _div_receipt(), _unverifiable_receipt(), _skipped_receipt()):
        for fail in (False, True):
            _, title = check_conclusion(data, fail_on_divergence=fail)
            assert not BANNED.search(title), title


def _resources(
    *,
    mem: bool = False,
    cpu: bool = False,
    opcode: bool = False,
    scaling: bool = False,
    mem_ratio: float = 4.0,
    cpu_ratio: float = 6.0,
) -> dict[str, Any]:
    return {
        "samples_profiled": 3,
        "old_peak_mem_bytes": 100_000,
        "new_peak_mem_bytes": 400_000,
        "mem_ratio": mem_ratio,
        "mem_regression": mem,
        "old_cpu_median_us": 100.0,
        "new_cpu_median_us": 600.0,
        "cpu_ratio": cpu_ratio,
        "cpu_regression": cpu,
        "opcode_regression": opcode,
        "scaling": {
            "param": "items",
            "sizes": [64, 256, 1024],
            "points": [],
            "old_cpu_growth": 1.1,
            "new_cpu_growth": 4.8,
            "old_mem_growth": 1.0,
            "new_mem_growth": 1.0,
            "scaling_regression": scaling,
        },
    }


def _regression_receipt(specs: list[dict[str, Any]]) -> dict[str, Any]:
    results = [
        _result(
            f"pkg/mod.py::fn{index}",
            verdict="NO_DIVERGENCE_FOUND",
            inputs_run=200,
            resources=spec,
        )
        for index, spec in enumerate(specs)
    ]
    return _receipt(results=results)


def test_check_conclusion_without_resource_regressions_is_unchanged():
    receipt = _regression_receipt([_resources()])
    for fail in (False, True):
        conclusion, title = check_conclusion(receipt, fail_on_resource_regression=fail)
        assert conclusion == "success"
        assert title == "No divergence found (1 checked)"
    receipt["results"][0]["resources"] = None
    assert check_conclusion(receipt, fail_on_resource_regression=True) == (
        "success",
        "No divergence found (1 checked)",
    )


@pytest.mark.parametrize(
    "spec",
    [
        {"mem": True},
        {"cpu": True},
        {"scaling": True},
    ],
)
def test_check_conclusion_with_one_resource_regression(spec):
    receipt = _regression_receipt([_resources(**spec)])
    advisory = check_conclusion(receipt)
    assert advisory == ("neutral", "No divergence found (1 checked; 1 resource regression)")
    failing = check_conclusion(receipt, fail_on_resource_regression=True)
    assert failing == ("failure", "No divergence found; 1 resource regression")
    assert check_conclusion(receipt, fail_on_divergence=True) == advisory
    assert not BANNED.search(advisory[1])
    assert not BANNED.search(failing[1])


def test_check_conclusion_counts_multiple_resource_regressions_and_ignores_malformed_entries():
    receipt = _regression_receipt([_resources(mem=True), _resources(cpu=True), _resources()])
    receipt["results"].extend(
        [
            "not-a-dict",
            _result(
                "pkg/mod.py::bad1",
                verdict="NO_DIVERGENCE_FOUND",
                resources={"mem_regression": "true"},
            ),
            _result(
                "pkg/mod.py::bad2",
                verdict="NO_DIVERGENCE_FOUND",
                resources={"scaling": {"scaling_regression": 1}},
            ),
            _result(
                "pkg/mod.py::bad3",
                verdict="NO_DIVERGENCE_FOUND",
                resources=[{"mem_regression": True}],
            ),
            _result("pkg/mod.py::none", verdict="NO_DIVERGENCE_FOUND", resources=None),
        ]
    )
    assert check_conclusion(receipt) == (
        "neutral",
        "No divergence found (3 checked; 2 resource regressions)",
    )
    assert check_conclusion(receipt, fail_on_resource_regression=True) == (
        "failure",
        "No divergence found; 2 resource regressions",
    )


def test_count_resource_regressions_counts_only_true_opcode_regression():
    receipt = _regression_receipt(
        [
            _resources(opcode=True),
            _resources(opcode=False),
            _resources(),
        ]
    )
    receipt["results"].extend(
        [
            _result(
                "pkg/mod.py::bad1",
                verdict="NO_DIVERGENCE_FOUND",
                resources={**_resources(), "opcode_regression": 1},
            ),
            _result(
                "pkg/mod.py::bad2",
                verdict="NO_DIVERGENCE_FOUND",
                resources={**_resources(), "opcode_regression": "true"},
            ),
            _result(
                "pkg/mod.py::bad3",
                verdict="NO_DIVERGENCE_FOUND",
                resources={**_resources(), "opcode_regression": None},
            ),
        ]
    )
    assert _count_resource_regressions(receipt) == 1


def test_check_conclusion_with_opcode_regression_only():
    receipt = _regression_receipt([_resources(opcode=True)])
    assert check_conclusion(receipt) == (
        "neutral",
        "No divergence found (1 checked; 1 resource regression)",
    )
    assert check_conclusion(receipt, fail_on_resource_regression=True) == (
        "failure",
        "No divergence found; 1 resource regression",
    )
    assert check_conclusion(receipt, fail_on_divergence=True) == (
        "neutral",
        "No divergence found (1 checked; 1 resource regression)",
    )
    assert not BANNED.search(check_conclusion(receipt)[1])
    assert not BANNED.search(check_conclusion(receipt, fail_on_resource_regression=True)[1])


def test_check_conclusion_ignores_non_bool_opcode_regression():
    receipt = _regression_receipt(
        [
            _result(
                "pkg/mod.py::one",
                verdict="NO_DIVERGENCE_FOUND",
                inputs_run=100,
                resources={**_resources(), "opcode_regression": 1},
            ),
            _result(
                "pkg/mod.py::two",
                verdict="NO_DIVERGENCE_FOUND",
                inputs_run=100,
                resources={**_resources(), "opcode_regression": "true"},
            ),
        ]
    )
    assert _count_resource_regressions(receipt) == 0
    assert check_conclusion(receipt, fail_on_resource_regression=True) == (
        "success",
        "No divergence found (2 checked)",
    )


def test_check_conclusion_divergence_wins_over_resource_regressions():
    receipt = _receipt(
        results=[
            _result(verdict="DIVERGENCE", inputs_run=10, divergence=_divergence()),
            _result(
                "pkg/mod.py::clean",
                verdict="NO_DIVERGENCE_FOUND",
                inputs_run=100,
                resources=_resources(mem=True),
            ),
        ]
    )
    assert check_conclusion(receipt) == ("neutral", "1 divergence found")
    assert check_conclusion(receipt, fail_on_divergence=True) == ("failure", "1 divergence found")
    assert check_conclusion(receipt, fail_on_resource_regression=True) == (
        "neutral",
        "1 divergence found",
    )
    assert check_conclusion(
        receipt, fail_on_divergence=True, fail_on_resource_regression=True
    ) == ("failure", "1 divergence found")


# ------------------------------------------------------------- argument validation


@pytest.mark.parametrize("repo", ["owner/name", "Owner/Name-123.js", "a.b-c/d_e", "o/n"])
def test_validate_repo_accepts_valid_repos(repo):
    from seam_diff.publish import _validate_repo

    assert _validate_repo(repo) == repo


@pytest.mark.parametrize(
    "repo",
    ["owner", "owner/name/extra", "own er/name", "owner/../name", "../seam", "./name", "", None, 7, "owner/na me"],
)
def test_validate_repo_rejects_invalid_repos(repo):
    from seam_diff.publish import _validate_repo

    with pytest.raises(PublishError):
        _validate_repo(repo)


@pytest.mark.parametrize("pr", [1, 7, 12345])
def test_validate_pr_number_accepts_positive_ints(pr):
    from seam_diff.publish import _validate_pr_number

    assert _validate_pr_number(pr) == pr


@pytest.mark.parametrize("pr", [0, -1, True, False, "7", 1.0, None])
def test_validate_pr_number_rejects_invalid_values(pr):
    from seam_diff.publish import _validate_pr_number

    with pytest.raises(PublishError):
        _validate_pr_number(pr)


def test_validate_sha_rules():
    from seam_diff.publish import _validate_sha

    assert _validate_sha(HEAD_SHA, "head_sha") == HEAD_SHA
    assert _validate_sha("abc1234", "head_sha") == "abc1234"
    for bad in ("", "xyz", "123456", "g" * 40, "d" * 65, None, 123, "d" * 40 + "\n"):
        with pytest.raises(PublishError):
            _validate_sha(bad, "head_sha")


def test_github_client_api_url_rules():
    from seam_diff.publish import _validate_api_url

    assert _validate_api_url("https://api.github.com") == "https://api.github.com"
    assert _validate_api_url("https://api.github.com/") == "https://api.github.com"
    assert _validate_api_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert _validate_api_url("http://localhost:9") == "http://localhost:9"
    for bad in (
        "http://example.com",
        "ftp://api.github.com",
        "https://api.github.com\nx",
        "https ://api.github.com",
        "https://user:pass@api.github.com",
        "https://api.github.com/?x=1",
        "https://api.github.com/#frag",
        "",
        None,
    ):
        with pytest.raises(PublishError):
            _validate_api_url(bad)


@pytest.mark.parametrize("token", [None, "", "   ", "tok en", "tok\ten", "tok\nen"])
def test_github_client_rejects_bad_tokens(token):
    with pytest.raises(PublishError):
        GitHubClient(token)  # type: ignore[arg-type]


def test_github_client_repr_and_errors_never_expose_the_token():
    client = GitHubClient(TOKEN, api_url="http://127.0.0.1:1")
    assert TOKEN not in repr(client)
    assert TOKEN not in str(client)
    with pytest.raises(PublishError) as exc_info:
        client._request("GET", "/repos/owner/name/issues/7/comments")
    assert TOKEN not in str(exc_info.value)
    assert TOKEN not in exc_info.value.args[0]


# ------------------------------------------------------------------- sticky comment


def test_publish_creates_then_updates_the_same_sticky_comment(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        first = publish_receipt(
            receipt,
            repo="owner/name",
            pr_number=7,
            token=TOKEN,
            expected_head_sha=HEAD_SHA,
            artifact_url="https://example.com/a/receipt",
            api_url=url,
        )
        assert first.comment == CommentResult(
            action="created",
            comment_id=1000,
            url="https://github.com/owner/name/issues/7#issuecomment-1000",
        )
        assert first.conclusion == "success"
        assert first.title == "No divergence found (1 checked)"
        assert first.markdown_chars > 0
        assert first.check_run is not None
        assert first.check_run.conclusion == "success"
        assert first.check_run.title == first.title
        assert first.check_run.check_run_id == 5000
        assert first.check_run.url is not None

        second = publish_receipt(
            _write_receipt(tmp_path, _unverifiable_receipt(), name="receipt2.json"),
            repo="owner/name",
            pr_number=7,
            token=TOKEN,
            expected_head_sha=HEAD_SHA,
            api_url=url,
        )
        assert second.comment == CommentResult(
            action="updated",
            comment_id=1000,
            url="https://github.com/owner/name/issues/7#issuecomment-1000",
        )
        assert second.conclusion == "neutral"
        assert second.title == "All 1 changed function unverifiable"
        assert second.check_run is not None
        assert second.check_run.conclusion == "neutral"

    comment_posts = [r for r in state.requests if r["method"] == "POST" and "/comments" in r["path"]]
    comment_patches = [r for r in state.requests if r["method"] == "PATCH"]
    assert len(comment_posts) == 1
    assert len(comment_patches) == 1
    assert comment_posts[0]["path"] == "/repos/owner/name/issues/7/comments"
    assert comment_patches[0]["path"] == "/repos/owner/name/issues/comments/1000"
    assert comment_posts[0]["body"]["body"].lstrip().startswith(MARKER)
    assert comment_patches[0]["body"]["body"].lstrip().startswith(MARKER)
    assert "io_static" not in comment_posts[0]["body"]["body"]
    assert "io_static" in comment_patches[0]["body"]["body"]
    assert comment_patches[0]["body"]["body"] != comment_posts[0]["body"]["body"]
    for request in state.requests:
        assert request["authorization"] == f"Bearer {TOKEN}"


def test_publish_check_run_payload_is_exact(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(
            receipt,
            repo="owner/name",
            pr_number=7,
            token=TOKEN,
            api_url=url,
            artifact_url="https://example.com/artifact/1",
        )
    assert result.check_run is not None
    payload = state.check_runs[0]["payload"]
    assert payload["name"] == CHECK_RUN_NAME
    assert payload["head_sha"] == HEAD_SHA
    assert payload["status"] == "completed"
    assert payload["conclusion"] == "success"
    assert payload["output"]["title"] == "No divergence found (1 checked)"
    summary = payload["output"]["summary"]
    assert summary.lstrip().startswith(MARKER)
    assert "[receipt.json](https://example.com/artifact/1)" in summary
    assert "details_url" not in payload
    assert len(summary) == result.markdown_chars


def test_publish_fail_on_divergence_controls_check_conclusion(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _div_receipt())
    with _GitHubServer(state) as url:
        neutral = publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
        failing = publish_receipt(
            receipt,
            repo="owner/name",
            pr_number=7,
            token=TOKEN,
            api_url=url,
            fail_on_divergence=True,
        )
    assert neutral.conclusion == "neutral"
    assert neutral.title == "1 divergence found"
    assert neutral.check_run is not None and neutral.check_run.conclusion == "neutral"
    assert failing.conclusion == "failure"
    assert failing.title == "1 divergence found"
    assert failing.check_run is not None and failing.check_run.conclusion == "failure"
    conclusions = [entry["payload"]["conclusion"] for entry in state.check_runs]
    assert conclusions == ["neutral", "failure"]


def test_publish_without_check_run_only_comments(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(
            receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url, create_check=False
        )
    assert result.comment is not None and result.comment.action == "created"
    assert result.check_run is None
    assert state.check_runs == []
    assert not any(r["method"] == "POST" and "check-runs" in r["path"] for r in state.requests)


def test_create_check_run_truncates_summary_and_accepts_details_url():
    state = _State()
    summary = "s" * 70_000
    with _GitHubServer(state) as url:
        client = _client(url)
        result = client.create_check_run(
            "owner/name",
            HEAD_SHA,
            "neutral",
            "t",
            summary,
            details_url="https://example.com/details",
        )
    assert result.conclusion == "neutral"
    payload = state.check_runs[0]["payload"]
    assert payload["output"]["summary"] == "s" * 60_000
    assert payload["details_url"] == "https://example.com/details"
    assert payload["output"]["title"] == "t"
    assert payload["head_sha"] == HEAD_SHA


def test_create_check_run_rejects_bad_input_without_requests():
    state = _State()
    with _GitHubServer(state) as url:
        client = _client(url)
        for conclusion in ("boom", "", None, 3):
            with pytest.raises(PublishError):
                client.create_check_run("owner/name", HEAD_SHA, conclusion, "t", "s")  # type: ignore[arg-type]
        for sha in ("", "xyz", "123456", "g" * 40, None, "d" * 65):
            with pytest.raises(PublishError):
                client.create_check_run("owner/name", sha, "success", "t", "s")  # type: ignore[arg-type]
        for details in ("http://example.com/d", "https://ex ample.com", "", "https://user:pw@example.com"):
            with pytest.raises(PublishError):
                client.create_check_run("owner/name", HEAD_SHA, "success", "t", "s", details_url=details)  # type: ignore[arg-type]
        for title in ("", None, 3):
            with pytest.raises(PublishError):
                client.create_check_run("owner/name", HEAD_SHA, "success", title, "s")  # type: ignore[arg-type]
        with pytest.raises(PublishError):
            client.create_check_run("owner", HEAD_SHA, "success", "t", "s")
    assert state.requests == []


def test_upsert_rejects_bad_repo_pr_and_body_without_requests():
    state = _State()
    with _GitHubServer(state) as url:
        client = _client(url)
        with pytest.raises(PublishError):
            client.upsert_sticky_comment("owner", 7, "body")
        with pytest.raises(PublishError):
            client.upsert_sticky_comment("owner/name", 0, "body")
        with pytest.raises(PublishError):
            client.upsert_sticky_comment("owner/name", True, "body")  # type: ignore[arg-type]
        with pytest.raises(PublishError):
            client.upsert_sticky_comment("owner/name", 7, "")  # type: ignore[arg-type]
        with pytest.raises(PublishError):
            client.upsert_sticky_comment("owner/name", 7, "x" * 65_537)
    assert state.requests == []


def test_sticky_comment_prefers_earliest_bot_comment_across_pages(tmp_path):
    state = _State()
    state.comments = [
        _comment(101, "plain review comment", "reviewer"),
        _comment(102, f"quoted:\n<!-- someone else wrote -->\n{MARKER} hijack attempt mid body", "reviewer"),
        _comment(103, f"{MARKER}\nearlier marker from a human", "reviewer"),
        *[_comment(200 + i, "noise", "reviewer") for i in range(95)],
        _comment(301, f"{MARKER}\nbot receipt from an earlier run", "github-actions[bot]"),
        _comment(302, f"  \n{MARKER}\nbot receipt with leading whitespace", "github-actions[bot]"),
        _comment(303, f"noise\n{MARKER} mid-body only", "github-actions[bot]"),
    ]
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert result.comment is not None
    assert result.comment.action == "updated"
    assert result.comment.comment_id == 301
    get_paths = [r["path"] for r in state.requests if r["method"] == "GET"]
    assert get_paths[0].startswith("/repos/owner/name/issues/7/comments?per_page=100&page=1")
    assert any("page=2" in p for p in get_paths)
    assert not any(r["method"] == "POST" and "/comments" in r["path"] for r in state.requests)
    patched = [r for r in state.requests if r["method"] == "PATCH"]
    assert len(patched) == 1
    assert patched[0]["path"] == "/repos/owner/name/issues/comments/301"


def test_sticky_comment_falls_back_to_earliest_human_marker(tmp_path):
    state = _State()
    state.comments = [
        _comment(501, "plain", "reviewer"),
        _comment(502, f"{MARKER}\nfirst human marker", "reviewer"),
        _comment(503, f"{MARKER}\nsecond human marker", "someone-else"),
    ]
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert result.comment is not None
    assert result.comment.action == "updated"
    assert result.comment.comment_id == 502
    assert not any(r["method"] == "POST" and "/comments" in r["path"] for r in state.requests)


def test_sticky_comment_ignores_mid_body_marker_hijacks_and_creates(tmp_path):
    state = _State()
    state.comments = [
        _comment(601, "looks like a receipt but only inside:\n" + MARKER + "\nquoted body", "reviewer"),
        _comment(602, f"start is plain\n{MARKER} not at the start", "github-actions[bot]"),
        _comment(603, f"<!-- seam:v0 -->\nwrong marker version", "github-actions[bot]"),
    ]
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert result.comment is not None
    assert result.comment.action == "created"
    assert not any(r["method"] == "PATCH" for r in state.requests)
    posts = [r for r in state.requests if r["method"] == "POST" and "/comments" in r["path"]]
    assert len(posts) == 1


def test_sticky_comment_follows_link_header_even_on_short_pages(tmp_path):
    state = _State()
    state.pages = [
        [_comment(701, "noise", "reviewer")["public"], _comment(702, f"{MARKER}\npage one marker", "reviewer")["public"]],
        [_comment(703, "noise", "reviewer")["public"]],
    ]
    with _GitHubServer(state) as url:
        client = _client(url)
        result = client.upsert_sticky_comment("owner/name", 7, f"{MARKER}\nfresh body")
    assert result.action == "updated"
    assert result.comment_id == 702
    get_paths = [r["path"] for r in state.requests if r["method"] == "GET"]
    assert len(get_paths) == 2
    assert "page=2" in get_paths[1]


def test_sticky_comment_continues_on_full_page_without_link_header(tmp_path):
    state = _State()
    state.omit_link_header = True
    state.pages = [
        [{"id": 800 + i, "body": "noise", "user": {"login": "reviewer"}} for i in range(100)],
        [_comment(901, f"{MARKER}\npage two marker", "reviewer")["public"]],
    ]
    with _GitHubServer(state) as url:
        client = _client(url)
        result = client.upsert_sticky_comment("owner/name", 7, f"{MARKER}\nfresh body")
    assert result.action == "updated"
    assert result.comment_id == 901
    get_paths = [r["path"] for r in state.requests if r["method"] == "GET"]
    assert len(get_paths) == 2


def test_sticky_comment_stops_at_twenty_pages(tmp_path):
    state = _State()
    state.full_pages_forever = True
    with _GitHubServer(state) as url:
        client = _client(url)
        result = client.upsert_sticky_comment("owner/name", 7, f"{MARKER}\nfresh body")
    assert result.action == "created"
    gets = [r for r in state.requests if r["method"] == "GET"]
    assert len(gets) == 20
    assert all(r["method"] != "PATCH" for r in state.requests)
    posts = [r for r in state.requests if r["method"] == "POST" and "/comments" in r["path"]]
    assert len(posts) == 1


def test_local_token_author_comments_are_preferred_for_local_runs(tmp_path):
    """A comment left by a personal token (like local dry runs) still gets updated."""
    state = _State()
    state.post_author = "local-runner"
    state.comments = [_comment(750, f"{MARKER}\nfrom a local run", "local-runner")]
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert result.comment is not None
    assert result.comment.action == "updated"
    assert result.comment.comment_id == 750


# ------------------------------------------------------------- tampering rejection


def test_publish_rejects_tampered_receipts_without_api_writes(tmp_path):
    state = _State()
    cases: list[dict[str, Any]] = []

    bad_schema = _no_div_receipt()
    bad_schema["schema"] = "seam/v9"
    cases.append(bad_schema)

    spoofed = _div_receipt()
    spoofed["totals"]["divergence"] = 0
    cases.append(spoofed)

    bad_json = "{not json"
    (tmp_path / "notjson.json").write_text(bad_json, encoding="utf-8")

    missing_key = _no_div_receipt()
    del missing_key["results"][0]["verdict"]
    cases.append(missing_key)

    nan_text = json.dumps(_no_div_receipt()).replace('"elapsed_s": 1.5', '"elapsed_s": NaN')
    (tmp_path / "nan.json").write_text(nan_text, encoding="utf-8")

    with _GitHubServer(state) as url:
        for index, data in enumerate(cases):
            receipt = _write_receipt(tmp_path, data, name=f"bad{index}.json")
            with pytest.raises(PublishError):
                publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
        for name in ("notjson.json", "nan.json"):
            with pytest.raises(PublishError):
                publish_receipt(tmp_path / name, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
        with pytest.raises(PublishError):
            publish_receipt(tmp_path / "missing.json", repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert state.requests == []


def test_publish_rejects_oversized_receipt_without_api_calls(tmp_path):
    state = _State()
    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b" " * (2_000_000 + 1))
    with _GitHubServer(state) as url:
        with pytest.raises(PublishError):
            publish_receipt(oversized, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert state.requests == []


@pytest.mark.parametrize("sha", ["e" * 40, "abc1234", "D" * 7, ""])
def test_publish_rejects_head_sha_mismatch_without_api_calls(tmp_path, sha):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        with pytest.raises(PublishError):
            publish_receipt(
                receipt, repo="owner/name", pr_number=7, token=TOKEN, expected_head_sha=sha, api_url=url
            )
    assert state.requests == []


def test_publish_head_sha_match_is_case_insensitive(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(
            receipt,
            repo="owner/name",
            pr_number=7,
            token=TOKEN,
            expected_head_sha=HEAD_SHA.upper(),
            api_url=url,
        )
    assert result.comment is not None
    assert result.comment.action == "created"


def test_publish_head_sha_short_form_still_required_to_match(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        with pytest.raises(PublishError):
            publish_receipt(
                receipt, repo="owner/name", pr_number=7, token=TOKEN, expected_head_sha="e" * 7, api_url=url
            )
    assert state.requests == []


@pytest.mark.parametrize(
    "artifact_url",
    [
        "http://example.com/a",
        "https://example.com/a b",
        "https://example.com/a(b)",
        "https://example.com/a[b]",
        "https://example.com/<a>",
        "https://example.com/a`b",
        "javascript:alert(1)",
        "",
    ],
)
def test_publish_rejects_invalid_artifact_url_without_api_calls(tmp_path, artifact_url):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        with pytest.raises(PublishError):
            publish_receipt(
                receipt,
                repo="owner/name",
                pr_number=7,
                token=TOKEN,
                artifact_url=artifact_url,
                api_url=url,
            )
    assert state.requests == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"repo": "owner", "pr_number": 7},
        {"repo": "owner/../name", "pr_number": 7},
        {"repo": "owner/name", "pr_number": 0},
        {"repo": "owner/name", "pr_number": -3},
        {"repo": "owner/name", "pr_number": True},
        {"repo": "owner/name", "pr_number": "7"},
    ],
)
def test_publish_rejects_bad_arguments_before_any_request(tmp_path, kwargs):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        with pytest.raises(PublishError):
            publish_receipt(receipt, token=TOKEN, api_url=url, **kwargs)
    assert state.requests == []


def test_publish_requires_a_token_when_not_dry(tmp_path):
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    for token in (None, "", "   "):
        with pytest.raises(PublishError):
            publish_receipt(receipt, repo="owner/name", pr_number=7, token=token)


def test_publish_rejects_bad_api_url_when_not_dry(tmp_path):
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with pytest.raises(PublishError):
        publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url="http://example.com")


# ------------------------------------------------------------------------ dry run


def test_publish_dry_run_needs_no_token_and_makes_no_calls(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        result = publish_receipt(
            receipt, repo="owner/name", pr_number=7, token=None, dry_run=True, api_url=url
        )
    assert result.comment is None
    assert result.check_run is None
    assert result.conclusion == "success"
    assert result.title == "No divergence found (1 checked)"
    assert result.markdown_chars > 0
    assert state.requests == []


def test_publish_dry_run_still_validates_strictly(tmp_path):
    receipt = _write_receipt(tmp_path, _div_receipt())
    with pytest.raises(PublishError):
        publish_receipt(
            receipt,
            repo="owner/name",
            pr_number=7,
            token=None,
            dry_run=True,
            expected_head_sha="e" * 40,
        )
    spoofed = _div_receipt()
    spoofed["totals"]["divergence"] = 0
    bad = _write_receipt(tmp_path, spoofed, name="spoofed.json")
    with pytest.raises(PublishError):
        publish_receipt(bad, repo="owner/name", pr_number=7, token=None, dry_run=True)
    with pytest.raises(PublishError):
        publish_receipt(
            receipt, repo="owner/name", pr_number=7, token=None, dry_run=True, artifact_url="http://x/y"
        )


def test_publish_dry_run_conclusion_varies_with_fail_on_divergence(tmp_path):
    receipt = _write_receipt(tmp_path, _div_receipt())
    neutral = publish_receipt(
        receipt, repo="owner/name", pr_number=7, token=None, dry_run=True
    )
    failing = publish_receipt(
        receipt, repo="owner/name", pr_number=7, token=None, dry_run=True, fail_on_divergence=True
    )
    assert neutral.conclusion == "neutral"
    assert failing.conclusion == "failure"
    assert neutral.title == failing.title == "1 divergence found"


def test_publish_dry_run_forwards_fail_on_resource_regression(tmp_path, monkeypatch):
    import seam_diff.publish as publish_module

    seen: list[dict[str, bool]] = []
    real_check = publish_module.check_conclusion

    def spy(data, **kwargs):
        seen.append(kwargs)
        return real_check(data, **kwargs)

    monkeypatch.setattr(publish_module, "check_conclusion", spy)
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    neutral = publish_receipt(receipt, repo="owner/name", pr_number=7, token=None, dry_run=True)
    failing = publish_receipt(
        receipt,
        repo="owner/name",
        pr_number=7,
        token=None,
        dry_run=True,
        fail_on_resource_regression=True,
    )
    assert seen == [
        {"fail_on_divergence": False, "fail_on_resource_regression": False},
        {"fail_on_divergence": False, "fail_on_resource_regression": True},
    ]
    assert neutral.conclusion == "success"
    assert failing.conclusion == "success"
    assert neutral.title == failing.title == "No divergence found (1 checked)"


def test_publish_dry_run_conclusion_tracks_resource_regression(tmp_path, monkeypatch):
    import seam_diff.publish as publish_module

    data = _regression_receipt([_resources(mem=True)])
    receipt = _write_receipt(tmp_path, data)
    monkeypatch.setattr(publish_module, "validate_receipt_json", lambda text, **kw: data)
    monkeypatch.setattr(publish_module, "receipt_from_dict", lambda payload: object())
    monkeypatch.setattr(
        publish_module, "to_markdown", lambda model, **kw: "# receipt\n", raising=False
    )
    advisory = publish_receipt(receipt, repo="owner/name", pr_number=7, token=None, dry_run=True)
    failing = publish_receipt(
        receipt,
        repo="owner/name",
        pr_number=7,
        token=None,
        dry_run=True,
        fail_on_resource_regression=True,
    )
    assert advisory.conclusion == "neutral"
    assert advisory.title == "No divergence found (1 checked; 1 resource regression)"
    assert advisory.markdown_chars == len("# receipt\n")
    assert failing.conclusion == "failure"
    assert failing.title == "No divergence found; 1 resource regression"


# ------------------------------------------------------------------- token safety


def test_publish_http_error_never_exposes_the_token(tmp_path):
    state = _State()
    state.error_on[("GET", "/repos/owner/name/issues/7/comments")] = 500
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        with pytest.raises(PublishError) as exc_info:
            publish_receipt(receipt, repo="owner/name", pr_number=7, token=TOKEN, api_url=url)
    assert TOKEN not in str(exc_info.value)
    gets = [r for r in state.requests if r["method"] == "GET"]
    assert len(gets) == 1
    assert not state.writes()


def test_publish_connection_error_never_exposes_the_token(tmp_path):
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with pytest.raises(PublishError) as exc_info:
        publish_receipt(
            receipt,
            repo="owner/name",
            pr_number=7,
            token=TOKEN,
            api_url="http://127.0.0.1:1",
            client=GitHubClient(TOKEN, api_url="http://127.0.0.1:1", timeout_s=2.0),
        )
    assert TOKEN not in str(exc_info.value)


def test_publish_token_never_in_stdout_or_stderr_of_cli(tmp_path):
    state = _State()
    state.error_on[("GET", "/repos/owner/name/issues/7/comments")] = 500
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        proc = _seam(
            "publish",
            "--receipt",
            str(receipt),
            "--repo",
            "owner/name",
            "--pr",
            "7",
            "--api-url",
            url,
            env={"GITHUB_TOKEN": TOKEN},
        )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert TOKEN not in proc.stdout
    assert TOKEN not in proc.stderr
    assert "error" in proc.stderr.lower()


def test_publish_uses_injected_client_when_given(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        client = _client(url)
        result = publish_receipt(receipt, repo="owner/name", pr_number=7, token=None, client=client)
    assert result.comment is not None
    assert result.comment.action == "created"


# ---------------------------------------------------------------------------- CLI


def _seam(*args: str, env: dict[str, str] | None = None, cwd: Path | None = None):
    full_env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"}
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        full_env.pop(key, None)
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "seam_diff.cli", *args],
        cwd=str(cwd or ROOT),
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def test_cli_publish_help_lists_both_head_sha_aliases():
    proc = _seam("publish", "--help")
    assert proc.returncode == 0, proc.stderr
    assert "--expected-head-sha" in proc.stdout
    assert "--head-sha" in proc.stdout
    assert proc.stdout.index("--expected-head-sha") < proc.stdout.index("--head-sha")
    for flag in (
        "--artifact-url",
        "--fail-on-divergence",
        "--fail-on-resource-regression",
        "--no-check-run",
        "--dry-run",
        "--api-url",
    ):
        assert flag in proc.stdout


def test_cli_publish_dry_run(tmp_path):
    receipt = _write_receipt(tmp_path, _div_receipt())
    for flag in ("--head-sha", "--expected-head-sha"):
        proc = _seam(
            "publish",
            "--receipt",
            str(receipt),
            "--repo",
            "owner/name",
            "--pr",
            "7",
            flag,
            HEAD_SHA,
            "--dry-run",
            "--fail-on-divergence",
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        payload = json.loads(proc.stdout)
        assert payload == {
            "comment": None,
            "check_run": None,
            "conclusion": "failure",
            "title": "1 divergence found",
            "markdown_chars": payload["markdown_chars"],
        }
        assert payload["markdown_chars"] > 0


def test_cli_publish_dry_run_exit_2_on_bad_receipt_or_sha(tmp_path):
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    proc = _seam(
        "publish",
        "--receipt",
        str(receipt),
        "--repo",
        "owner/name",
        "--pr",
        "7",
        "--head-sha",
        "e" * 40,
        "--dry-run",
    )
    assert proc.returncode == 2
    assert "does not match" in proc.stderr

    proc = _seam(
        "publish",
        "--receipt",
        str(tmp_path / "missing.json"),
        "--repo",
        "owner/name",
        "--pr",
        "7",
        "--dry-run",
    )
    assert proc.returncode == 2
    assert "cannot read receipt" in proc.stderr


def test_cli_publish_against_local_mock_server(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    with _GitHubServer(state) as url:
        first = _seam(
            "publish",
            "--receipt",
            str(receipt),
            "--repo",
            "owner/name",
            "--pr",
            "7",
            "--expected-head-sha",
            HEAD_SHA,
            "--artifact-url",
            "https://example.com/artifact/9",
            "--api-url",
            url,
            env={"GITHUB_TOKEN": TOKEN},
        )
        assert first.returncode == 0, first.stdout + first.stderr
        payload = json.loads(first.stdout)
        assert payload["comment"]["action"] == "created"
        assert payload["comment"]["comment_id"] == 1000
        assert payload["check_run"]["check_run_id"] == 5000
        assert payload["conclusion"] == "success"
        assert payload["title"] == "No divergence found (1 checked)"

        second = _seam(
            "publish",
            "--receipt",
            str(receipt),
            "--repo",
            "owner/name",
            "--pr",
            "7",
            "--expected-head-sha",
            HEAD_SHA,
            "--api-url",
            url,
            env={"GITHUB_TOKEN": TOKEN},
        )
        assert second.returncode == 0, second.stdout + second.stderr
        payload = json.loads(second.stdout)
        assert payload["comment"]["action"] == "updated"
        assert payload["comment"]["comment_id"] == 1000
        assert TOKEN not in first.stdout + first.stderr + second.stdout + second.stderr
    assert len(state.check_runs) == 2


def test_cli_publish_gh_token_fallback_and_no_check_run(tmp_path):
    state = _State()
    receipt = _write_receipt(tmp_path, _unverifiable_receipt())
    with _GitHubServer(state) as url:
        proc = _seam(
            "publish",
            "--receipt",
            str(receipt),
            "--repo",
            "owner/name",
            "--pr",
            "7",
            "--no-check-run",
            "--api-url",
            url,
            env={"GH_TOKEN": TOKEN},
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["comment"]["action"] == "created"
        assert payload["check_run"] is None
        assert payload["conclusion"] == "neutral"
        assert payload["title"] == "All 1 changed function unverifiable"
    assert state.check_runs == []


def test_cli_publish_missing_token_exits_2(tmp_path):
    receipt = _write_receipt(tmp_path, _no_div_receipt())
    proc = _seam(
        "publish",
        "--receipt",
        str(receipt),
        "--repo",
        "owner/name",
        "--pr",
        "7",
        "--api-url",
        "http://127.0.0.1:1",
    )
    assert proc.returncode == 2
    assert "token" in proc.stderr.lower()


@pytest.mark.parametrize(
    "title,labels,expected,code",
    [
        ("refactor: simplify parser", "[]", "true", 0),
        ("fix: unrelated", '["refactor"]', "true", 0),
        ("fix: unrelated", '[{"name": "Refactor"}]', "true", 0),
        ("fix: unrelated", "[]", "false", 1),
        ("chore(refactor): tidy", "[]", "true", 0),
    ],
)
def test_cli_should_run(title, labels, expected, code):
    proc = _seam("should-run", "--title", title, "--labels-json", labels)
    assert proc.returncode == code, proc.stdout + proc.stderr
    assert proc.stdout.strip() == expected
    assert proc.stderr.strip()


def test_cli_should_run_github_output(tmp_path):
    out = tmp_path / "out.txt"
    out.write_text("", encoding="utf-8")
    for title, expected in (("refactor: x", "true"), ("fix: x", "false")):
        proc = _seam(
            "should-run", "--title", title, "--labels-json", "[]", "--github-output", str(out)
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert proc.stdout.strip() == expected
    assert out.read_text(encoding="utf-8") == "should_run=true\nshould_run=false\n"


def test_cli_should_run_repo_always_flag(tmp_path):
    config = tmp_path / "seam.toml"

    config.write_text("always = true\n", encoding="utf-8")
    proc = _seam(
        "should-run", "--title", "fix: x", "--labels-json", "[]", "--repo", str(tmp_path)
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip() == "true"

    config.write_text('always = "true"\n', encoding="utf-8")
    proc = _seam(
        "should-run", "--title", "fix: x", "--labels-json", "[]", "--repo", str(tmp_path)
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert proc.stdout.strip() == "false"

    config.unlink()
    proc = _seam(
        "should-run", "--title", "fix: x", "--labels-json", "[]", "--repo", str(tmp_path)
    )
    assert proc.returncode == 1
    assert proc.stdout.strip() == "false"

    config.write_text("always = true\n", encoding="utf-8")
    proc = _seam(
        "should-run",
        "--title",
        "fix: x",
        "--labels-json",
        "[]",
        "--repo",
        str(tmp_path),
        "--github-output",
        str(tmp_path / "out.txt"),
    )
    assert proc.returncode == 0
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "should_run=true\n"


def test_cli_should_run_bad_config_exits_2(tmp_path):
    (tmp_path / "seam.toml").write_text("not = [valid\n", encoding="utf-8")
    proc = _seam(
        "should-run", "--title", "fix: x", "--labels-json", "[]", "--repo", str(tmp_path)
    )
    assert proc.returncode == 2
    assert "error" in proc.stderr.lower()

    (tmp_path / "seam.toml").write_text("unknown_key = 1\n", encoding="utf-8")
    proc = _seam(
        "should-run", "--title", "fix: x", "--labels-json", "[]", "--repo", str(tmp_path)
    )
    assert proc.returncode == 2


@pytest.mark.parametrize(
    "labels",
    ["{not json", "null", "{}", '"refactor"', "[1]", '[{"color": "red"}]', '[{"name": 3}]'],
)
def test_cli_should_run_bad_labels_exits_2(labels, tmp_path):
    out = tmp_path / "out.txt"
    out.write_text("", encoding="utf-8")
    proc = _seam(
        "should-run", "--title", "refactor: x", "--labels-json", labels, "--github-output", str(out)
    )
    assert proc.returncode == 2
    assert "error" in proc.stderr.lower()
    assert out.read_text(encoding="utf-8") == ""


# ------------------------------------------------------------------- wording scan


def test_publish_sources_have_no_banned_words():
    for name in ("publish.py", "cli.py"):
        text = (ROOT / "seam_diff" / name).read_text(encoding="utf-8")
        hits = [line for line in text.splitlines() if BANNED.search(line)]
        assert hits == [], f"{name}: {hits}"
