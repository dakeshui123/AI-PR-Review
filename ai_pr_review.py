#!/usr/bin/env python3
"""AI-assisted GitHub pull request review CLI.

Usage:
    python ai_pr_review.py https://github.com/owner/repo/pull/123
    python ai_pr_review.py https://github.com/owner/repo/pull/123 --mode security --format json
    python -m ai_pr_review https://github.com/owner/repo/pull/123
"""

from ai_pr_review.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
