"""
Sending emails with the SMTP server of the settings (see :func:`service.effective.email_settings`).

Django's SMTP backend sends the emails (``settings.EMAIL_BACKEND``; the test runner replaces it with the in-memory
backend). The settings are read for every email, so a change on the admin settings page applies to the next one.

:func:`send` sends in a thread of its own: a request never waits for the SMTP server, and it takes about as long
whether an email is sent or not, which does not tell whether an account exists. Failures are logged.
:func:`send_now` sends at once and raises, for the test email of the settings page.

The links in the emails start with ``settings.KRAKEN_BASE_URL`` (see :func:`absolute_url`).
"""

import logging
import threading
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.http import HttpRequest

from service import effective

logger = logging.getLogger(__name__)


def is_configured(config: dict[str, Any] | None = None) -> bool:
    """
    Return whether emails can be sent: an SMTP server and a sender are set.

    Parameters
    ----------
    config: dict or None, default=None
        The settings, see :func:`service.effective.email_settings`. The effective ones if None.
    """
    config = effective.email_settings() if config is None else config
    return bool(config["host"] and config["sender"])


def _message(config: dict[str, Any], to: str, subject: str, body: str) -> EmailMessage:
    """Build the email, with a connection to the SMTP server of `config`."""
    connection = get_connection(
        host=config["host"],
        port=config["port"],
        username=config["username"] or "",
        password=config["password"] or "",
        use_tls=config["security"] == "STARTTLS",
        use_ssl=config["security"] == "SSL",
        timeout=config["timeout"],
    )
    return EmailMessage(subject, body, from_email=config["sender"], to=[to], connection=connection)


def send_now(to: str, subject: str, body: str, config: dict[str, Any] | None = None) -> None:
    """
    Send an email at once.

    Parameters
    ----------
    to: str
        The address of the recipient.
    subject, body: str
        The subject and the plain text.
    config: dict or None, default=None
        The settings, see :func:`service.effective.email_settings`. The effective ones if None.

    Raises
    ------
    ValueError
        If no SMTP server or no sender is set.
    Exception
        Whatever the SMTP backend raises, e.g. :class:`smtplib.SMTPException` or :class:`OSError`.
    """
    config = effective.email_settings() if config is None else config
    if not is_configured(config):
        raise ValueError("Set the SMTP server and the sender first.")
    _message(config, to, subject, body).send()


def run_in_background(function: Callable[[], None]) -> threading.Thread:
    """Run a function in a daemon thread and return the thread."""
    thread = threading.Thread(target=function, name="kraken-mail", daemon=True)
    thread.start()
    return thread


def send(to: str, subject: str, body: str) -> bool:
    """
    Send an email in the background, see the module docstring.

    Parameters
    ----------
    to: str
        The address of the recipient.
    subject, body: str
        The subject and the plain text.

    Returns
    -------
    bool
        False if no SMTP server or no sender is set, so that nothing is sent. Whether the email reached the server is
        only logged.
    """
    config = effective.email_settings()
    if not is_configured(config):
        logger.warning("Cannot send the email %r: no SMTP server or no sender is set.", subject)
        return False
    message = _message(config, to, subject, body)

    def deliver() -> None:
        try:
            message.send()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("Cannot send the email %r: %s: %s", subject, type(exc).__name__, exc)
        else:
            logger.info("Sent the email %r.", subject)

    run_in_background(deliver)
    return True


def absolute_url(request: HttpRequest, path: str) -> str:
    """
    Return the URL of a path of the web interface for an email.

    Parameters
    ----------
    request: HttpRequest
        The request. Its host is used if ``settings.KRAKEN_BASE_URL`` is not set; Django checks it against
        ``ALLOWED_HOSTS``.
    path: str
        An absolute path, e.g. from :func:`django.urls.reverse`.

    Returns
    -------
    str
        The URL.
    """
    base: str | None = settings.KRAKEN_BASE_URL
    if base:
        return base.rstrip("/") + path
    return request.build_absolute_uri(path)
