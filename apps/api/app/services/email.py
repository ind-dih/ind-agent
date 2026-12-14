"""Transactional email via the Resend HTTP API.

The API key and one-time codes are never logged. Templates are inline
(plain Aribhumi style, no button); no Resend template IDs are required.
"""
import logging

import httpx

from ..config import Settings, get_settings

logger = logging.getLogger(__name__)

RESEND_API_URL = 'https://api.resend.com/emails'


class EmailNotConfigured(Exception):
    """RESEND_API_KEY is empty; email sending is disabled."""


class EmailSendError(Exception):
    """Resend rejected/failed the send. Message carries status only."""


def _copy(purpose: str, code: str, ttl_minutes: int) -> tuple[str, str, str]:
    if purpose == 'reset':
        heading = 'Reset your password'
        intro = 'Use the code below to reset your Aribhumi password.'
        reason = "You're receiving this email because someone requested a password reset for Aribhumi."
    else:
        heading = 'Verify your email address'
        intro = 'Use the code below to finish signing up for Aribhumi.'
        reason = "You're receiving this email because someone used this address to sign up for Aribhumi."
    subject = f'Your Aribhumi code is {code}'
    text = (
        f'Your Aribhumi code is {code}; it expires in {ttl_minutes} minutes.\n\n'
        f"{intro}\n\n{code}\n\n"
        f'This code expires in {ttl_minutes} minutes.\n'
        "If you didn't request this, you can ignore this email.\n"
    )
    html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{subject}</title></head>
<body style="margin:0;padding:0;background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;">
<div style="display:none;max-height:0;overflow:hidden;">Your Aribhumi code is {code}; it expires in {ttl_minutes} minutes.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:40px 20px 48px;">
<table role="presentation" width="520" cellpadding="0" cellspacing="0" style="width:100%;max-width:520px;text-align:left;">
<tr><td>
<p style="margin:0 0 36px;font-size:16px;font-weight:600;color:#1d1d1f;">Aribhumi</p>
<h1 style="margin:0 0 14px;font-size:20px;font-weight:600;line-height:26px;color:#1d1d1f;">{heading}</h1>
<p style="margin:0 0 22px;font-size:15px;line-height:23px;color:#333336;">{intro}</p>
<p style="margin:0 0 22px;font-size:32px;font-weight:600;letter-spacing:4px;color:#1d1d1f;">{code}</p>
<p style="margin:0 0 14px;font-size:15px;line-height:23px;color:#333336;">This code expires in {ttl_minutes} minutes.</p>
<p style="margin:0;font-size:15px;line-height:23px;color:#333336;">If you didn't request this, you can ignore this email.</p>
<p style="margin:36px 0 0;font-size:12px;line-height:18px;color:#86868b;">{reason}</p>
</td></tr></table></td></tr></table></body></html>"""
    return subject, html, text


async def send_code_email(to: str, code: str, purpose: str,
                          settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    if not settings.resend_api_key:
        raise EmailNotConfigured('RESEND_API_KEY is not configured')
    subject, html, text = _copy(purpose, code, settings.email_code_ttl_minutes)
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                RESEND_API_URL,
                headers={'Authorization': f'Bearer {settings.resend_api_key}'},
                json={
                    'from': settings.email_from,
                    'to': [to],
                    'subject': subject,
                    'html': html,
                    'text': text,
                },
            )
    except httpx.HTTPError as exc:
        raise EmailSendError(f'Resend request failed: {type(exc).__name__}') from None
    if resp.status_code >= 400:
        # Status only: response bodies/headers are never logged with secrets.
        raise EmailSendError(f'Resend returned HTTP {resp.status_code}')
