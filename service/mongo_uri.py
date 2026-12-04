"""
Credentials embedded in a MongoDB connection string, e.g. ``mongodb://kraken:s%40cret@db.example.com:27017``.

Two views of the user information (``user[:password]@``) are used:

* :func:`credentials` follows the parser of pymongo: the user information ends at the last ``@`` before the first
  ``/`` after the scheme. It decides whether the client takes the credentials from the URI, so that the separate
  username and password settings are ignored.
* :func:`mask`, :func:`unmask` and :func:`redact` hide the password. They are defensive: the user information ends at
  the last ``@`` before the query string (``?``), so a password with an unescaped ``/`` or ``@`` (which pymongo
  rejects) is hidden as well. The masked password is always :data:`MASK`, whatever its length.

The masking round trip of the admin settings page: the page shows the host masked. When a host with the masked
password is sent back, :func:`unmask` puts the current password in again, but only if the user (the text between the
scheme and the first ``:``) is unchanged; the rest of the URI may change. The masked password with another user is
rejected, so a stored password is never reused for another account. Any other password replaces the current one. A
password that really is ``********`` has to be percent-encoded, e.g. ``%2A%2A%2A%2A%2A%2A%2A%2A``.
"""

import re
from urllib.parse import unquote_plus

SCHEMES = ("mongodb://", "mongodb+srv://")
# Shown instead of a password: always 8 stars, like the password fields of the settings page.
MASK = "********"
# A MongoDB connection string in free text, e.g. in an error message.
URI_IN_TEXT = re.compile(r"mongodb(?:\+srv)?://[^\s'\"<>]+")
# Characters that must be percent-encoded in the user name and password.
UNESCAPED = re.compile(r"[@:/?#\[\]]|%(?![0-9A-Fa-f]{2})")


def _scheme_length(uri: str) -> int | None:
    """Return the length of the scheme of a MongoDB URI, None if it is no MongoDB URI."""
    for scheme in SCHEMES:
        if uri.startswith(scheme):
            return len(scheme)
    return None


def _userinfo(uri: str) -> str | None:
    """Return the raw user information as pymongo reads it, None if there is none."""
    start = _scheme_length(uri)
    if start is None:
        return None
    authority = uri[start:].partition("/")[0].partition("?")[0]
    userinfo, at, _ = authority.rpartition("@")
    return userinfo if at else None


def credentials(uri: str | None) -> tuple[str, str | None] | None:
    """
    Return the credentials of a MongoDB URI, as pymongo reads them.

    Parameters
    ----------
    uri: str or None
        The connection string.

    Returns
    -------
    tuple or None
        The decoded username and password (None without ``:``), or None if the URI has no user information.
    """
    userinfo = _userinfo(uri or "")
    if userinfo is None:
        return None
    user, colon, password = userinfo.partition(":")
    return unquote_plus(user), unquote_plus(password) if colon else None


def _password_span(uri: str) -> tuple[int, int, int] | None:
    """
    Return the start of the user, the start and the end of the raw password in the URI, defensively (see the module
    docstring). None if the URI has no ``user:password@`` part (the password may be empty).
    """
    start = _scheme_length(uri)
    if start is None:
        return None
    query = uri.find("?", start)
    end = uri.rfind("@", start, len(uri) if query < 0 else query)
    if end < 0 <= query and "/" not in uri[start:query]:  # An unescaped "?" in the password
        end = uri.rfind("@", start)
    colon = uri.find(":", start, max(end, start))
    if colon < 0:
        return None
    return start, colon + 1, end


def mask(uri: str | None) -> str | None:
    """
    Replace the password of a MongoDB URI with :data:`MASK`.

    Parameters
    ----------
    uri: str or None
        The connection string.

    Returns
    -------
    str or None
        The URI with the password masked. URIs without a password are returned unchanged.
    """
    span = None if uri is None else _password_span(uri)
    if span is None or span[1] == span[2]:
        return uri
    assert uri is not None
    return uri[: span[1]] + MASK + uri[span[2] :]


def is_masked(uri: str) -> bool:
    """Return True if the password of a MongoDB URI is :data:`MASK`, i.e. it was sent back as shown."""
    span = _password_span(uri)
    return span is not None and uri[span[1] : span[2]] == MASK


def unmask(uri: str, current: str | None) -> str:
    """
    Put the current password into a URI sent back with the masked password, see the module docstring.

    Parameters
    ----------
    uri: str
        The new connection string.
    current: str or None
        The connection string used so far.

    Returns
    -------
    str
        The URI with the password of ``current``, or ``uri`` itself if its password is not :data:`MASK`.

    Raises
    ------
    ValueError
        If the password is masked but the user changed or there is no current password.
    """
    span = _password_span(uri)
    if span is None or not is_masked(uri):
        return uri
    old = None if current is None else _password_span(current)
    if old is None or old[1] == old[2] or current is None or current[old[0] : old[1]] != uri[span[0] : span[1]]:
        raise ValueError(
            f"The password {MASK} is hidden and only kept for the same user. Enter the password in the URI again."
        )
    return uri[: span[1]] + current[old[1] : old[2]] + uri[span[2] :]


def check_escaped(uri: str) -> None:
    """
    Check that special characters in the user name and password of a MongoDB URI are percent-encoded.

    Parameters
    ----------
    uri: str
        The connection string.

    Raises
    ------
    ValueError
        If the user information contains an unescaped ``@ : / ? # [ ]`` or ``%`` (besides the ``:`` between user and
        password).
    """
    span = _password_span(uri)
    if span is not None:
        userinfo = uri[span[0] : span[1] - 1] + uri[span[1] : span[2]]
    else:
        userinfo = _userinfo(uri) or ""
    if UNESCAPED.search(userinfo):
        raise ValueError(
            "Special characters in the user name and password must be percent-encoded, e.g. @ as %40, : as %3A, "
            "/ as %2F and % as %25."
        )


def redact(text: str, *secrets: str | None) -> str:
    """
    Hide passwords in free text, e.g. an error message of pymongo.

    Parameters
    ----------
    text: str
        The text.
    *secrets: str or None
        Connection strings whose password (raw and decoded) is hidden wherever it appears, and plain passwords.

    Returns
    -------
    str
        The text with every MongoDB URI masked and every given password replaced with :data:`MASK`.
    """
    words: set[str] = set()
    for secret in filter(None, secrets):
        if _scheme_length(secret) is None:
            words.add(secret)
        elif (span := _password_span(secret)) is not None and span[1] < span[2]:
            raw = secret[span[1] : span[2]]
            words.update((raw, unquote_plus(raw)))
    text = URI_IN_TEXT.sub(lambda match: str(mask(match.group(0))), text)
    for word in sorted(words, key=len, reverse=True):
        text = text.replace(word, MASK)
    return text
