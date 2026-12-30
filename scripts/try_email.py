"""
Sends one of the e-mails with sample values, to check the SMTP settings or the look.

Usage: uv run python scripts/try_email.py <address> [kind]
Kinds: verification (default), password_reset, password_changed, account_ready.
Without SMTP_HOST, the e-mail is written to the "mails" folder.
"""

import asyncio
import sys
from datetime import UTC, datetime

from app.services.mail_service import MailService

URL = "https://example.com/essai"


async def main(to: str, kind: str = "verification") -> bool:
    mails = MailService()
    if kind == "password_changed":
        return await mails.send_password_changed(to, "Camille", URL, datetime.now(UTC))
    send = {
        "verification": mails.send_verification,
        "password_reset": mails.send_password_reset,
        "account_ready": mails.send_account_ready,
    }[kind]
    return await send(to, "Camille", URL)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(0 if asyncio.run(main(*sys.argv[1:])) else 1)
