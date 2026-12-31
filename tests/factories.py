"""Rows the tests build by hand."""

import uuid

from app.models.cv import CV
from app.models.file import File


def a_cv(
    user_id: uuid.UUID,
    name: str = "cv.pdf",
    *,
    key: str | None = None,
    size: int = 1024,
    **fields,
) -> CV:
    """A CV and its file. No content is stored."""
    file = File(
        user_id=user_id,
        original_name=name,
        size=size,
        mime_type="application/pdf",
        extension=".pdf",
        key=key or f"{user_id}/cv/{uuid.uuid4().hex}.pdf",
    )
    return CV(user_id=user_id, name=name, file=file, **fields)
