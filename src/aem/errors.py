"""The one error type used for every admin-facing failure.

The admin site promises to be explicit about errors: say *what* failed and
*why*. Every validation problem in :mod:`aem.ops`, every bad upload in
:mod:`aem.media` and every storage conflict in :mod:`aem.storage` raises an
:class:`AdminError`. The API turns it into a JSON response, and the admin UI
shows the code, message and details verbatim.
"""

from __future__ import annotations

from typing import Any


class AdminError(Exception):
    """A failure the admin user should see, with an HTTP status to send.

    Args:
        code: Short machine-readable identifier, e.g. ``"name_taken"``.
            Stable across releases so the guides can explain each one.
        message: One human sentence saying what failed and why.
        status: HTTP status the API responds with (400 bad input, 403 not
            allowed, 404 not found, 409 conflict with current data).
        details: Optional extra facts (e.g. the list of wrestlers still using
            a category) that the UI shows under the message.
    """

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        """The JSON body the API returns: ``{"error": {...}}``."""
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            body["details"] = self.details
        return {"error": body}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid only
        return f"AdminError({self.code!r}, {self.message!r}, status={self.status})"


def not_found(kind: str, ident: str) -> AdminError:
    """Shorthand for "the thing you asked about does not exist (any more)"."""
    return AdminError(
        f"{kind}_not_found",
        f"No {kind} with id '{ident}' exists. It may have been removed by "
        "someone else; reload the page and try again.",
        status=404,
        details={"id": ident},
    )
