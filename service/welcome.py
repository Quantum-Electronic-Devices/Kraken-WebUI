"""
The welcome email of a new user, sent when an admin creates the user on the users page (see
:func:`service.views.user_welcome`).

The email greets the user, names the username and the link of the login page, and asks the user to choose a new
password at the first sign-in: an admin set the password, so the user must change it (see
:mod:`service.password_change`). It contains the password only if the admin asks for it.

Unlike the emails a user asks for (the links of "Forgot your password?" and of a new address), the welcome email is
sent at once, while the admin waits: the admin is told whether it reached the SMTP server. The page asks for it once
the user is created (see :func:`service.views.users`), so that creating the user does not wait for the email. The SMTP
server is contacted in a thread of its own (:func:`send`), so that other requests do not wait for it. The password is
never logged.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from django.http import HttpRequest
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from service import effective, mail, verification

logger = logging.getLogger(__name__)

# The fields of POST users/<uuid>/welcome/, see clean_request()
INCLUDE_PASSWORD_FIELD = "include_password"
PASSWORD_FIELD = "password"

# The errors of a welcome email to a user without an email address, and with another password than the user's
NO_ADDRESS = "Enter an email address to send a welcome email."
WRONG_PASSWORD = "This is not the password of the user."

SUBJECT = "Your Kraken account"
BODY = """Hello {name},

an administrator created an account for you on the Kraken web interface.

Username: {username}
{password}
Sign in here:

{url}

{change}
"""
# The line of the password, if included, and the paragraph about the first sign-in
PASSWORD_LINE = "Password: {password}\n"
CHANGE_INCLUDED = "Please choose a new password when you sign in for the first time: Kraken asks you for it right away."
CHANGE_NOT_INCLUDED = (
    "The administrator who created the account will tell you the password. Please choose a new one when you sign in "
    "for the first time: Kraken asks you for it right away."
)

# The results of the welcome email, see result()
SENT = "Sent a welcome email to {to}."
NOT_SENT = "The welcome email was not sent: {reason}."
NOT_CONFIGURED = "no SMTP server or no sender is set"
TOO_MANY = "{to} got too many emails within the hour"
FAILED = "The welcome email could not be sent through the SMTP server {server}: {reason}."


@sensitive_variables("data")
def clean_request(data: dict[str, Any]) -> tuple[str | None, dict[str, list[str]]]:
    """
    Read the body of ``POST users/<uuid>/welcome/``.

    Parameters
    ----------
    data: dict
        The body. ``include_password`` is an optional boolean, false if omitted; ``password`` is the password to
        include, required then and ignored otherwise.

    Returns
    -------
    tuple
        The password to include (None to leave it out) and the error messages per field.
    """
    errors = {name: ["Unknown field."] for name in data if name not in (INCLUDE_PASSWORD_FIELD, PASSWORD_FIELD)}
    include = data.get(INCLUDE_PASSWORD_FIELD, False)
    if not isinstance(include, bool):
        errors[INCLUDE_PASSWORD_FIELD] = ["Must be true or false."]
    password = data.get(PASSWORD_FIELD) if include is True else None
    if include is True and (not isinstance(password, str) or not password):
        errors[PASSWORD_FIELD] = ["The password to include is required."]
    return password, errors


def result(sent: bool, message: str) -> dict[str, Any]:
    """
    The result of the welcome email, the answer of ``POST users/<uuid>/welcome/``: ``{"sent": bool, "message": str}``.
    """
    return {"sent": sent, "message": message}


@sensitive_variables("password")
def body(request: HttpRequest, user: Any, password: str | None) -> str:
    """
    Return the text of the welcome email.

    Parameters
    ----------
    request: HttpRequest
        The request of the admin, for the link of the login page (see :func:`service.mail.absolute_url`).
    user: User
        The new user.
    password: str or None
        The password to include, None to leave it out.

    Returns
    -------
    str
        The plain text.
    """
    return BODY.format(
        name=user.first_name or user.get_username(),
        username=user.get_username(),
        password="" if password is None else PASSWORD_LINE.format(password=password),
        url=mail.absolute_url(request, reverse("login")),
        change=CHANGE_NOT_INCLUDED if password is None else CHANGE_INCLUDED,
    )


@dataclass(frozen=True)
class Welcome:
    """A welcome email ready to be sent with :func:`send`."""

    to: str
    username: str
    text: str = field(repr=False)
    config: dict[str, Any] = field(repr=False)


@sensitive_variables("password")
def prepare(request: HttpRequest, user: Any, password: str | None) -> Welcome | dict[str, Any]:
    """
    Prepare the welcome email of a new user. Reads the settings and counts the email against the limit of the address
    (:func:`service.verification.allow_mail`).

    Parameters
    ----------
    request: HttpRequest
        The request of the admin.
    user: User
        The new user, with an email address.
    password: str or None
        The password to include, the current one of the user; None to leave it out.

    Returns
    -------
    Welcome or dict
        The email to send, or the result (see :func:`result`) if it cannot be sent, e.g. without an SMTP server.
    """
    config = effective.email_settings()
    if mail.is_mail_links_unsafe():
        return result(False, f"The welcome email was not sent. {mail.MAIL_LINKS_UNSAFE}")
    if not mail.is_configured(config):
        return result(False, NOT_SENT.format(reason=NOT_CONFIGURED))
    if not verification.allow_mail(user.email):
        return result(False, NOT_SENT.format(reason=TOO_MANY.format(to=user.email)))
    text = body(request, user, password)
    return Welcome(user.email, user.get_username(), text, config)


def send(welcome: Welcome, admin: str) -> dict[str, Any]:
    """
    Send a welcome email at once. Run it in a thread of its own: it waits for the SMTP server.

    Parameters
    ----------
    welcome: Welcome
        The email, see :func:`prepare`.
    admin: str
        The username of the admin, for the log.

    Returns
    -------
    dict
        The result, see :func:`result`. A failure is logged as an error, explained by
        :func:`service.mail.describe_error`.
    """
    config = welcome.config
    try:
        mail.send_now(welcome.to, SUBJECT, welcome.text, config)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        server = f"{config['host']}:{config['port']}"
        reason = mail.describe_error(exc, config["host"])
        logger.error(
            "service: %s cannot send the welcome email of %r through %s: %s.", admin, welcome.username, server, reason
        )
        return result(False, FAILED.format(server=server, reason=reason))
    logger.info("service: %s sent the welcome email of %r", admin, welcome.username)
    return result(True, SENT.format(to=welcome.to))
