"""GitHub publisher for Seam receipts. CONTRACTS section 13.1.

Stdlib only. This module never imports or executes code from the pull request and never
prints, logs, or embeds the GitHub token in error messages or reprs.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

from seam_diff.receipt import (
    MARKER,
    ReceiptValidationError,
    receipt_from_dict,
    to_markdown,
    validate_receipt_json,
)

CHECK_RUN_NAME = "Seam Behavior Receipt"
MAX_RECEIPT_BYTES = 2_000_000
MAX_COMMENT_PAGES = 20
PAGE_SIZE = 100
MAX_COMMENT_CHARS = 65_536
MAX_SUMMARY_CHARS = 60_000
MAX_RESPONSE_BYTES = 8_000_000
BOT_LOGIN = "github-actions[bot]"

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_LINK_NEXT_RE = re.compile(r'rel\s*=\s*"?next"?', re.IGNORECASE)
_ALLOWED_CONCLUSIONS = ("success", "failure", "neutral")


class PublishError(RuntimeError):
    pass


@dataclass(frozen=True)
class CommentResult:
    action: Literal["created", "updated"]
    comment_id: int
    url: str | None = None


@dataclass(frozen=True)
class CheckRunResult:
    check_run_id: int
    conclusion: Literal["success", "failure", "neutral"]
    title: str
    url: str | None = None


@dataclass(frozen=True)
class PublishResult:
    comment: CommentResult | None
    check_run: CheckRunResult | None
    conclusion: Literal["success", "failure", "neutral"]
    title: str
    markdown_chars: int


# ------------------------------------------------------------------- trigger gate


def should_trigger(*, title: str, labels: Iterable[str], always: bool = False) -> tuple[bool, str]:
    if always is True:
        return True, "seam.toml sets always = true"
    cleaned = [label.strip().lower() for label in labels if isinstance(label, str)]
    if "refactor" in cleaned:
        return True, "pull request has the refactor label"
    if not isinstance(title, str):
        raise PublishError("title must be a string")
    lowered = title.lstrip().lower()
    if lowered.startswith("refactor:"):
        return True, "title starts with refactor:"
    if lowered.startswith("chore(refactor)"):
        return True, "title starts with chore(refactor)"
    return False, "pull request is not a refactor and seam.toml does not set always = true"


def parse_labels_json(text: str) -> list[str]:
    if not isinstance(text, str):
        raise PublishError("labels JSON must be a string")
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        raise PublishError("labels JSON is not valid JSON") from None
    if not isinstance(raw, list):
        raise PublishError("labels JSON must be a list")
    labels: list[str] = []
    for item in raw:
        if isinstance(item, str):
            labels.append(item)
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            labels.append(item["name"])
        else:
            raise PublishError("labels JSON entries must be strings or objects with a string name")
    return labels


# ------------------------------------------------------------------ conclusion


def _count(totals: dict[str, Any], key: str) -> int:
    value = totals.get(key, 0)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PublishError(f"receipt totals.{key} must be a non-negative integer")
    return value


def _count_resource_regressions(receipt_data: dict[str, Any]) -> int:
    results = receipt_data.get("results", ())
    if not isinstance(results, (list, tuple)):
        return 0
    count = 0
    for res in results:
        if not isinstance(res, dict):
            continue
        resources = res.get("resources")
        if not isinstance(resources, dict):
            continue
        scaling = resources.get("scaling")
        if (
            resources.get("mem_regression") is True
            or resources.get("cpu_regression") is True
            or resources.get("opcode_regression") is True
            or (isinstance(scaling, dict) and scaling.get("scaling_regression") is True)
        ):
            count += 1
    return count


def check_conclusion(
    receipt_data: dict[str, Any],
    *,
    fail_on_divergence: bool = False,
    fail_on_resource_regression: bool = False,
) -> tuple[Literal["success", "failure", "neutral"], str]:
    if not isinstance(receipt_data, dict):
        raise PublishError("receipt data must be an object")
    totals = receipt_data.get("totals")
    if not isinstance(totals, dict):
        raise PublishError("receipt data is missing totals")
    divergence = _count(totals, "divergence")
    no_divergence = _count(totals, "no_divergence_found")
    unverifiable = _count(totals, "unverifiable")
    if divergence > 0:
        conclusion: Literal["success", "failure", "neutral"] = "failure" if fail_on_divergence else "neutral"
        return conclusion, f"{divergence} divergence{'s' if divergence != 1 else ''} found"
    resource_regressions = _count_resource_regressions(receipt_data)
    if resource_regressions > 0:
        noun = "regression" if resource_regressions == 1 else "regressions"
        if fail_on_resource_regression:
            return "failure", f"No divergence found; {resource_regressions} resource {noun}"
        return "neutral", f"No divergence found ({no_divergence} checked; {resource_regressions} resource {noun})"
    if no_divergence > 0:
        title = f"No divergence found ({no_divergence} checked"
        if unverifiable:
            title += f", {unverifiable} unverifiable"
        title += ")"
        return "success", title
    if unverifiable > 0:
        noun = "function" if unverifiable == 1 else "functions"
        return "neutral", f"All {unverifiable} changed {noun} unverifiable"
    return "neutral", "No behavior changes to check"


# -------------------------------------------------------------------- validation


def _validate_repo(repo: Any) -> str:
    if not isinstance(repo, str) or _REPO_RE.fullmatch(repo) is None:
        raise PublishError("repo must be OWNER/NAME")
    owner, name = repo.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise PublishError("repo must be OWNER/NAME")
    return repo


def _validate_pr_number(pr_number: Any) -> int:
    if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number <= 0:
        raise PublishError("pr_number must be a positive integer")
    return pr_number


def _validate_sha(sha: Any, field: str) -> str:
    if not isinstance(sha, str) or _SHA_RE.fullmatch(sha) is None:
        raise PublishError(f"{field} must be 7-64 hexadecimal characters")
    return sha


def _has_bad_url_char(url: str) -> bool:
    for char in url:
        code = ord(char)
        if char.isspace() or code < 0x20 or 0x7F <= code <= 0x9F:
            return True
    return False


def _validate_api_url(api_url: Any) -> str:
    if not isinstance(api_url, str) or not api_url:
        raise PublishError("api_url must be a non-empty string")
    if len(api_url) > 2048:
        raise PublishError("api_url is too long")
    if _has_bad_url_char(api_url):
        raise PublishError("api_url contains a disallowed character")
    try:
        parts = urllib.parse.urlsplit(api_url)
    except ValueError:
        raise PublishError("api_url is not a valid URL") from None
    if parts.username is not None or parts.password is not None:
        raise PublishError("api_url must not include credentials")
    if parts.query or parts.fragment:
        raise PublishError("api_url must not include a query or fragment")
    host = (parts.hostname or "").lower()
    if not host:
        raise PublishError("api_url must include a host")
    scheme = parts.scheme.lower()
    if scheme == "https":
        return api_url.rstrip("/")
    if scheme == "http" and host in ("127.0.0.1", "localhost"):
        return api_url.rstrip("/")
    raise PublishError("api_url must use https:// (http:// is allowed only for localhost)")


def _validate_https_url(url: Any, field: str) -> str:
    if not isinstance(url, str) or not url:
        raise PublishError(f"{field} must be a non-empty string")
    if len(url) > 2048:
        raise PublishError(f"{field} is too long")
    if _has_bad_url_char(url):
        raise PublishError(f"{field} contains a disallowed character")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise PublishError(f"{field} is not a valid URL") from None
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise PublishError(f"{field} must start with https://")
    if parts.username is not None or parts.password is not None:
        raise PublishError(f"{field} must not include credentials")
    return url


# -------------------------------------------------------------------- HTTP client


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    if isinstance(value, str):
        return value
    try:
        items = headers.items()
    except AttributeError:
        return None
    for key, item in items:
        if isinstance(key, str) and key.lower() == name.lower() and isinstance(item, str):
            return item
    return None


def _link_has_next(link: str | None) -> bool:
    if not isinstance(link, str):
        return False
    for part in link.split(","):
        if _LINK_NEXT_RE.search(part):
            return True
    return False


class GitHubClient:
    def __init__(
        self,
        token: str,
        api_url: str = "https://api.github.com",
        timeout_s: float = 30.0,
        *,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        if not isinstance(token, str) or not token.strip():
            raise PublishError("GitHub token is required")
        if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in token):
            raise PublishError("GitHub token contains a disallowed character")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
            raise PublishError("timeout_s must be a positive number")
        self._token = token
        self._api_url = _validate_api_url(api_url)
        self._timeout_s = float(timeout_s)
        if opener is None:
            opener = urllib.request.build_opener(_NoRedirect()).open
        self._opener = opener

    def __repr__(self) -> str:
        return f"GitHubClient(api_url={self._api_url!r})"

    def _scrub(self, text: str) -> str:
        if self._token and self._token in text:
            return text.replace(self._token, "***")
        return text

    def _request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        allow_404: bool = False,
    ) -> tuple[Any, Any]:
        url = f"{self._api_url}{path}"
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "seam-publish",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            response = self._opener(request, timeout=self._timeout_s)
        except urllib.error.HTTPError as exc:
            raise PublishError(self._scrub(f"GitHub API {method} {path} failed with HTTP {exc.code}")) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise PublishError(
                self._scrub(f"GitHub API {method} {path} request failed: {type(exc).__name__}")
            ) from None
        try:
            status = getattr(response, "status", None)
            if not isinstance(status, int):
                getcode = getattr(response, "getcode", None)
                status = getcode() if callable(getcode) else None
            response_headers = getattr(response, "headers", None)
            if status is not None and not 200 <= status < 300:
                if allow_404 and status == 404:
                    return None, response_headers
                raise PublishError(f"GitHub API {method} {path} failed with HTTP {status}")
            try:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            except (OSError, TimeoutError) as exc:
                raise PublishError(
                    f"GitHub API {method} {path} response failed: {type(exc).__name__}"
                ) from None
            if not isinstance(raw, (bytes, bytearray)):
                raise PublishError(f"GitHub API {method} {path} returned an invalid response")
            if len(raw) > MAX_RESPONSE_BYTES:
                raise PublishError(f"GitHub API {method} {path} response is too large")
            if not raw:
                return None, response_headers
            try:
                parsed = json.loads(bytes(raw).decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                raise PublishError(f"GitHub API {method} {path} returned invalid JSON") from None
            return parsed, response_headers
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def _list_comments(self, repo: str, pr_number: int) -> list[Any]:
        comments: list[Any] = []
        page = 1
        while page <= MAX_COMMENT_PAGES:
            path = f"/repos/{repo}/issues/{pr_number}/comments?per_page={PAGE_SIZE}&page={page}"
            data, headers = self._request("GET", path)
            if not isinstance(data, list):
                raise PublishError("GitHub API returned an unexpected comments payload")
            comments.extend(data)
            if page >= MAX_COMMENT_PAGES:
                break
            link = _get_header(headers, "Link")
            if link is not None:
                if not _link_has_next(link):
                    break
                page += 1
                continue
            if len(data) < PAGE_SIZE:
                break
            page += 1
        return comments

    def upsert_sticky_comment(self, repo: str, pr_number: int, body: str) -> CommentResult:
        _validate_repo(repo)
        _validate_pr_number(pr_number)
        if not isinstance(body, str) or not body:
            raise PublishError("comment body must be a non-empty string")
        if len(body) > MAX_COMMENT_CHARS:
            raise PublishError(f"comment body exceeds {MAX_COMMENT_CHARS} characters")
        comments = self._list_comments(repo, pr_number)
        existing_id: int | None = None
        earliest_any: int | None = None
        for item in comments:
            if not isinstance(item, dict):
                continue
            item_body = item.get("body")
            if not isinstance(item_body, str) or not item_body.lstrip().startswith(MARKER):
                continue
            comment_id = item.get("id")
            if not isinstance(comment_id, int) or isinstance(comment_id, bool) or comment_id <= 0:
                continue
            if earliest_any is None:
                earliest_any = comment_id
            user = item.get("user")
            login = user.get("login") if isinstance(user, dict) else None
            if (
                existing_id is None
                and isinstance(login, str)
                and login.strip().lower() == BOT_LOGIN
            ):
                existing_id = comment_id
        if existing_id is None:
            existing_id = earliest_any
        if existing_id is not None:
            path = f"/repos/{repo}/issues/comments/{existing_id}"
            data, _ = self._request("PATCH", path, {"body": body})
            if not isinstance(data, dict):
                raise PublishError("GitHub API returned an unexpected comment payload")
            returned_id = data.get("id", existing_id)
            if not isinstance(returned_id, int) or isinstance(returned_id, bool) or returned_id <= 0:
                returned_id = existing_id
            url = data.get("html_url")
            return CommentResult(action="updated", comment_id=returned_id, url=url if isinstance(url, str) else None)
        path = f"/repos/{repo}/issues/{pr_number}/comments"
        data, _ = self._request("POST", path, {"body": body})
        if not isinstance(data, dict):
            raise PublishError("GitHub API returned an unexpected comment payload")
        comment_id = data.get("id")
        if not isinstance(comment_id, int) or isinstance(comment_id, bool) or comment_id <= 0:
            raise PublishError("GitHub API returned a comment without a valid id")
        url = data.get("html_url")
        return CommentResult(action="created", comment_id=comment_id, url=url if isinstance(url, str) else None)

    def create_check_run(
        self,
        repo: str,
        head_sha: str,
        conclusion: str,
        title: str,
        summary: str,
        *,
        details_url: str | None = None,
    ) -> CheckRunResult:
        _validate_repo(repo)
        _validate_sha(head_sha, "head_sha")
        if conclusion not in _ALLOWED_CONCLUSIONS:
            raise PublishError("conclusion must be success, failure, or neutral")
        if not isinstance(title, str) or not title:
            raise PublishError("check run title must be a non-empty string")
        if not isinstance(summary, str):
            raise PublishError("check run summary must be a string")
        payload: dict[str, Any] = {
            "name": CHECK_RUN_NAME,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": title, "summary": summary[:MAX_SUMMARY_CHARS]},
        }
        if details_url is not None:
            payload["details_url"] = _validate_https_url(details_url, "details_url")
        data, _ = self._request("POST", f"/repos/{repo}/check-runs", payload)
        if not isinstance(data, dict):
            raise PublishError("GitHub API returned an unexpected check run payload")
        check_run_id = data.get("id")
        if not isinstance(check_run_id, int) or isinstance(check_run_id, bool) or check_run_id <= 0:
            raise PublishError("GitHub API returned a check run without a valid id")
        url = data.get("html_url")
        typed: Literal["success", "failure", "neutral"] = conclusion  # type: ignore[assignment]
        return CheckRunResult(
            check_run_id=check_run_id,
            conclusion=typed,
            title=title,
            url=url if isinstance(url, str) else None,
        )


# --------------------------------------------------------------------- publisher


def _read_receipt_text(receipt_path: Path) -> str:
    try:
        with Path(receipt_path).open("rb") as handle:
            raw = handle.read(MAX_RECEIPT_BYTES + 1)
    except OSError as exc:
        raise PublishError(f"cannot read receipt {receipt_path}: {type(exc).__name__}") from None
    if len(raw) > MAX_RECEIPT_BYTES:
        raise PublishError(f"receipt exceeds {MAX_RECEIPT_BYTES} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PublishError("receipt is not valid UTF-8") from None


def publish_receipt(
    receipt_path: Path,
    *,
    repo: str,
    pr_number: int,
    token: str | None,
    expected_head_sha: str | None = None,
    artifact_url: str | None = None,
    fail_on_divergence: bool = False,
    fail_on_resource_regression: bool = False,
    create_check: bool = True,
    dry_run: bool = False,
    api_url: str = "https://api.github.com",
    client: GitHubClient | None = None,
) -> PublishResult:
    _validate_repo(repo)
    _validate_pr_number(pr_number)
    if expected_head_sha is not None:
        _validate_sha(expected_head_sha, "expected_head_sha")
    active_client = client
    if not dry_run and active_client is None:
        if not isinstance(token, str) or not token.strip():
            raise PublishError("GitHub token is required to publish (set GITHUB_TOKEN or GH_TOKEN)")
        active_client = GitHubClient(token, api_url=api_url)
    text = _read_receipt_text(receipt_path)
    try:
        data = validate_receipt_json(text, max_bytes=MAX_RECEIPT_BYTES)
    except ReceiptValidationError as exc:
        raise PublishError(f"invalid receipt: {exc}") from None
    if expected_head_sha is not None and data["head_sha"].lower() != expected_head_sha.lower():
        raise PublishError(
            f"receipt head_sha {data['head_sha']} does not match expected head {expected_head_sha}"
        )
    try:
        markdown = to_markdown(receipt_from_dict(data), artifact_url=artifact_url)
    except ValueError as exc:
        raise PublishError(f"invalid receipt: {exc}") from None
    conclusion, title = check_conclusion(
        data,
        fail_on_divergence=fail_on_divergence,
        fail_on_resource_regression=fail_on_resource_regression,
    )
    if dry_run:
        return PublishResult(
            comment=None,
            check_run=None,
            conclusion=conclusion,
            title=title,
            markdown_chars=len(markdown),
        )
    assert active_client is not None
    comment = active_client.upsert_sticky_comment(repo, pr_number, markdown)
    check_run = None
    if create_check:
        check_run = active_client.create_check_run(repo, data["head_sha"], conclusion, title, markdown)
    return PublishResult(
        comment=comment,
        check_run=check_run,
        conclusion=conclusion,
        title=title,
        markdown_chars=len(markdown),
    )
