"""
Sending emails with the SMTP server of the settings (see :func:`service.effective.email_settings`).

Django's SMTP backend sends the emails (``settings.EMAIL_BACKEND``; the test runner replaces it with the in-memory
backend). The settings are read for every email, so a change on the admin settings page applies to the next one.

:func:`send` sends in a thread of its own: a request never waits for the SMTP server, and it takes about as long
whether an email is sent or not, which does not tell whether an account exists. Failures are logged as errors,
explained by :func:`describe_error`. :func:`send_now` sends at once and raises, for the test email of the settings
page.

The links in the emails start with ``settings.KRAKEN_BASE_URL`` (see :func:`absolute_url`).
"""

import logging
import smtplib
import socket
import ssl
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.http import HttpRequest

from service import effective

logger = logging.getLogger(__name__)


# Why no email is sent while the links in them could point to another server, see mail_links_unsafe()
MAIL_LINKS_UNSAFE = (
    "Sending emails is turned off: the links in emails would use the host of the request, and DJANGO_ALLOWED_HOSTS "
    "accepts any host, so a forged host could make them point to another server. Set KRAKEN_BASE_URL to the address "
    "of the web interface, or DJANGO_ALLOWED_HOSTS to its host names."
)
# The same for a domain with all its subdomains, e.g. ".example.com"
MAIL_LINKS_UNSAFE_SUBDOMAINS = (
    "Sending emails is turned off: the links in emails would use the host of the request, and DJANGO_ALLOWED_HOSTS "
    "accepts every host below {domain}, so a forged host could make them point to another server of that domain. Set "
    "KRAKEN_BASE_URL to the address of the web interface, or DJANGO_ALLOWED_HOSTS to its host names."
)


def mail_links_unsafe() -> str | None:
    """
    Tell why the links in emails could point to another server, None if they cannot.

    Without ``KRAKEN_BASE_URL`` the links use the host a request claims. If ``ALLOWED_HOSTS`` accepts any host (``*``)
    or every host below a domain (``.example.com``), somebody could ask for a password reset with a forged ``Host``
    header and have the link of the email point to their own server, for a domain to any other host in it. No email is
    sent then, see :func:`is_configured`.

    Returns
    -------
    str or None
        The reason, :data:`MAIL_LINKS_UNSAFE` or :data:`MAIL_LINKS_UNSAFE_SUBDOMAINS` with the domain.
    """
    if settings.KRAKEN_BASE_URL:
        return None
    if "*" in settings.ALLOWED_HOSTS:
        return MAIL_LINKS_UNSAFE
    domains = [host for host in settings.ALLOWED_HOSTS if host.startswith(".")]
    return MAIL_LINKS_UNSAFE_SUBDOMAINS.format(domain=domains[0]) if domains else None


def is_mail_links_unsafe() -> bool:
    """Return whether the links in emails could point to another server, see :func:`mail_links_unsafe`."""
    return mail_links_unsafe() is not None


