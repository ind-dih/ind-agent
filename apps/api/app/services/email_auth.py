"""One-time email codes: hashed at rest, expiring, single-use, rate-limited.

Limits are per email+purpose, enforced from the email_codes table
(cooldown between sends + hourly cap). Per-IP limiting is left to the
global rate-limit middleware; that is a known limitation.
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings, get_settings
from ..models.email_code import EmailCode

PURPOSE_VERIFY = 'verify'
PURPOSE_RESET = 'reset'


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    # SQLite returns naive datetimes; stored values are always UTC.
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def hash_code(email: str, purpose: str, code: str, settings: Settings) -> str:
    key = hashlib.sha256(f'{settings.jwt_secret}:email-code'.encode()).digest()
    msg = f'{purpose}:{email}:{code}'.encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


async def issue_code(db: AsyncSession, email: str, purpose: str,
                     user_id: str | None,
                     settings: Settings | None = None) -> str | None:
    """Create a new code, or return None when cooldown/hourly cap blocks it.

    A new code invalidates every previous unconsumed code for the same
    email+purpose.
    """
    settings = settings or get_settings()
    email = normalize_email(email)
    now = _now()

    latest = await db.execute(
        select(EmailCode)
        .where(EmailCode.email == email, EmailCode.purpose == purpose)
        .order_by(EmailCode.created_at.desc())
        .limit(1)
    )
    latest = latest.scalar_one_or_none()
    if latest is not None:
        elapsed = (now - _aware(latest.created_at)).total_seconds()
        if elapsed < settings.email_code_resend_cooldown_seconds:
            return None

    hour_ago = now - timedelta(hours=1)
    count = await db.execute(
        select(func.count()).select_from(EmailCode).where(
            EmailCode.email == email,
            EmailCode.purpose == purpose,
            EmailCode.created_at >= hour_ago,
        )
    )
    if count.scalar_one() >= settings.email_code_max_per_hour:
        return None

    await db.execute(
        update(EmailCode)
        .where(
            EmailCode.email == email,
            EmailCode.purpose == purpose,
            EmailCode.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )

    code = f'{secrets.randbelow(1_000_000):06d}'
    db.add(EmailCode(
        email=email,
        purpose=purpose,
        code_hash=hash_code(email, purpose, code, settings),
        user_id=user_id,
        attempts=0,
        expires_at=now + timedelta(minutes=settings.email_code_ttl_minutes),
        created_at=now,
    ))
    await db.flush()
    return code


async def verify_code(db: AsyncSession, email: str, purpose: str, code: str,
                      settings: Settings | None = None) -> EmailCode | None:
    """Consume the code if valid. Any failure returns None (generic to caller)."""
    settings = settings or get_settings()
    email = normalize_email(email)
    now = _now()

    result = await db.execute(
        select(EmailCode)
        .where(
            EmailCode.email == email,
            EmailCode.purpose == purpose,
            EmailCode.consumed_at.is_(None),
        )
        .order_by(EmailCode.created_at.desc())
        .limit(1)
    )
    row = result.scalar_one_or_none()
    if row is None:
        return None
    if _aware(row.expires_at) <= now:
        return None
    if row.attempts >= settings.email_code_max_attempts:
        return None

    expected = hash_code(email, purpose, code.strip(), settings)
    if not hmac.compare_digest(expected, row.code_hash):
        row.attempts += 1
        # Commit now: the caller raises a 400, which would otherwise roll
        # back the attempt increment in get_db.
        await db.commit()
        return None

    row.consumed_at = now
    await db.flush()
    return row


async def invalidate_codes(db: AsyncSession, email: str, purpose: str) -> None:
    await db.execute(
        update(EmailCode)
        .where(
            EmailCode.email == normalize_email(email),
            EmailCode.purpose == purpose,
            EmailCode.consumed_at.is_(None),
        )
        .values(consumed_at=_now())
    )
    await db.flush()
