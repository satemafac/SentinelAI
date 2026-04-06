from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.models.base import Base, utcnow

if TYPE_CHECKING:
    from backend.models.run import Run


class Mission(Base):
    __tablename__ = "missions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    site_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    stop_condition: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    runs: Mapped[list["Run"]] = relationship(
        back_populates="mission",
        cascade="all, delete-orphan",
        order_by="Run.started_at.desc()",
    )
