"""
Credentials embedded in a MongoDB connection string, e.g. ``mongodb://kraken:s%40cret@db.example.com:27017``.

Two views of the user information (``user[:password]@``) are used:

* :func:`credentials` follows the parser of pymongo: the user information ends at the last ``@`` before the first
  ``/`` after the scheme. It decides whether the client takes the credentials from the URI, so that the separate
  username and password settings are ignored.
* :func:`encode_credentials`, :func:`mask`, :func:`is_masked`, :func:`unmask` and :func:`redact` are the defensive
  helpers of :mod:`service.uri_credentials`, shared with the PostgreSQL URL of the sensor data database: the user
  information ends at the last ``@`` before the query string (``?``), so a password with an unescaped ``/`` or ``@``
  (which pymongo rejects) is found as well. :func:`encode_credentials` percent-encodes it, so that pymongo reads it as
  typed. See that module for the masking round trip of the admin settings page. The secrets in the query string
  (:data:`SECRET_OPTIONS`, :data:`SECRET_PROPERTIES`) are masked and redacted like the password.

:func:`check` validates a connection string with the parser of pymongo, so that an invalid one is rejected when it is
saved instead of leaving the configuration database disconnected.
"""

from urllib.parse import unquote_plus

from pymongo import uri_parser
from pymongo.errors import PyMongoError

from service.uri_credentials import MASK, UriCredentials

__all__ = ["MASK", "SCHEMES", "check", "credentials", "encode_credentials", "is_masked", "mask", "redact", "unmask"]

SRV_SCHEME = "mongodb+srv://"
SCHEMES = ("mongodb://", SRV_SCHEME)
# The options of the query string that hold a secret, and the secret items of ``authMechanismProperties``.
SECRET_OPTIONS = ("tlsCertificateKeyFilePassword",)
SECRET_PROPERTIES = ("AWS_SESSION_TOKEN",)
_URIS = UriCredentials(SCHEMES, secret_options=SECRET_OPTIONS, secret_properties=SECRET_PROPERTIES)

encode_credentials = _URIS.encode_credentials
mask = _URIS.mask
is_masked = _URIS.is_masked
unmask = _URIS.unmask
redact = _URIS.redact


def _userinfo(uri: str) -> str | None:
    """Return the raw user information as pymongo reads it, None if there is none."""
    start = _URIS.scheme_length(uri)
    if start is None or not uri.startswith(SCHEMES):  # pymongo only accepts the lower case schemes
        return None
    authority = uri[start:].partition("/")[0].partition("?")[0]
    userinfo, at, _ = authority.rpartition("@")
    return userinfo if at else None


def credentials(uri: str | None) -> tuple[str, str | None] | None:
    """
    Return the credentials of a MongoDB URI, as pymongo reads them: the decoded username and password (None without
    ``:``), or None if the URI has no user information.
    """
    userinfo = _userinfo(uri or "")
    if userinfo is None:
        return None
    user, colon, password = userinfo.partition(":")
    return unquote_plus(user), unquote_plus(password) if colon else None


def check(uri: str) -> None:
    """
    Check a MongoDB connection string with the parser of pymongo.

    pymongo looks up the DNS records of a ``mongodb+srv://`` URI to parse it, which must not happen when a setting is
    saved or the server starts. Of such a URI, only the options in the query string are checked.

    Parameters
    ----------
    uri: str
        The connection string, starting with one of :data:`SCHEMES`.

    Raises
    ------
    ValueError
        If pymongo rejects the connection string. The message does not contain the URI.
    """
    try:
        if uri.startswith(SRV_SCHEME):
            options = uri.partition("?")[2]
            if options:
                uri_parser.split_options(options)
        else:
            uri_parser.parse_uri(uri)
    except (PyMongoError, ValueError) as exc:
        # Only the first sentence: the rest of some messages is a hint for programmers ("Refer to docstring.")
        reason = str(exc).split(". ", 1)[0].rstrip(".")
        raise ValueError(f"Not a valid MongoDB connection string: {reason}.") from None
