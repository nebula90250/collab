from dataclasses import dataclass


class AppError(Exception):
    """Base error mapped to a JSON response by the exception handler."""

    status_code = 400

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class NotFoundError(AppError):
    status_code = 404


class ForbiddenError(AppError):
    status_code = 403


class ConflictError(AppError):
    status_code = 409


class ChainError(AppError):
    """The chain rejected or failed to answer our request."""

    status_code = 502


@dataclass(slots=True)
class Notice:
    """A notification to create for a user after a state-changing call."""

    user_id: int
    message: str
