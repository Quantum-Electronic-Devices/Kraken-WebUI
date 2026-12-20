"""
Credentials embedded in a connection string (``scheme://user:password@host/...``): encoding, masking and redaction.

The helpers are shared by the MongoDB connection string of the configuration database (:mod:`service.mongo_uri`),
the PostgreSQL URL of the sensor data database (:mod:`service.postgres`) and the URL of the SMTP server
(:mod:`service.smtp_url`). Each module creates a
:class:`UriCredentials` for its schemes; the schemes are matched case-insensitively.

The user information (``user[:password]@``) is found defensively: it ends at the last ``@`` before the query string
(``?``), so a password with an unescaped ``/`` or ``@`` (which the URL parsers misread) is found as well. URIs without
a query string (the SMTP URL) end it at the last ``@``.
:meth:`UriCredentials.encode_credentials` percent-encodes it, so that the clients read it as typed. A ``@`` in the
rest of the URI (e.g. a database name) must therefore be percent-encoded as ``%40``. The masked password is always
:data:`MASK`, whatever its length.

The masking round trip of the admin settings page: the page shows the host masked. When a host with the masked
password is sent back, :meth:`UriCredentials.unmask` puts the current password in again, but only if the URI is
otherwise exactly the current one (same user, hosts, database and options). The masked password with any other change
is rejected, so a stored password is never sent to another server or used for another account: whoever changes the URI
has to enter the password again. Any other password replaces the current one. A password that really is
``********`` has to be percent-encoded, e.g. ``%2A%2A%2A%2A%2A%2A%2A%2A``.
"""

import re

# Shown instead of a password: always 8 stars, like the password fields of the settings page.
MASK = "********"
# Characters that must be percent-encoded in the user name and password. "+" is included because pymongo decodes
# the credentials with unquote_plus, which turns a literal "+" into a space. A "%" followed by two hex digits is an
# escape that is already encoded. Whitespace, quotes and angle brackets end a connection string in free text (see
# REST_IN_TEXT): encoded, the connection string a client echoes in an error message is found to its end.
UNESCAPED = re.compile(r"[@:/?#\[\]+\s'\"<>]|%(?![0-9A-Fa-f]{2})")
# What follows the scheme of a connection string in free text, e.g. in an error message: it ends at whitespace, a quote
# or an angle bracket. The user information (up to the last "@" before a "/") may contain quotes and angle brackets,
# so that a password with one that was not encoded, e.g. in a setting shown as it was given, is found as well.
REST_IN_TEXT = r"(?:[^\s/]*@)?[^\s'\"<>]*"


def _escape(part: str) -> str:
    """Percent-encode the characters of a user name or password that must be encoded, keep existing escapes."""
    return UNESCAPED.sub(lambda match: "".join(f"%{byte:02X}" for byte in match.group(0).encode()), part)


class UriCredentials:
    """
    The credential helpers for connection strings with some schemes.

    Parameters
    ----------
    schemes: tuple of str
        The schemes including ``://``, e.g. ``("mongodb://", "mongodb+srv://")``.
    query: bool, default=True
        Whether the URIs may have a query string. Without one (the SMTP URL), the user information ends at the last
        ``@``, so that a ``?`` in the password never cuts it short.
    """

    def __init__(self, schemes: tuple[str, ...], query: bool = True) -> None:
        self.schemes = tuple(scheme.lower() for scheme in schemes)
        self.query = query
        # A connection string in free text, e.g. in an error message.
        self.uri_in_text = re.compile(
            "(?:" + "|".join(re.escape(scheme) for scheme in self.schemes) + ")" + REST_IN_TEXT, re.IGNORECASE
        )

    def scheme_length(self, uri: str) -> int | None:
        """Return the length of the scheme (with ``://``) of the URI, None if it has none of the schemes."""
        lowered = uri.lower()
        for scheme in self.schemes:
            if lowered.startswith(scheme):
                return len(scheme)
        return None

    def userinfo_span(self, uri: str) -> tuple[int, int] | None:
        """
        Return the start and the end (the separating ``@``) of the raw user information in the URI, defensively (see
        the module docstring). None if the URI has no ``...@`` part.
        """
        start = self.scheme_length(uri)
        if start is None:
            return None
        query = uri.find("?", start) if self.query else -1
        end = uri.rfind("@", start, len(uri) if query < 0 else query)
        if end < 0 <= query and "/" not in uri[start:query]:  # An unescaped "?" in the password
            end = uri.rfind("@", start)
        return None if end < 0 else (start, end)

    def _password_span(self, uri: str) -> tuple[int, int, int] | None:
        """
        Return the start of the user, the start and the end of the raw password in the URI, defensively. None if the
        URI has no ``user:password@`` part (the password may be empty).
        """
        span = self.userinfo_span(uri)
        if span is None:
            return None
        start, end = span
        colon = uri.find(":", start, end)
        if colon < 0:
            return None
        return start, colon + 1, end

    def encode_credentials(self, uri: str) -> str:
        """
        Percent-encode special characters in the user name and password of a URI.

        The first ``:`` separates the user name from the password, so a user name cannot contain an unencoded ``:``.
        ``@ : / ? # [ ] + % ' " < >`` and whitespace are encoded; a ``%`` followed by two hex digits is taken as an
        escape that is already encoded, so encoding twice changes nothing.

        Parameters
        ----------
        uri: str
            The connection string, e.g. ``mongodb://kraken:p@ss/word@db``.

        Returns
        -------
        str
            The connection string with encoded credentials, e.g. ``mongodb://kraken:p%40ss%2Fword@db``. URIs with
            other schemes are returned unchanged.
        """
        span = self.userinfo_span(uri)
        if span is None:
            return uri
        start, end = span
        user, colon, password = uri[start:end].partition(":")
        return uri[:start] + _escape(user) + colon + _escape(password) + uri[end:]

    def mask(self, uri: str | None) -> str | None:
        """
        Replace the password of a URI with :data:`MASK`.

        Parameters
        ----------
        uri: str or None
            The connection string.

        Returns
        -------
        str or None
            The URI with the password masked. URIs without a password are returned unchanged.
        """
        span = None if uri is None else self._password_span(uri)
        if span is None or span[1] == span[2]:
            return uri
        assert uri is not None
        return uri[: span[1]] + MASK + uri[span[2] :]

    def is_masked(self, uri: str) -> bool:
        """Return True if the password of a URI is :data:`MASK`, i.e. it was sent back as shown."""
        span = self._password_span(uri)
        return span is not None and uri[span[1] : span[2]] == MASK

    def unmask(self, uri: str, current: str | None) -> str:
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
        if not self.is_masked(uri):
            return uri
        old = None if current is None else self._password_span(current)
        if current is None or old is None or old[1] == old[2] or self.mask(current) != uri:
            raise ValueError(
                f"The password {MASK} is hidden and only kept if nothing else in the host changes. "
                "Enter the password in the URI again."
            )
        return current

    def redact(self, text: str) -> str:
        """
        Hide the passwords of the connection strings in free text, e.g. an error message of a client.

        Only the password part of a connection string is replaced. The password is deliberately not searched for
        anywhere else: if parts of the text can be chosen by an attacker (e.g. a host or database name echoed in an
        error), a replaced word would confirm a guessed password.

        Parameters
        ----------
        text: str
            The text.

        Returns
        -------
        str
            The text with the password of every connection string replaced with :data:`MASK`.
        """
        return self.uri_in_text.sub(lambda match: str(self.mask(match.group(0))), text)