def is_configured(config: dict[str, Any] | None = None) -> bool:
    """
    Return whether emails can be sent: an SMTP server and a sender are set, and the links in the emails cannot point to
    another server (see :func:`is_mail_links_unsafe`).

    Parameters
    ----------
    config: dict or None, default=None
        The settings, see :func:`service.effective.email_settings`. The effective ones if None.
    """
    config = effective.email_settings() if config is None else config
    return bool(config["host"] and config["sender"]) and not is_mail_links_unsafe()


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
        If no SMTP server or no sender is set, or the links in emails could point to another server.
    Exception
        Whatever the SMTP backend raises, e.g. :class:`smtplib.SMTPException` or :class:`OSError`.
    """
    config = effective.email_settings() if config is None else config
    if (unsafe := mail_links_unsafe()) is not None:
        raise ValueError(unsafe)
    if not is_configured(config):
        raise ValueError("Set the SMTP server and the sender first.")
    _message(config, to, subject, body).send()


def run_in_background(function: Callable[[], None]) -> threading.Thread:
    """Run a function in a daemon thread and return the thread."""
    thread = threading.Thread(target=function, name="kraken-mail", daemon=True)
    thread.start()
    return thread


def _reply(exc: smtplib.SMTPResponseException) -> str:
    """The code and text of the reply of the SMTP server."""
    text = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
    return f"{exc.smtp_code} {text}"


def describe_error(exc: BaseException, host: str | None = None) -> str:  # pylint: disable=too-many-return-statements
    """
    Explain why talking to the SMTP server failed, e.g. "the hostname smtp.example.com is unknown".

    Parameters
    ----------
    exc: BaseException
        The error of :mod:`smtplib`, :mod:`ssl` or :mod:`socket`.
    host: str or None, default=None
        The SMTP server, for an unknown hostname.

    Returns
    -------
    str
        The reason, starting in lower case, without a final period. Unknown errors with their type.
    """
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return f"the server refused the username or password ({_reply(exc)})"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return f"the server refused the sender {exc.sender} ({_reply(exc)})"
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"the server replied {_reply(exc)}"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "the server refused the recipient " + ", ".join(exc.recipients)
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return "the server closed the connection"
    if isinstance(exc, socket.gaierror):
        return f"the hostname {host} is unknown" if host else "the hostname is unknown"
    if isinstance(exc, ConnectionRefusedError):
        return "the server refused the connection (check the port)"
    if isinstance(exc, TimeoutError):
        return "the server did not answer in time"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"the certificate of the server is not valid: {getattr(exc, 'verify_message', None) or exc}"
    if isinstance(exc, ssl.SSLError):
        return f"the encryption failed: {getattr(exc, 'reason', None) or exc}"
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror[0].lower() + exc.strerror[1:]
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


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
        False if nothing is sent: no SMTP server or no sender is set, or the links in emails could point to another
        server. Whether the email reached the server is only logged.
    """
    config = effective.email_settings()
    if (unsafe := mail_links_unsafe()) is not None:
        logger.error("Cannot send the email %r. %s", subject, unsafe)
        return False
    if not is_configured(config):
        logger.warning("Cannot send the email %r: no SMTP server or no sender is set.", subject)
        return False
    message = _message(config, to, subject, body)

    def deliver() -> None:
        try:
            message.send()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.error(
                "Cannot send the email %r through the SMTP server %s:%s: %s.",
                subject,
                config["host"],
                config["port"],
                describe_error(exc, config["host"]),
            )
        else:
            logger.info("Sent the email %r.", subject)

    run_in_background(deliver)
    return True


def link_host_error() -> str | None:
    """
    Tell that sending emails is turned off because the links in them could point to another server (see
    :func:`is_mail_links_unsafe`), although an SMTP server and a sender are set. Logged as an error when the server
    starts, see :mod:`core.lifespan`.

    Returns
    -------
    str or None
        The error message, None if emails are not set up or the links are safe.
    """
    config = effective.email_settings()
    if not (config["host"] and config["sender"]):
        return None
    return mail_links_unsafe()


def missing_sender_warning() -> str | None:
    """
    Tell that no email is sent because an SMTP server is set but no sender, e.g. ``SMTP_HOST`` without ``SMTP_FROM``.
    Logged as a warning when the server starts, see :mod:`core.lifespan`.

    Returns
    -------
    str or None
        The warning, None if no SMTP server is set or a sender is.
    """
    config = effective.email_settings()
    if not config["host"] or config["sender"]:
        return None
    return (
        "Sending emails is turned off: an SMTP server is set (SMTP_HOST or the settings page), but no sender. "
        "Set SMTP_FROM or the sender on the settings page."
    )


def greeting_name(user: Any) -> str:
    """Return the name every email greets `user` by: the full name, or the username of a user without a name."""
    return user.get_full_name() or user.get_username()


def absolute_url(request: HttpRequest, path: str) -> str:
    """
    Return the URL of a path of the web interface for an email.

    Parameters
    ----------
    request: HttpRequest
        The request. Its host is used if ``settings.KRAKEN_BASE_URL`` is not set; Django checks it against
        ``ALLOWED_HOSTS``.
    path: str
        An absolute path, e.g. from :func:`django.urls.reverse`. It starts with the sub-path the web interface is served
        from (``KRAKEN_URL_PREFIX``), if any.
    """
    base: str | None = settings.KRAKEN_BASE_URL
    if not base:
        return request.build_absolute_uri(path)
    base = base.rstrip("/")
    # The base URL may name the sub-path (https://example.com/kraken) or not (https://example.com): the path starts
    # with it already, so it is not repeated
    prefix: str | None = settings.FORCE_SCRIPT_NAME
    if prefix and urlsplit(base).path == prefix:
        base = base.removesuffix(prefix)
    return base + path
