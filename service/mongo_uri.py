"""
Credentials embedded in a MongoDB connection string, e.g. ``mongodb://kraken:s%40cret@db.example.com:27017``.

Two views of the user information (``user[:password]@``) are used:

* :func:`credentials` follows the parser of pymongo: the user information ends at the last ``@`` before the first
  ``/`` after the scheme. It decides whether the client takes the credentials from the URI, so that the separate
  username and password settings are ignored.
* :func:`encode_credentials`, :func:`mask`, :func:`unmask` and :func:`redact` are defensive: the user information
  ends at the last ``@`` before the query string (``?``), so a password with an unescaped ``/`` or ``@`` (which
  pymongo rejects) is found as well. :func:`encode_credentials` percent-encodes it, so that pymongo reads it as
  typed. The masked password is always :data:`MASK`, whatever its length.

The masking round trip of the admin settings page: the page shows the host masked. When a host with the masked
password is sent back, :func:`unmask` puts the current password in again, but only if the URI is otherwise exactly
the current one (same user, hosts, database and options). The masked password with any other change is rejected, so
a stored password is never sent to another server or used for another account: whoever changes the URI has to enter
the password again. Any other password replaces the current one. A password that really is ``********`` has to be
percent-encoded, e.g. ``%2A%2A%2A%2A%2A%2A%2A%2A``.
"""

import re
from urllib.parse import unquote_plus

SCHEMES = ("mongodb://", "mongodb+srv://")
# Shown instead of a password: always 8 stars, like the password fields of the settings page.
MASK = "********"
# A MongoDB connection string in free text, e.g. in an error message.
URI_IN_TEXT = re.compile(r"mongodb(?:\+srv)?://[^\s'\"<>]+")
# Characters that must be percent-encoded in the user name and password. "+" is included because pymongo decodes
# the credentials with unquote_plus, which turns a literal "+" into a space. A "%" followed by two hex digits is an
# escape that is already encoded.
UNESCAPED = re.compile(r"[@:/?#\[\]+ ]|%(?![0-9A-Fa-f]{2})")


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


def _userinfo_span(uri: str) -> tuple[int, int] | None:
    """
    Return the start and the end (the separating ``@``) of the raw user information in the URI, defensively (see the
    module docstring). None if the URI has no ``...@`` part.
    """
    start = _scheme_length(uri)
    if start is None:
        return None
    query = uri.find("?", start)
    end = uri.rfind("@", start, len(uri) if query < 0 else query)
    if end < 0 <= query and "/" not in uri[start:query]:  # An unescaped "?" in the password
        end = uri.rfind("@", start)
    return None if end < 0 else (start, end)


def _password_span(uri: str) -> tuple[int, int, int] | None:
    """
    Return the start of the user, the start and the end of the raw password in the URI, defensively (see the module
    docstring). None if the URI has no ``user:password@`` part (the password may be empty).
    """
    span = _userinfo_span(uri)
    if span is None:
        return None
    start, end = span
    colon = uri.find(":", start, end)
    if colon < 0:
        return None
    return start, colon + 1, end


def _escape(part: str) -> str:
    """Percent-encode the characters of a user name or password that must be encoded, keep existing escapes."""
    return UNESCAPED.sub(lambda match: "".join(f"%{byte:02X}" for byte in match.group(0).encode()), part)


def encode_credentials(uri: str) -> str:
    """
    Percent-encode special characters in the user name and password of a MongoDB URI, as pymongo requires.

    The user information is found defensively (see the module docstring): it ends at the last ``@`` before the query
    string. The first ``:`` separates the user name from the password, so a user name cannot contain an unencoded
    ``:``. ``@ : / ? # [ ] + %`` and spaces are encoded; a ``%`` followed by two hex digits is taken as an escape that
    is already encoded, so encoding twice changes nothing.

    Parameters
    ----------
    uri: str
        The connection string, e.g. ``mongodb://kraken:p@ss/word@db``.

    Returns
    -------
    str
        The connection string with encoded credentials, e.g. ``mongodb://kraken:p%40ss%2Fword@db``. Other URIs are
        returned unchanged.
    """
    span = _userinfo_span(uri)
    if span is None:
        return uri
    start, end = span
    user, colon, password = uri[start:end].partition(":")
    return uri[:start] + _escape(user) + colon + _escape(password) + uri[end:]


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
        If the password is masked but anything else in the URI changed or there is no current password.
    """
    if not is_masked(uri):
        return uri
    old = None if current is None else _password_span(current)
    if current is None or old is None or old[1] == old[2] or mask(current) != uri:
        raise ValueError(
            f"The password {MASK} is hidden and only kept if nothing else in the host changes. "
            "Enter the password in the URI again."
        )
    return current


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
