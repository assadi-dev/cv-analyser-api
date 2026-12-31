"""
ORM models package.

Import all models here so Alembic can discover them.
"""

from app.models.analyse import Analyse
from app.models.auth_session import AuthSession
from app.models.candidature import Candidature
from app.models.candidature_status_event import CandidatureStatusEvent
from app.models.chat_conversation import ChatConversation
from app.models.chat_message import ChatMessage
from app.models.contact import Contact
from app.models.cv import CV
from app.models.file import File
from app.models.goal import Goal
from app.models.job_board import FavoriteJobBoard, JobBoard
from app.models.kanban import Kanban
from app.models.email_verification import EmailVerification
from app.models.password_reset import PasswordReset
from app.models.preference import Preference
from app.models.user import User

__all__ = [
    "User",
    "Preference",
    "CV",
    "File",
    "Candidature",
    "Contact",
    "Analyse",
    "ChatConversation",
    "ChatMessage",
    "Kanban",
    "CandidatureStatusEvent",
    "Goal",
    "AuthSession",
    "EmailVerification",
    "PasswordReset",
    "FavoriteJobBoard",
    "JobBoard",
]
