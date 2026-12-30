"""Hand one message to Gmail over SMTP with TLS, from the owner's address to that same address."""

import smtplib
import ssl
from email.message import EmailMessage

SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
TIMEOUT_SECONDS = 30
REFUSALS = (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError)


def send_message(message: EmailMessage, address: str, app_password: str) -> tuple[str, str | None]:
    """`accepted`, `rejected` or `uncertain`, and the kind of error. Its text can hold the address, so it is not kept.

    Accepted means that Gmail took the message, not that it arrived.
    """
    outcome = "rejected"  # Until the message is on its way, nothing can have been sent.
    try:
        with smtplib.SMTP_SSL(
            SMTP_HOST, SMTP_PORT, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context()
        ) as server:
            server.login(address, app_password)
            outcome = "uncertain"
            server.send_message(message)
            outcome = "accepted"  # A connection that fails after this changes nothing.
    except REFUSALS as error:
        return "rejected", type(error).__name__
    except (smtplib.SMTPException, OSError, ValueError) as error:  # A password that is not ASCII is a ValueError.
        return outcome, type(error).__name__
    return outcome, None
