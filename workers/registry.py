from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.db.models import Job

JobHandler = Callable[[Session, Job], None]


class JobHandlerRegistrationError(ValueError):
    """Raised when registering an invalid or duplicate job handler."""


class JobHandlerNotFoundError(LookupError):
    """Raised when no handler is registered for a requested job type."""


class JobRegistry:
    """In-memory mapping from job type names to synchronous handler callables."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(
        self,
        job_type: str,
        handler: JobHandler,
        *,
        replace: bool = False,
    ) -> None:
        normalized_type = job_type.strip()
        if not normalized_type:
            raise JobHandlerRegistrationError("job_type must be a non-empty string.")
        if normalized_type in self._handlers and not replace:
            raise JobHandlerRegistrationError(
                f"Handler already registered for job type: {normalized_type!r}"
            )
        self._handlers[normalized_type] = handler

    def handler(
        self,
        job_type: str,
        *,
        replace: bool = False,
    ) -> Callable[[JobHandler], JobHandler]:
        def decorator(func: JobHandler) -> JobHandler:
            self.register(job_type, func, replace=replace)
            return func

        return decorator

    def lookup(self, job_type: str) -> JobHandler | None:
        return self._handlers.get(job_type)

    def get(self, job_type: str) -> JobHandler:
        found = self.lookup(job_type)
        if found is None:
            raise JobHandlerNotFoundError(f"No handler registered for job type: {job_type!r}")
        return found

    def registered_types(self) -> frozenset[str]:
        return frozenset(self._handlers.keys())
