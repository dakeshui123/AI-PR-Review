"""AI-assisted GitHub pull request review tool."""

from .cli import (
    AppError,
    DeepSeekClient,
    DeepSeekConfig,
    PullRequestRef,
    ReviewContext,
    build_arg_parser,
    build_review_context,
    build_review_prompt,
    default_report_path,
    extract_console_summary,
    fetch_github_json,
    fetch_pull_request,
    load_config,
    load_env_file,
    main,
    merged_env,
    parse_pr_url,
    render_markdown_report,
    run_review,
    write_report,
)

__version__ = "2.0.0"

__all__ = [
    "AppError",
    "DeepSeekClient",
    "DeepSeekConfig",
    "PullRequestRef",
    "ReviewContext",
    "build_arg_parser",
    "build_review_context",
    "build_review_prompt",
    "default_report_path",
    "extract_console_summary",
    "fetch_github_json",
    "fetch_pull_request",
    "load_config",
    "load_env_file",
    "main",
    "merged_env",
    "parse_pr_url",
    "render_markdown_report",
    "run_review",
    "write_report",
]
