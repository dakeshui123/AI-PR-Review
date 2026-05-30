"""CLI argument parsing, workflow orchestration, and backward-compatible API."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen as default_urlopen

from .config import (
    DEEPSEEK_DEFAULT_BASE_URL,
    DEEPSEEK_DEFAULT_MODEL,
    load_env_file,
    merged_env,
)
from .errors import AIProviderError, AppError, ConfigError, GitHubError, NetworkError
from .models import AIConfig, OutputFormat, PullRequestRef, ReviewContext, ReviewMode
from .github_client import GitHubClient
from .ai_client import AIClient
from .reviewer import build_review_context as _new_build_review_context
from .reviewer import build_review_prompt as _new_build_review_prompt
from .report import (
    default_report_path,
    extract_console_summary,
    render_report,
    write_report,
)

# Backward-compatible aliases
DeepSeekConfig = AIConfig
GITHUB_API_BASE_URL = "https://api.github.com"
USER_AGENT = "ai-pr-review-cli/2.0"


# ---------------------------------------------------------------------------
# Backward-compatible function API (preserved from v1)
# ---------------------------------------------------------------------------

def parse_pr_url(raw_url: str) -> PullRequestRef:
    parsed = urlparse(raw_url.strip())
    parts = [part for part in parsed.path.split("/") if part]
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.netloc.lower() != "github.com"
        or len(parts) < 4
        or parts[2] != "pull"
    ):
        raise AppError("Please provide a GitHub PR URL like https://github.com/owner/repo/pull/123")
    try:
        number = int(parts[3])
    except ValueError as exc:
        raise AppError("The GitHub PR URL must end with a numeric pull request number.") from exc
    if number < 1:
        raise AppError("The GitHub PR number must be greater than zero.")
    return PullRequestRef(owner=parts[0], repo=parts[1], number=number)


def load_config(env: Mapping[str, str] | None = None) -> DeepSeekConfig:
    source = os.environ if env is None else env
    api_key = source.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise ConfigError(
            "Missing DEEPSEEK_API_KEY. Add DEEPSEEK_API_KEY=sk-... to .env or your shell environment."
        )
    model = source.get("DEEPSEEK_MODEL", DEEPSEEK_DEFAULT_MODEL).strip() or DEEPSEEK_DEFAULT_MODEL
    base_url = source.get("DEEPSEEK_BASE_URL", DEEPSEEK_DEFAULT_BASE_URL).strip()
    base_url = (base_url or DEEPSEEK_DEFAULT_BASE_URL).rstrip("/")
    return DeepSeekConfig(api_key=api_key, model=model, base_url=base_url)


def _json_request(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    payload: Mapping[str, Any] | None = None,
) -> Request:
    body = None
    request_headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if headers:
        request_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    return Request(url, data=body, headers=request_headers, method=method)


def _read_error_body(error: HTTPError) -> str:
    try:
        return error.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def fetch_github_json(
    url: str,
    *,
    urlopen: Callable[..., Any] = default_urlopen,
    timeout: int = 30,
    github_token: str | None = None,
) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token.strip()}"
    request = _json_request(url, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = _read_error_body(exc)
        if exc.code == 404:
            raise GitHubError(
                "GitHub returned 404. Confirm this is a public PR and the URL is correct.",
            ) from exc
        if exc.code == 403:
            raise GitHubError(
                "GitHub returned 403. You may be rate limited; add GITHUB_TOKEN to .env and try again.",
            ) from exc
        raise GitHubError(f"GitHub request failed with HTTP {exc.code}: {body or exc.reason}") from exc
    except URLError as exc:
        raise NetworkError(f"Could not reach GitHub: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise GitHubError("GitHub returned invalid JSON.") from exc


def fetch_pull_request(
    ref: PullRequestRef,
    *,
    urlopen: Callable[..., Any] = default_urlopen,
    github_token: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from urllib.parse import quote

    def _pr_url(r: PullRequestRef) -> str:
        o = quote(r.owner, safe="")
        rp = quote(r.repo, safe="")
        return f"{GITHUB_API_BASE_URL}/repos/{o}/{rp}/pulls/{r.number}"

    def _files_url(r: PullRequestRef, page: int) -> str:
        o = quote(r.owner, safe="")
        rp = quote(r.repo, safe="")
        return f"{GITHUB_API_BASE_URL}/repos/{o}/{rp}/pulls/{r.number}/files?per_page=100&page={page}"

    pr = fetch_github_json(_pr_url(ref), urlopen=urlopen, github_token=github_token)
    if not isinstance(pr, dict):
        raise GitHubError("GitHub returned an unexpected pull request response.")

    files: list[dict[str, Any]] = []
    page = 1
    while True:
        chunk = fetch_github_json(
            _files_url(ref, page), urlopen=urlopen, github_token=github_token,
        )
        if not isinstance(chunk, list):
            raise GitHubError("GitHub returned an unexpected changed-files response.")
        files.extend(chunk)
        if len(chunk) < 100:
            break
        page += 1
    return pr, files


def build_review_context(
    pr: Mapping[str, Any],
    files: list[Mapping[str, Any]],
    *,
    max_files: int = 20,
    max_patch_chars: int = 6000,
) -> ReviewContext:
    if max_files < 1:
        raise AppError("--max-files must be at least 1.")
    if max_patch_chars < 1:
        raise AppError("max_patch_chars must be at least 1.")

    notes: list[str] = []
    selected_files = files[:max_files]
    if len(files) > max_files:
        notes.append(f"Only analyzed first {max_files} of {len(files)} changed files.")

    additions = sum(int(file.get("additions", 0) or 0) for file in files)
    deletions = sum(int(file.get("deletions", 0) or 0) for file in files)
    file_summary = "\n".join(
        f"- {file.get('filename', '<unknown>')} "
        f"({file.get('status', 'changed')}, +{file.get('additions', 0)}/-{file.get('deletions', 0)}, "
        f"{file.get('changes', 0)} changes)"
        for file in selected_files
    )
    lines = [
        f"PR Title: {pr.get('title', '')}",
        f"PR URL: {pr.get('html_url', '')}",
        f"Author: {pr.get('user', {}).get('login', '<unknown>')}",
        f"Base branch: {pr.get('base', {}).get('ref', '<unknown>')}",
        f"Head branch: {pr.get('head', {}).get('ref', '<unknown>')}",
        f"Changed files: {len(files)}",
        f"Line stats: +{additions}/-{deletions}",
        "",
        "PR Description:",
        (pr.get("body") or "").strip() or "<empty>",
        "",
        "Changed File Summary:",
        file_summary or "<none>",
        "",
        "Diff Patches:",
    ]
    for file in selected_files:
        filename = str(file.get("filename", "<unknown>"))
        patch = str(file.get("patch") or "<binary file or patch unavailable>")
        truncated = False
        if len(patch) > max_patch_chars:
            patch = patch[:max_patch_chars] + "\n...[patch truncated]..."
            truncated = True
        if truncated:
            notes.append(f"Patch truncated for {filename} to {max_patch_chars} characters.")
        lines.extend([
            "",
            f"### {filename}",
            f"Status: {file.get('status', 'changed')}",
            f"Stats: +{file.get('additions', 0)}/-{file.get('deletions', 0)}, "
            f"{file.get('changes', 0)} changes",
            "```diff",
            patch,
            "```",
        ])
    if notes:
        lines.extend(["", "Analysis Boundary Notes:", *[f"- {note}" for note in notes]])
    return ReviewContext(text="\n".join(lines), notes=notes)


def build_review_prompt(context: ReviewContext, *, language: str = "zh") -> str:
    return _new_build_review_prompt(context, language=language, mode=ReviewMode.GENERAL)


def render_markdown_report(
    *,
    ref: PullRequestRef,
    pr: Mapping[str, Any],
    files: list[Mapping[str, Any]],
    review_text: str,
    context_notes: list[str],
    model: str,
) -> str:
    from datetime import datetime, timezone
    from .models import FileInfo

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    additions = sum(int(f.get("additions", 0) or 0) for f in files)
    deletions = sum(int(f.get("deletions", 0) or 0) for f in files)
    changed_files = "\n".join(
        f"- `{f.get('filename', '<unknown>')}`: +{f.get('additions', 0)}/-{f.get('deletions', 0)}, "
        f"{f.get('changes', 0)} changes"
        for f in files
    )
    boundary_notes = "\n".join(f"- {n}" for n in context_notes) or "- No truncation or file limit applied."

    file_infos = [GitHubClient.to_file_info(f) for f in files]
    return render_report(
        ref=ref, pr=dict(pr), files=file_infos, review_text=review_text,
        context_notes=context_notes, model=model, fmt=OutputFormat.MARKDOWN, language="zh",
    )


# Backward-compatible DeepSeekClient
class DeepSeekClient:
    def __init__(
        self,
        *,
        config: DeepSeekConfig,
        urlopen: Callable[..., Any] = default_urlopen,
        timeout: int = 60,
    ) -> None:
        self._client = AIClient(config=config, urlopen=urlopen, timeout=timeout)

    def review(self, prompt: str) -> str:
        return self._client.chat([
            {"role": "system", "content": "You are a precise, evidence-driven AI code reviewer."},
            {"role": "user", "content": prompt},
        ])


# ---------------------------------------------------------------------------
# Console styling
# ---------------------------------------------------------------------------

class _Style:
    BOLD = "\033[1m"
    DIM = "\033[2m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"
    CYAN = "\033[36m"
    RESET = "\033[0m"


def _status(msg: str) -> None:
    print(f"{_Style.DIM}  {msg}{_Style.RESET}")


def _success(msg: str) -> None:
    print(f"{_Style.GREEN}  {msg}{_Style.RESET}")


def _warn(msg: str) -> None:
    print(f"{_Style.YELLOW}  {msg}{_Style.RESET}")


# ---------------------------------------------------------------------------
# New CLI with enhanced features
# ---------------------------------------------------------------------------

def run_review(
    *,
    pr_url: str,
    output: Path | None = None,
    max_files: int = 20,
    max_patch_chars: int = 8000,
    language: str = "zh",
    mode: ReviewMode = ReviewMode.GENERAL,
    fmt: OutputFormat = OutputFormat.MARKDOWN,
    env_path: Path | str = ".env",
    quiet: bool = False,
) -> Path:
    ref = parse_pr_url(pr_url)
    env_values = merged_env(env_path)
    config = load_config(env_values)
    github_token = env_values.get("GITHUB_TOKEN", "").strip() or None

    if not quiet:
        print(f"\n{_Style.BOLD}AI PR Review{_Style.RESET}")
        print(f"  PR: {_Style.CYAN}{ref.slug}{_Style.RESET}")

    _status("Fetching PR metadata from GitHub...")
    gh = GitHubClient(token=github_token)
    pr = gh.fetch_pr(ref)

    if not quiet:
        _success(f"Title: {pr.get('title', 'Unknown')}")
        _status(f"Author: {pr.get('user', {}).get('login', 'Unknown')}")

    _status("Fetching changed files...")
    raw_files = gh.fetch_changed_files(ref)
    if not raw_files:
        raise AppError("GitHub returned no changed files for this PR.")

    file_infos = [GitHubClient.to_file_info(f) for f in raw_files]
    if not quiet:
        total_adds = sum(fi.additions for fi in file_infos)
        total_dels = sum(fi.deletions for fi in file_infos)
        _success(f"Changed files: {len(file_infos)} (+{total_adds}/-{total_dels})")
        langs: dict[str, int] = {}
        for fi in file_infos:
            if fi.language:
                langs[fi.language] = langs.get(fi.language, 0) + 1
        if langs:
            lang_summary = ", ".join(f"{l}({c})" for l, c in sorted(langs.items(), key=lambda x: -x[1]))
            _status(f"Languages: {lang_summary}")

    _status("Building review context (prioritizing files)...")
    context = _new_build_review_context(
        pr, raw_files, max_files=max_files, max_patch_chars=max_patch_chars,
    )

    if context.notes and not quiet:
        for note in context.notes:
            _warn(note)

    if not quiet:
        print()
        _status(f"Analyzing with {config.model} (mode: {mode.value})...")

    prompt = _new_build_review_prompt(context, language=language, mode=mode)
    ai = AIClient(config=config)
    review_text = ai.chat([
        {"role": "system", "content": "You are a precise, evidence-driven AI code reviewer."},
        {"role": "user", "content": prompt},
    ])

    if not quiet:
        _success("Analysis complete.")

    report_path = output or default_report_path(ref, fmt)
    report = render_report(
        ref=ref, pr=pr, files=file_infos, review_text=review_text,
        context_notes=context.notes, model=config.model, fmt=fmt, language=language,
    )
    write_report(report_path, report)

    if not quiet:
        print(f"\n{_Style.BOLD}=== AI Review Summary ==={_Style.RESET}")
        print(extract_console_summary(review_text))
        print(f"\n{_Style.GREEN}Report written to: {report_path}{_Style.RESET}")
    return report_path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AI-assisted code review for GitHub pull requests.",
    )
    parser.add_argument(
        "pr_url",
        help="GitHub PR URL, e.g. https://github.com/owner/repo/pull/123",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Report path. Defaults to reports/{owner}-{repo}-pr-{number}.{md|json}",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=20,
        help="Maximum changed files to include in AI context. Default: 20",
    )
    parser.add_argument(
        "--max-patch-chars",
        type=int,
        default=8000,
        help="Maximum characters per file patch. Default: 8000",
    )
    parser.add_argument(
        "--language",
        choices=["zh", "en"],
        default="zh",
        help="Report language. Default: zh",
    )
    parser.add_argument(
        "--mode",
        choices=[m.value for m in ReviewMode],
        default=ReviewMode.GENERAL.value,
        help="Review focus mode. Default: general",
    )
    parser.add_argument(
        "--format",
        choices=[f.value for f in OutputFormat],
        default=OutputFormat.MARKDOWN.value,
        help="Output format. Default: markdown",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress console output (useful for CI).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        run_review(
            pr_url=args.pr_url,
            output=args.output,
            max_files=args.max_files,
            max_patch_chars=args.max_patch_chars,
            language=args.language,
            mode=ReviewMode(args.mode),
            fmt=OutputFormat(args.format),
            quiet=args.quiet,
        )
    except AppError as exc:
        print(f"\n{_Style.RED}Error: {exc}{_Style.RESET}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
