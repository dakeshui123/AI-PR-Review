"""Application-specific exceptions."""


class AppError(Exception):
    """User-facing error with an actionable message."""


class ConfigError(AppError):
    """Configuration-related error (missing key, invalid value)."""


class GitHubError(AppError):
    """GitHub API error with status code."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AIProviderError(AppError):
    """AI provider API error."""


class NetworkError(AppError):
    """Network connectivity error."""
