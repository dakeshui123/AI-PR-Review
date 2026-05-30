"""Report generation in Markdown and JSON formats."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .models import FileInfo, OutputFormat, PullRequestRef


def default_report_path(ref: PullRequestRef, fmt: OutputFormat = OutputFormat.MARKDOWN) -> Path:
    ext = "json" if fmt == OutputFormat.JSON else "md"
    return Path("reports") / f"{ref.owner}-{ref.repo}-pr-{ref.number}.{ext}"


def render_report(
    *,
    ref: PullRequestRef,
    pr: dict,
    files: list[FileInfo],
    review_text: str,
    context_notes: list[str],
    model: str,
    fmt: OutputFormat = OutputFormat.MARKDOWN,
    language: str = "zh",
) -> str:
    """Render a review report in the requested format."""
    if fmt == OutputFormat.JSON:
        return _render_json(ref, pr, files, review_text, context_notes, model)
    return _render_markdown(ref, pr, files, review_text, context_notes, model, language)


def _render_markdown(
    ref: PullRequestRef,
    pr: dict,
    files: list[FileInfo],
    review_text: str,
    context_notes: list[str],
    model: str,
    language: str,
) -> str:
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    additions = sum(fi.additions for fi in files)
    deletions = sum(fi.deletions for fi in files)
    changed_files = "\n".join(
        f"- `{fi.filename}`: +{fi.additions}/-{fi.deletions}, {fi.changes} changes"
        for fi in files
    )
    boundary = "\n".join(f"- {n}" for n in context_notes) or "- No truncation or file limit applied."

    if language == "zh":
        headings = {
            "title": f"# AI PR Review: {ref.slug}",
            "info": "## PR 基本信息",
            "files": "## 变更文件",
            "review": "## AI Review",
            "boundary": "## AI 分析边界与置信度说明",
            "disclaimer": "- 本工具为辅助分析，不是审批门禁；重要发现请结合完整代码库和测试验证。",
        }
    else:
        headings = {
            "title": f"# AI PR Review: {ref.slug}",
            "info": "## PR Info",
            "files": "## Changed Files",
            "review": "## AI Review",
            "boundary": "## Analysis Boundary & Confidence Notes",
            "disclaimer": "- This tool is an assistant, not an approval gate; verify important findings against the codebase and tests.",
        }

    return "\n".join([
        headings["title"],
        "",
        headings["info"],
        f"- Title: {pr.get('title', '')}",
        f"- URL: {pr.get('html_url', '')}",
        f"- Author: {pr.get('user', {}).get('login', '<unknown>')}",
        f"- Branch: `{pr.get('base', {}).get('ref', '<unknown>')}` <- `{pr.get('head', {}).get('ref', '<unknown>')}`",
        f"- Changed files: {len(files)}",
        f"- Line stats: +{additions}/-{deletions}",
        f"- Model: `{model}`",
        f"- Generated at: {generated_at}",
        "",
        headings["files"],
        changed_files or "- No changed files returned by GitHub.",
        "",
        headings["review"],
        review_text.strip(),
        "",
        headings["boundary"],
        boundary,
        headings["disclaimer"],
        "",
    ])


def _render_json(
    ref: PullRequestRef,
    pr: dict,
    files: list[FileInfo],
    review_text: str,
    context_notes: list[str],
    model: str,
) -> str:
    """Render a structured JSON report suitable for CI/CD integration."""
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    additions = sum(fi.additions for fi in files)
    deletions = sum(fi.deletions for fi in files)

    report = {
        "tool": "ai-pr-review",
        "version": "2.0.0",
        "generated_at": generated_at,
        "pr": {
            "owner": ref.owner,
            "repo": ref.repo,
            "number": ref.number,
            "title": pr.get("title", ""),
            "url": pr.get("html_url", ""),
            "author": pr.get("user", {}).get("login", ""),
            "base_branch": pr.get("base", {}).get("ref", ""),
            "head_branch": pr.get("head", {}).get("ref", ""),
        },
        "stats": {
            "changed_files": len(files),
            "additions": additions,
            "deletions": deletions,
        },
        "model": model,
        "files": [
            {
                "filename": fi.filename,
                "status": fi.status,
                "additions": fi.additions,
                "deletions": fi.deletions,
                "changes": fi.changes,
                "language": fi.language,
                "is_test": fi.is_test_file,
                "is_config": fi.is_config_file,
            }
            for fi in files
        ],
        "analysis_boundary": context_notes,
        "review": review_text.strip(),
    }
    return json.dumps(report, ensure_ascii=False, indent=2)


def write_report(path: Path, content: str) -> None:
    """Write report content to disk, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def extract_console_summary(review_text: str, *, max_lines: int = 24) -> str:
    """Extract a brief summary for console display."""
    lines = [line.rstrip() for line in review_text.strip().splitlines() if line.strip()]
    return "\n".join(lines[:max_lines])
