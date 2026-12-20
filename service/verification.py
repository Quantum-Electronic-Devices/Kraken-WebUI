"""
Whether a user confirmed the email address, and the links that confirm it.

The flag is kept in :class:`service.models.UserProfile`. Addresses set by an admin, and those stored before the flag
existed, count as confirmed. An address a user enters on the profile page does not: the user gets a link to it, valid
for :data:`CONFIRMATION_MAX_AGE` seconds. The link is signed with the secret key and names the user and the address, so
it is void once the address changes again, also if only its letter case changes: the profile page treats that as a new
address, too. Opening the link only shows a button that confirms the address: mail scanners open the links in emails,
which would confirm addresses their owners never saw. At most :data:`core.ratelimit.MAILS_PER_ADDRESS` links per hour
are sent to an address, and a user gets at most :data:`core.ratelimit.CONFIRMATIONS_PER_USER` links per hour, to
whatever addresses: the user chooses where they go, so without it the web interface would mail as many strangers as the
user enters addresses.
"""

import logging
from typing import Any

from django.contrib.auth import get_user_model
from django.core import signing
from django.http import HttpRequest
from django.urls import reverse

from core.ratelimit import CONFIRMATIONS_PER_USER, MAILS_PER_ADDRESS
from service import mail
from service.models import UserProfile

logger = logging.getLogger(__name__)

# A confirmation link is valid for one day
CONFIRMATION_MAX_AGE = 24 * 60 * 60
SALT = "kraken.email-confirmation"

CONFIRMATION_SUBJECT = "Confirm your email address for Kraken"
CONFIRMATION_BODY = """Hello {name},

please confirm that {email} is your email address for Kraken. Open this link within 24 hours and press Confirm:

{url}

If you did not enter this address on your Kraken profile, you can ignore this email.
"""


def is_verified(user: Any) -> bool:
    """
    Return whether the user confirmed the email address. Users without a profile count as confirmed. Use
    ``select_related("kraken_profile")`` to read many users.
    """
    try:
        return bool(user.kraken_profile.email_verified)
    except UserProfile.DoesNotExist:
        return True


def set_verified(user: Any, verified: bool) -> None:
    """Store whether the user confirmed the email address."""
    user.kraken_profile, _ = UserProfile.objects.update_or_create(user=user, defaults={"email_verified": verified})


def make_token(user: Any) -> str:
    """Return the token of the confirmation link of the current address of the user."""
    return signing.dumps({"user": str(user.pk), "email": user.email}, salt=SALT, compress=True)


def user_of(token: str) -> Any:
    """
    Return the user of a confirmation link without confirming anything, for the page that asks to confirm.

    Parameters
    ----------
    token: str
        The token of the link, see :func:`make_token`.

    Returns
    -------
    User or None
        The user of the link. None if the token is invalid or expired, the user is inactive, or the address of the user
        changed since, be it only in letter case.
    """
    try:
        data = signing.loads(token, salt=SALT, max_age=CONFIRMATION_MAX_AGE)
    except signing.BadSignature:
        return None
    user = get_user_model().objects.filter(pk=data.get("user"), is_active=True).first()
    if user is None or not user.email or user.email != data.get("email"):
        return None
    return user


def confirm(token: str) -> Any:
    """
    Confirm the address of a link.

    Parameters
    ----------
    token: str
        The token of the link, see :func:`make_token`.

    Returns
    -------
    User or None
        The user whose address is confirmed now (or was already). None if the link is void, see :func:`user_of`.
    """
    user = user_of(token)
    if user is not None:
        set_verified(user, True)
    return user


def allow_mail(address: str) -> bool:
    """
    Count an email to `address`; False if :data:`core.ratelimit.MAILS_PER_ADDRESS` are reached, so that none may be
    sent.
    """
    allowed = MAILS_PER_ADDRESS.hit(address.lower())
    if not allowed:
        logger.warning("Not sending another email to %s within the hour.", address)
    return allowed


def send_confirmation(request: HttpRequest, user: Any) -> bool:
    """
    Mail the confirmation link of the address of the user, in the background.

    Returns
    -------
    bool
        False if no email is sent: no SMTP server or sender is set, or the limit of the user or of the address is
        reached.
    """
    if not mail.is_configured():
        return False
    if not CONFIRMATIONS_PER_USER.hit(str(user.pk)):
        logger.warning("Not sending another confirmation link for %s within the hour.", user.get_username())
        return False
    if not allow_mail(user.email):
        return False
    url = mail.absolute_url(request, reverse("confirm-email", args=[make_token(user)]))
    # The username, not the name: the user chooses the name and the address, so the name would be text of their
    # choice in an email to a stranger
    body = CONFIRMATION_BODY.format(name=user.get_username(), email=user.email, url=url)
    return mail.send(user.email, CONFIRMATION_SUBJECT, body)
