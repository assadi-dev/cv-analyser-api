"""
The text read on first use is really kept, across commits and without the file.

The other CV text tests run inside a transaction that is always rolled back, so
they cannot tell "flushed" from "committed". This one uses real sessions, the
way successive requests do, and cleans up after itself.
"""

import uuid
from io import BytesIO

from fastapi import UploadFile
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.datastructures import Headers

from app.api.v1.cvs import upload_cv
from app.core.config import settings
from app.models.user import User
from app.repositories.cv_repo import CVRepository
from app.services.cv_service import CVService

CV_TEXT = "Jean Dupont, développeur Python, FastAPI, PostgreSQL."


async def test_text_read_on_first_use_survives_a_commit_and_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    user_id = None

    try:
        # A CV uploaded before the column existed: the file is there, no text.
        async with sessions() as s:
            user = User(email=f"durable-{uuid.uuid4()}@example.test", auth_provider="local", is_active=True)
            s.add(user)
            await s.flush()
            user_id = user.id
            content = CV_TEXT.encode()
            created = await upload_cv(
                file=UploadFile(
                    file=BytesIO(content), filename="cv.txt", size=len(content),
                    headers=Headers({"content-type": "text/plain"}),
                ),
                user_id=str(user_id),
                db=s,
            )
            cv = await CVRepository(s).get_by_id(created.id)
            assert cv is not None
            cv.extracted_text = None
            await s.commit()
            cv_id = created.id

        # First analysis on it: the file is read, and the analysis start commits.
        async with sessions() as s:
            assert await CVService(s).resolve_text(user_id, cv_id) == CV_TEXT
            await s.commit()

        # The file is gone: a later analysis can only work from what was kept.
        files = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert files, "the upload should be on disk"
        for path in files:
            path.unlink()

        async with sessions() as s:
            stored = await CVRepository(s).get_by_id(cv_id)
            assert stored is not None and stored.extracted_text == CV_TEXT
            assert await CVService(s).resolve_text(user_id, cv_id) == CV_TEXT
    finally:
        if user_id is not None:
            async with sessions() as s:
                await s.execute(delete(User).where(User.id == user_id))  # cascades to its CVs
                await s.commit()
        await engine.dispose()
