"""Data models for the AI PR review tool."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ReviewMode(str, Enum):
    """Review focus mode."""

    GENERAL = "general"
    SECURITY = "security"
    PERFORMANCE = "performance"


class OutputFormat(str, Enum):
    """Report output format."""

    MARKDOWN = "markdown"
    JSON = "json"


@dataclass(frozen=True)
class PullRequestRef:
    """Parsed GitHub PR reference."""

    owner: str
    repo: str
    number: int

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass(frozen=True)
class AIConfig:
    """AI provider configuration."""

    api_key: str
    model: str
    base_url: str

    @property
    def chat_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/chat/completions"


@dataclass(frozen=True)
class ReviewContext:
    """Prepared context ready for AI analysis."""

    text: str
    notes: list[str]


@dataclass
class FileInfo:
    """Normalized changed-file information."""

    filename: str
    status: str
    additions: int
    deletions: int
    changes: int
    patch: str
    language: str = ""

    @property
    def is_test_file(self) -> bool:
        name = self.filename.lower()
        return "test" in name or name.endswith("_test") or name.startswith("test_")

    @property
    def is_config_file(self) -> bool:
        name = self.filename.lower()
        return any(
            name.endswith(ext)
            for ext in (".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env")
        ) or name in ("makefile", "dockerfile", ".gitignore")


@dataclass
class ReviewResult:
    """Structured review result."""

    summary: str = ""
    risk_level: str = ""
    high_risk_items: list[dict] = field(default_factory=list)
    file_suggestions: list[dict] = field(default_factory=list)
    test_suggestions: str = ""
    false_positive_notes: str = ""
    raw_text: str = ""
