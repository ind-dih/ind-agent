"""Resend email verification + password reset tests. Sender is mocked."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models.email_code import EmailCode
from app.routers.auth import get_email_sender


@pytest.fixture
def sent(client):
    from app.main import app
    captured: list[dict] = []

    async def fake_sender(to: str, code: str, purpose: str) -> None:
        captured.append({'to': to, 'code': code, 'purpose': purpose})

    app.dependency_overrides[get_email_sender] = lambda: fake_sender
    yield captured
    app.dependency_overrides.pop(get_email_sender, None)


@pytest.fixture
def settings_override(client):
    # Depend on client so its get_settings cache_clear happens first.
    settings = get_settings()
    original = {
        'email_code_resend_cooldown_seconds': settings.email_code_resend_cooldown_seconds,
        'email_code_max_per_hour': settings.email_code_max_per_hour,
        'email_code_max_attempts': settings.email_code_max_attempts,
    }
    yield settings
    for key, value in original.items():
        setattr(settings, key, value)


async def _register(client, email='user@example.com', password='Password1!'):
    resp = await client.post('/api/auth/register', json={
        'name': 'Test User', 'email': email, 'password': password,
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_register_sends_verification_code(client, sent):
    data = await _register(client)
    assert data['email_verification_required'] is True
    assert data['user']['is_verified'] is False
    assert len(sent) == 1
    assert sent[0]['to'] == 'user@example.com'
    assert sent[0]['purpose'] == 'verify'
    assert len(sent[0]['code']) == 6 and sent[0]['code'].isdigit()


@pytest.mark.asyncio
async def test_code_stored_hashed_not_plaintext(client, sent, db_session):
    await _register(client)
    code = sent[0]['code']
    rows = (await db_session.execute(select(EmailCode))).scalars().all()
    assert len(rows) == 1
    assert rows[0].code_hash != code
    assert code not in rows[0].code_hash
    assert len(rows[0].code_hash) == 64


@pytest.mark.asyncio
async def test_verify_email_success_and_single_use(client, sent):
    data = await _register(client)
    code = sent[0]['code']
    resp = await client.post('/api/auth/verify-email',
                             json={'email': 'user@example.com', 'code': code})
    assert resp.status_code == 200, resp.text
    me = await client.get('/api/auth/me',
                          headers={'Authorization': f"Bearer {data['token']}"})
    assert me.json()['is_verified'] is True
    # single-use: same code again fails generically
    resp = await client.post('/api/auth/verify-email',
                             json={'email': 'user@example.com', 'code': code})
    assert resp.status_code == 400
    assert resp.json()['detail'] == 'Invalid or expired code'


@pytest.mark.asyncio
async def test_verify_wrong_code_generic(client, sent):
    await _register(client)
    wrong = '000000' if sent[0]['code'] != '000000' else '111111'
    resp = await client.post('/api/auth/verify-email',
                             json={'email': 'user@example.com', 'code': wrong})
    assert resp.status_code == 400
    # unknown email gets the identical response
    resp2 = await client.post('/api/auth/verify-email',
                              json={'email': 'ghost@example.com', 'code': wrong})
    assert resp2.status_code == 400
    assert resp2.json() == resp.json()


@pytest.mark.asyncio
async def test_expired_code_rejected(client, sent, db_session):
    await _register(client)
    code = sent[0]['code']
    row = (await db_session.execute(select(EmailCode))).scalar_one()
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db_session.commit()
    resp = await client.post('/api/auth/verify-email',
                             json={'email': 'user@example.com', 'code': code})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_attempt_lockout(client, sent, settings_override):
    settings_override.email_code_max_attempts = 3
    await _register(client)
    code = sent[0]['code']
    wrong = '000000' if code != '000000' else '111111'
    for _ in range(3):
        resp = await client.post('/api/auth/verify-email',
                                 json={'email': 'user@example.com', 'code': wrong})
        assert resp.status_code == 400
    # even the correct code is now locked out
    resp = await client.post('/api/auth/verify-email',
                             json={'email': 'user@example.com', 'code': code})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_resend_cooldown(client, sent):
    await _register(client)
    resp = await client.post('/api/auth/resend-verification',
                             json={'email': 'user@example.com'})
    assert resp.status_code == 200
    assert len(sent) == 1  # cooldown blocked the second send


@pytest.mark.asyncio
async def test_hourly_cap(client, sent, settings_override):
    settings_override.email_code_resend_cooldown_seconds = 0
    settings_override.email_code_max_per_hour = 2
    await _register(client)  # send 1
    await client.post('/api/auth/resend-verification',
                      json={'email': 'user@example.com'})  # send 2
    resp = await client.post('/api/auth/resend-verification',
                             json={'email': 'user@example.com'})  # capped
    assert resp.status_code == 200
    assert len(sent) == 2
    # newest code invalidates the previous one
    old_code, new_code = sent[0]['code'], sent[1]['code']
    if old_code != new_code:
        resp = await client.post('/api/auth/verify-email',
                                 json={'email': 'user@example.com', 'code': old_code})
        assert resp.status_code == 400
    resp = await client.post('/api/auth/verify-email',
                             json={'email': 'user@example.com', 'code': new_code})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_forgot_password_enumeration_safe(client, sent):
    await _register(client)
    sent.clear()
    known = await client.post('/api/auth/forgot-password',
                              json={'email': 'user@example.com'})
    unknown = await client.post('/api/auth/forgot-password',
                                json={'email': 'ghost@example.com'})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert len(sent) == 1
    assert sent[0]['purpose'] == 'reset'
    # resend-verification is equally generic for unknown emails
    resp = await client.post('/api/auth/resend-verification',
                             json={'email': 'ghost@example.com'})
    assert resp.status_code == 200
    assert resp.json() == known.json()
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_reset_password_flow(client, sent):
    await _register(client)
    sent.clear()
    await client.post('/api/auth/forgot-password',
                      json={'email': 'user@example.com'})
    code = sent[0]['code']

    wrong = '000000' if code != '000000' else '111111'
    resp = await client.post('/api/auth/reset-password', json={
        'email': 'user@example.com', 'code': wrong, 'new_password': 'NewPassword1!',
    })
    assert resp.status_code == 400

    resp = await client.post('/api/auth/reset-password', json={
        'email': 'user@example.com', 'code': code, 'new_password': 'NewPassword1!',
    })
    assert resp.status_code == 200, resp.text

    old = await client.post('/api/auth/login', json={
        'email': 'user@example.com', 'password': 'Password1!',
    })
    assert old.status_code == 401
    new = await client.post('/api/auth/login', json={
        'email': 'user@example.com', 'password': 'NewPassword1!',
    })
    assert new.status_code == 200

    # code reuse fails
    resp = await client.post('/api/auth/reset-password', json={
        'email': 'user@example.com', 'code': code, 'new_password': 'AnotherPass1!',
    })
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_register_without_resend_key_still_works(client):
    # No sender override and no RESEND_API_KEY in test env: best-effort send.
    data = await _register(client, email='nokey@example.com')
    assert data['email_verification_required'] is True
    login = await client.post('/api/auth/login', json={
        'email': 'nokey@example.com', 'password': 'Password1!',
    })
    assert login.status_code == 200  # unverified login allowed by default
