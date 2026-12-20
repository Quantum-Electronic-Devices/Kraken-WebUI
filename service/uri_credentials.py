"""
Credentials embedded in a connection string (``scheme://user:password@host/...``): encoding, masking and redaction.

The helpers are shared by the MongoDB connection string of the configuration database (:mod:`service.mongo_uri`),
the PostgreSQL URL of the sensor data database (:mod:`service.postgres`) and the URL of the SMTP server
(:mod:`service.smtp_url`). Each module creates a :class:`UriCredentials` for its schemes; the schemes are matched
case-insensitively.

The user information (``user[:password]@``) is found defensively: it ends at the last ``@`` before the query string
(``?``), so a password with an unescaped ``/`` or ``@`` (which the URL parsers misread) is found as well. URIs without
a query string (the SMTP URL) end it at the last ``@``. :meth:`UriCredentials.encode_credentials` percent-encodes it,
so that the clients read it as typed. A ``@`` in the rest of the URI (e.g. a database name) must therefore be
percent-encoded as ``%40``. The masked password is always :data:`MASK`, whatever its length.

A connection string may carry more secrets in its query string, e.g. the session token of
``authMechanismProperties=AWS_SESSION_TOKEN:...`` of a MongoDB URI. The schemes name these options
(``secret_options``, ``secret_properties``); their values are masked, kept and redacted like the password.

The settings page shows the host masked. When a host with the masked password is sent back,
:meth:`UriCredentials.unmask` puts the current password in again, but only if the URI is otherwise exactly the current
one (same user, hosts, database and options): a stored password is never sent to another server or used for another
account. Any other password replaces the current one. A password that really is ``********`` has to be
percent-encoded, e.g. ``%2A%2A%2A%2A%2A%2A%2A%2A``. The same holds for the secrets in the query string.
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


def _names(names: tuple[str, ...]) -> str:
    """The alternatives of a regular expression that match one of the names."""
    return "|".join(re.escape(name) for name in names)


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
    secret_options: tuple of str, default=()
        The options of the query string whose value is a secret, e.g. ``("proxyPassword",)``. Any letter case.
    secret_properties: tuple of str, default=()
        The names of the secret ``name:value`` items in comma-separated option values, e.g.
        ``("AWS_SESSION_TOKEN",)`` in ``authMechanismProperties=AWS_SESSION_TOKEN:...``. Any letter case.
    """

    def __init__(
        self,
        schemes: tuple[str, ...],
        query: bool = True,
        secret_options: tuple[str, ...] = (),
        secret_properties: tuple[str, ...] = (),
    ) -> None:
        self.schemes = tuple(scheme.lower() for scheme in schemes)
        self.query = query
        # The secret values in a query string: of an option (up to the next option), of an item (up to the next item)
        patterns = []
        if secret_options:
            patterns.append(rf"(?<![^?&;])(?:{_names(secret_options)})=(?P<option>[^&;]*)")
        if secret_properties:
            patterns.append(rf"(?<![^=,])(?:{_names(secret_properties)}):(?P<property>[^&;,]*)")
        self._secrets = re.compile("|".join(patterns), re.IGNORECASE) if patterns else None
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

    def _secret_spans(self, uri: str) -> list[tuple[int, int]]:
        """
        Return the start and the end of every secret in the URI, in order: the raw password (which may be empty), then
        the secret values of the query string.
        """
        password = self._password_span(uri)
        spans = [] if password is None else [password[1:]]
        if self._secrets is not None and self.scheme_length(uri) is not None:
            # The query string starts at the first "?" after the user information: one before is in the password
            userinfo = self.userinfo_span(uri)
            query = uri.find("?", 0 if userinfo is None else userinfo[1])
            if query >= 0:
                spans += [match.span(match.lastgroup or 0) for match in self._secrets.finditer(uri, query)]
        return spans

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
        Replace the password and the secrets in the query string of a URI with :data:`MASK`. URIs without them are
        returned unchanged.
        """
        if uri is None:
            return None
        for start, end in reversed(self._secret_spans(uri)):
            if start < end:
                uri = uri[:start] + MASK + uri[end:]
        return uri

    def is_masked(self, uri: str) -> bool:
        """Return True if the password or another secret of a URI is :data:`MASK`, i.e. it was sent back as shown."""
        return any(uri[start:end] == MASK for start, end in self._secret_spans(uri))

    def unmask(self, uri: str, current: str | None) -> str:
        """
        Put the current password and secrets into a URI sent back with them masked, see the module docstring.

        Parameters
        ----------
        uri: str
            The new connection string.
        current: str or None
            The connection string used so far.

        Returns
        -------
        str
            ``current`` (the URI with its secrets), or ``uri`` itself if none of its secrets is :data:`MASK`.

        Raises
        ------
        ValueError
            If a secret is masked but anything else in the URI changed or there is no such secret so far.
        """
        if not self.is_masked(uri):
            return uri
        # Without a current secret, mask() changes nothing, so the URIs differ
        if current is None or self.mask(current) != uri:
            raise ValueError(
                f"The password {MASK} is hidden and only kept if nothing else in the host changes. "
                "Enter the password in the URI again."
            )
        return current

    def redact(self, text: str) -> str:
        """
        Hide the passwords of the connection strings in free text, e.g. an error message of a client.

        Only the password part of every connection string and the secrets in its query string are replaced with
        :data:`MASK`. The password is deliberately not searched for anywhere else: if parts of the text can be chosen
        by an attacker (e.g. a host or database name echoed in an error), a replaced word would confirm a guessed
        password.
        """
        return self.uri_in_text.sub(lambda match: str(self.mask(match.group(0))), text)
