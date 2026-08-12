from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from landlens_v2.api.errors import UnauthorizedError
from landlens_v2.db.session import get_settings


def optional_identity(request: Request) -> str | None:
    """Read an identity asserted by a trusted, explicitly configured edge header.

    The application deliberately ignores all identity-like headers when no trusted header is
    configured. Deployments must prevent direct access to the API and make their edge remove any
    client-supplied value before inserting the authenticated subject.
    """
    header_name = get_settings().trusted_identity_header
    if header_name is None:
        return None
    subject = request.headers.get(header_name)
    if subject is None:
        return None
    subject = subject.strip()
    if not subject or len(subject) > 255 or any(ord(character) < 32 for character in subject):
        raise UnauthorizedError("Invalid authenticated identity")
    return subject


def require_identity(identity: Annotated[str | None, Depends(optional_identity)]) -> str:
    if identity is None:
        raise UnauthorizedError("Authentication required")
    return identity


OptionalIdentity = Annotated[str | None, Depends(optional_identity)]
RequiredIdentity = Annotated[str, Depends(require_identity)]
