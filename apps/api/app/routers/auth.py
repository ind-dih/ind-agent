import logging
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, HTTPException, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from ..config import get_settings
from ..database import get_db
from ..models.user import User
from ..schemas.auth import (
    RegisterRequest, LoginRequest, AuthResponse, UserOut,
    VerifyEmailRequest, EmailOnlyRequest, ResetPasswordRequest, MessageResponse,
)
from ..services.email import send_code_email
from ..services.email_auth import (
    PURPOSE_RESET, PURPOSE_VERIFY, invalidate_codes, issue_code,
    normalize_email, verify_code,
)
from ..utils.auth import hash_password, verify_password, create_access_token, get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix='/api/auth', tags=['auth'])

GENERIC_CODE_MESSAGE = 'If an account exists for that email, a code has been sent.'
INVALID_CODE = 'Invalid or expired code'

EmailSender = Callable[[str, str, str], Awaitable[None]]


def get_email_sender() -> EmailSender:
    """Injectable sender seam (tests override this dependency)."""
    return send_code_email


async def _find_user(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(
        select(User).where(User.email == normalize_email(email), User.is_active == True)  # noqa: E712
    )
    return result.scalar_one_or_none()


async def _send_code(db: AsyncSession, user: User, purpose: str,
                     sender: EmailSender) -> bool:
    """Issue + send a code. Best-effort: failures never leak to the caller."""
    code = await issue_code(db, user.email, purpose, user.id)
    if code is None:  # cooldown / hourly cap
        return False
    try:
        await sender(user.email, code, purpose)
    except Exception as exc:  # not configured / provider error
        logger.warning('email code send failed (%s): %s', purpose, type(exc).__name__)
        return False
    return True


@router.post('/register', response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, db: AsyncSession = Depends(get_db),
                   sender: EmailSender = Depends(get_email_sender)):
    email = normalize_email(payload.email)
    existing = await db.execute(select(User).where(User.email == email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Email already registered')

    user = User(
        name=payload.name,
        email=email,
        hashed_password=hash_password(payload.password),
        is_verified=False,
    )
    db.add(user)
    await db.flush()
    await _send_code(db, user, PURPOSE_VERIFY, sender)
    token = create_access_token({'sub': user.id})
    return AuthResponse(
        user=UserOut.model_validate(user),
        token=token,
        email_verification_required=True,
    )


@router.post('/login', response_model=AuthResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)):
    user = await _find_user(db, payload.email)
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Invalid credentials')
    if get_settings().email_require_verified and not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Email not verified',
        )
    token = create_access_token({'sub': user.id})
    return AuthResponse(
        user=UserOut.model_validate(user),
        token=token,
        email_verification_required=not user.is_verified,
    )


@router.post('/verify-email', response_model=MessageResponse)
async def verify_email(payload: VerifyEmailRequest, db: AsyncSession = Depends(get_db)):
    user = await _find_user(db, payload.email)
    row = None
    if user is not None:
        row = await verify_code(db, payload.email, PURPOSE_VERIFY, payload.code)
    if user is None or row is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_CODE)
    user.is_verified = True
    await db.flush()
    return MessageResponse(message='Email verified.')


@router.post('/resend-verification', response_model=MessageResponse)
async def resend_verification(payload: EmailOnlyRequest,
                              db: AsyncSession = Depends(get_db),
                              sender: EmailSender = Depends(get_email_sender)):
    user = await _find_user(db, payload.email)
    if user is not None and not user.is_verified:
        await _send_code(db, user, PURPOSE_VERIFY, sender)
    return MessageResponse(message=GENERIC_CODE_MESSAGE)


@router.post('/forgot-password', response_model=MessageResponse)
async def forgot_password(payload: EmailOnlyRequest,
                          db: AsyncSession = Depends(get_db),
                          sender: EmailSender = Depends(get_email_sender)):
    user = await _find_user(db, payload.email)
    if user is not None:
        await _send_code(db, user, PURPOSE_RESET, sender)
    return MessageResponse(message=GENERIC_CODE_MESSAGE)


@router.post('/reset-password', response_model=MessageResponse)
async def reset_password(payload: ResetPasswordRequest,
                         db: AsyncSession = Depends(get_db)):
    user = await _find_user(db, payload.email)
    row = None
    if user is not None:
        row = await verify_code(db, payload.email, PURPOSE_RESET, payload.code)
    if user is None or row is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_CODE)
    user.hashed_password = hash_password(payload.new_password)
    await invalidate_codes(db, payload.email, PURPOSE_RESET)
    await db.flush()
    return MessageResponse(message='Password updated.')


@router.get('/me', response_model=UserOut)
async def me(current_user: User = Depends(get_current_user)):
    return UserOut.model_validate(current_user)
