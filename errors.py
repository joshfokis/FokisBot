"""
Error handling module for FokisBot

Provides custom exception classes for structured error handling across the application.
"""

from typing import Optional


class ToolError(Exception):
    """Base exception for tool-related errors."""
    def __init__(self, message: str, tool_name: str = None, original_error: Exception = None):
        self.message = message
        self.tool_name = tool_name
        self.original_error = original_error
        super().__init__(self.message)

    def __str__(self):
        if self.tool_name:
            return f"[{self.tool_name}] {self.message}"
        return self.message


class SkillError(ToolError):
    """Base exception for skill-related errors."""
    def __init__(self, message: str, skill_name: str = None, original_error: Exception = None):
        super().__init__(message, skill_name or "skill", original_error)


class SkillNotFoundError(SkillError):
    """Raised when a skill is not found."""

    def __init__(self, skill_name: str):
        super().__init__(
            f"Skill not found: '{skill_name}'. Use /skills to list available skills.",
            skill_name
        )


class SkillExecutionError(SkillError):
    """Raised when a skill fails to execute."""

    def __init__(self, skill_name: str, original_error: Exception = None):
        super().__init__(
            f"Failed to execute skill '{skill_name}'. "
            f"Check if the skill implementation is valid and dependencies are installed.",
            skill_name,
            original_error
        )


class SkillTimeoutError(SkillError):
    """Raised when a skill execution times out."""

    def __init__(self, skill_name: str, timeout: int = 30):
        super().__init__(
            f"Skill '{skill_name}' timed out after {timeout} seconds. "
            f"The skill may be taking too long or stuck in a loop.",
            skill_name
        )


class PermissionError(ToolError):
    """Raised when a command requires permission but is denied."""

    def __init__(self, command: str, reason: str = "user"):
        super().__init__(
            f"Permission denied for command: '{command}'",
            "run_command"
        )
        self.command = command
        self.reason = reason


class CommandNotFoundError(ToolError):
    """Raised when a command is not recognized."""

    def __init__(self, command: str):
        super().__init__(
            f"Command not recognized: '{command}'. "
            f"Use /skills to see available commands.",
            "run_command"
        )
        self.command = command


class FileError(ToolError):
    """Base exception for file operation errors."""

    def __init__(self, message: str, path: str = None, original_error: Exception = None):
        super().__init__(message, "file", original_error)
        self.path = path


class FileNotFoundError(FileError):
    """Raised when a file is not found."""

    def __init__(self, path: str):
        super().__init__(
            f"File not found: '{path}'. Verify the path is correct.",
            path
        )


class PermissionDeniedError(FileError):
    """Raised when file access is denied."""

    def __init__(self, path: str, operation: str = "access"):
        super().__init__(
            f"Permission denied when {operation} '{path}'. "
            f"Check file/directory permissions.",
            path
        )


class FormatError(Exception):
    """Raised when data is in an unexpected format."""

    def __init__(self, message: str, field: str = None, expected: str = None):
        self.message = message
        self.field = field
        self.expected = expected
        super().__init__(self.message)

    def __str__(self):
        if self.field and self.expected:
            return f"Invalid format for '{self.field}': expected {self.expected}. {self.message}"
        return self.message


class ConfigurationError(Exception):
    """Raised when configuration is invalid or missing."""

    def __init__(self, message: str, key: str = None):
        self.message = message
        self.key = key
        super().__init__(self.message)

    def __str__(self):
        if self.key:
            return f"Configuration error for '{self.key}': {self.message}"
        return f"Configuration error: {self.message}"


def format_error(error: Exception) -> str:
    """
    Format an error for user-friendly display.

    Args:
        error: The exception that occurred

    Returns:
        A user-friendly error message
    """
    if isinstance(error, ToolError):
        return str(error)

    if isinstance(error, PermissionError):
        return f"Permission denied: {error.message}"

    if isinstance(error, FileNotFoundError):
        return f"File not found: {error.path}"

    if isinstance(error, SkillNotFoundError):
        return f"Skill not found: {error.skill_name}"

    if isinstance(error, SkillExecutionError):
        return f"Skill failed: {error.message}"

    if isinstance(error, SkillTimeoutError):
        return f"Skill timeout: {error.message}"

    if isinstance(error, CommandNotFoundError):
        return f"Unknown command: {error.command}"

    # Fallback for generic errors
    error_type = type(error).__name__
    message = str(error)

    # Don't expose internal details in production
    if "password" in message.lower() or "secret" in message.lower():
        return f"{error_type}: An internal error occurred. Please try again."

    return f"{error_type}: {message}"
