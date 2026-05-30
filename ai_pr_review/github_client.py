"""GitHub REST API client with retry support."""

from __future__ import annotations

import json
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen as default_urlopen

from .errors import GitHubError, NetworkError
from .models import FileInfo, PullRequestRef

GITHUB_API_BASE_URL = "https://api.github.com"
USER_AGENT = "ai-pr-review-cli/2.0"
MAX_RETRIES = 3
RETRY_BACKOFF = 1.5  # seconds, exponential


def _json_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> Request:
    body = None
    req_headers: dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if headers:
        req_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    return Request(url, data=body, headers=req_headers, method=method)


def _read_error_body(error: HTTPError) -> str:
    try:
        return error.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def _github_pull_url(ref: PullRequestRef) -> str:
    owner = quote(ref.owner, safe="")
    repo = quote(ref.repo, safe="")
    return f"{GITHUB_API_BASE_URL}/repos/{owner}/{repo}/pulls/{ref.number}"


def _github_pull_files_url(ref: PullRequestRef, page: int) -> str:
    owner = quote(ref.owner, safe="")
    repo = quote(ref.repo, safe="")
    return (
        f"{GITHUB_API_BASE_URL}/repos/{owner}/{repo}/pulls/{ref.number}/files"
        f"?per_page=100&page={page}"
    )


class GitHubClient:
    """GitHub REST API client with retry and rate-limit handling."""

    def __init__(
        self,
        token: str | None = None,
        *,
        urlopen: Callable[..., Any] = default_urlopen,
        timeout: int = 30,
    ) -> None:
        self.token = token
        self._urlopen = urlopen
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            h["Authorization"] = f"Bearer {self.token.strip()}"
        return h

    def _request(self, url: str, *, attempt: int = 1) -> Any:
        req = _json_request(url, headers=self._headers())
        last_error: Exception | None = None

        for trial in range(1, MAX_RETRIES + 1):
            try:
                with self._urlopen(req, timeout=self._timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except HTTPError as exc:
                body = _read_error_body(exc)
                if exc.code == 404:
                    raise GitHubError(
                        "GitHub returned 404. Confirm this is a public PR and the URL is correct.",
                        status_code=404,
                    ) from exc
                if exc.code == 403 and "rate limit" in body.lower():
                    if trial < MAX_RETRIES:
                        wait = RETRY_BACKOFF ** trial
                        time.sleep(wait)
                        last_error = exc
                        continue
                    raise GitHubError(
                        "GitHub rate limit exceeded. Set GITHUB_TOKEN to increase the limit, "
                        "or wait before retrying.",
                        status_code=403,
                    ) from exc
                if exc.code == 403:
                    raise GitHubError(
                        "GitHub returned 403. You may be rate limited; wait a moment and try again.",
                        status_code=403,
                    ) from exc
                raise GitHubError(
                    f"GitHub request failed with HTTP {exc.code}: {body or exc.reason}",
                    status_code=exc.code,
                ) from exc
            except URLError as exc:
                if trial < MAX_RETRIES:
                    wait = RETRY_BACKOFF ** trial
                    time.sleep(wait)
                    last_error = exc
                    continue
                raise NetworkError(f"Could not reach GitHub: {exc.reason}") from exc
            except json.JSONDecodeError as exc:
                raise GitHubError("GitHub returned invalid JSON.") from exc
        raise NetworkError(f"GitHub request failed after {MAX_RETRIES} retries.") from last_error

    def fetch_pr(self, ref: PullRequestRef) -> dict[str, Any]:
        """Fetch PR metadata."""
        data = self._request(_github_pull_url(ref))
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned an unexpected pull request response.")
        return data

    def fetch_changed_files(self, ref: PullRequestRef) -> list[dict[str, Any]]:
        """Fetch all changed files across all pages."""
        files: list[dict[str, Any]] = []
        page = 1
        while True:
            chunk = self._request(_github_pull_files_url(ref, page))
            if not isinstance(chunk, list):
                raise GitHubError("GitHub returned an unexpected changed-files response.")
            files.extend(chunk)
            if len(chunk) < 100:
                break
            page += 1
        return files

    @staticmethod
    def to_file_info(raw: dict[str, Any]) -> FileInfo:
        """Normalize a raw GitHub file entry into a FileInfo."""
        return FileInfo(
            filename=str(raw.get("filename", "<unknown>")),
            status=str(raw.get("status", "changed")),
            additions=int(raw.get("additions", 0) or 0),
            deletions=int(raw.get("deletions", 0) or 0),
            changes=int(raw.get("changes", 0) or 0),
            patch=str(raw.get("patch") or ""),
            language=_guess_language(str(raw.get("filename", ""))),
        )


_LANG_MAP = {
    ".py": "Python",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript/React",
    ".jsx": "JavaScript/React",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".swift": "Swift",
    ".c": "C",
    ".h": "C/C++ Header",
    ".cpp": "C++",
    ".cc": "C++",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".scala": "Scala",
    ".sql": "SQL",
    ".sh": "Shell",
    ".bash": "Bash",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".json": "JSON",
    ".xml": "XML",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".md": "Markdown",
    ".tf": "Terraform",
    ".dockerfile": "Docker",
}


def _guess_language(filename: str) -> str:
    lower = filename.lower()
    for ext, lang in _LANG_MAP.items():
        if lower.endswith(ext):
            return lang
    if lower == "dockerfile":
        return "Docker"
    if lower == "makefile":
        return "Makefile"
    return ""
