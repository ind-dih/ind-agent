import uuid
from datetime import datetime
from sqlalchemy import String, DateTime, Integer, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column
from ..database import Base


class EmailCode(Base):
    """Single-use email verification / password-reset code (stored hashed)."""
    __tablename__ = 'email_codes'
    __table_args__ = (
        Index('ix_email_codes_email_purpose', 'email', 'purpose'),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)  # 'verify' | 'reset'
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey('users.id', ondelete='CASCADE'), nullable=True, index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0', nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
