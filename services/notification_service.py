"""In-app notifications stored in PostgreSQL."""

from __future__ import annotations

from database import db
from models import Notification


def create_notification(
    *,
    user_id: int,
    title: str,
    message: str,
    category: str = "info",
    link_url: str | None = None,
) -> Notification:
    """Create a persistent notification record for a user."""
    notif = Notification(
        user_id=user_id,
        title=title[:160],
        message=message,
        category=category[:40],
        link_url=link_url,
    )
    db.session.add(notif)
    return notif


def get_unread_notification_count(user_id: int) -> int:
    """Return unread notification count for header badge."""
    return (
        db.session.query(Notification.id)
        .filter(Notification.user_id == user_id, Notification.is_read.is_(False))
        .count()
    )
