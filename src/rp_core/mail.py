# SPDX-License-Identifier: AGPL-3.0-only
"""Cloudflare Email Sending helpers shared by alerts and audit digests."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


def cf_mail_address(value: str, default_name: str) -> dict:
    """Cloudflare Email Sending REST API 的地址对象：``{"address": ..., "name": ...}``。"""
    text = (value or "").strip()
    if "<" in text and ">" in text:
        name, rest = text.split("<", 1)
        address = rest.split(">", 1)[0].strip()
        name = name.strip().strip('"')
        return {"address": address, "name": name or default_name}
    return {"address": text, "name": default_name}


def cf_mail_configured() -> bool:
    return all(
        (os.environ.get(name) or "").strip()
        for name in ("CF_ACCOUNT_ID", "CF_EMAIL_TOKEN", "CF_EMAIL_FROM", "CF_EMAIL_TO")
    )


def send_cf_email(
    *,
    from_name: str,
    subject: str,
    body: str,
    html: str | None = None,
    to_name: str = "大小姐",
    timeout: int = 20,
) -> dict:
    """Send one message through Cloudflare Email Sending.

    ``text`` is always sent. When ``html`` is provided, Cloudflare builds a
    multipart/alternative message so clients that support HTML can render it and
    everything else falls back to the complete plain-text body.

    Both ends are objects so the display name is carried in the envelope header:
    ``From: <from_name> <CF_EMAIL_FROM>`` and ``To: <to_name> <CF_EMAIL_TO>``.
    """
    account = (os.environ.get("CF_ACCOUNT_ID") or "").strip()
    token = (os.environ.get("CF_EMAIL_TOKEN") or "").strip()
    sender = (os.environ.get("CF_EMAIL_FROM") or "").strip()
    recipient = (os.environ.get("CF_EMAIL_TO") or "").strip()
    if not (account and token and sender and recipient):
        raise RuntimeError("Cloudflare email settings are incomplete.")
    message = {
        "to": cf_mail_address(recipient, to_name),
        "from": cf_mail_address(sender, from_name),
        "subject": subject,
        "text": body,
    }
    if html:
        message["html"] = html
    payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{account}/email/sending/send",
        data=payload,
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed Cloudflare HTTPS URL
            raw = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Cloudflare Email Sending HTTP {error.code}: {detail}") from error
    try:
        result = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if isinstance(result, dict) and result.get("success") is False:
        errors = result.get("errors") or []
        raise RuntimeError(f"Cloudflare Email Sending rejected the message: {errors}")
    return result if isinstance(result, dict) else {}
