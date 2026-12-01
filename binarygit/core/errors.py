"""Exception hierarchy. Every error raised to users derives from BinaryGitError
and carries a human-readable message that is safe to show in the UI."""


class BinaryGitError(Exception):
    code = "error"

    def to_dict(self) -> dict:
        return {"code": self.code, "message": str(self)}


class UnsupportedFormatError(BinaryGitError):
    code = "unsupported_format"


class CorruptFileError(BinaryGitError):
    code = "corrupt_file"


class PasswordProtectedError(BinaryGitError):
    code = "password_protected"


class UnsafeArchiveError(BinaryGitError):
    code = "unsafe_archive"


class GitError(BinaryGitError):
    code = "git_error"

    def __init__(self, message: str, stderr: str = "", returncode: int | None = None):
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode

    def to_dict(self) -> dict:
        d = super().to_dict()
        d["stderr"] = self.stderr
        return d


class MergeError(BinaryGitError):
    code = "merge_error"


class ValidationFailedError(BinaryGitError):
    code = "validation_failed"


class ConfirmationRequiredError(BinaryGitError):
    """Raised when an operation that modifies the repository was requested
    without explicit confirmation."""

    code = "confirmation_required"
