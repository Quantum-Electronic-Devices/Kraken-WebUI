"""
The SMTP server as a URL, in the style of the email URLs of django-environ: the scheme selects the encryption.

* ``smtp://host``: no encryption, port 25 by default.
* ``smtp+tls://host``: a plain connection upgraded with STARTTLS, port 587 by default.
* ``smtp+ssl://host``: TLS from the start ("SSL"), port 465 by default.

The host is a hostname or an IP address, an IPv6 address in brackets, optionally followed by ``:port``, e.g.
``smtp+tls://mail.example.com:2525`` or ``smtp+ssl://[2001:db8::25]``. The URL contains nothing else: the user name
and the password are separate settings, so a URL with credentials, a path, a query or a fragment is refused.
django-environ also knows ``smtps://``, which it treats as STARTTLS, while elsewhere it means TLS from the start: it is
refused as ambiguous.
"""

import re
from dataclasses import dataclass

from realtime.hosts import format_server, parse_server

# The encryption of each scheme: none, STARTTLS or TLS from the start
SCHEMES = {"smtp": "NONE", "smtp+tls": "STARTTLS", "smtp+ssl": "SSL"}
# The port of each encryption, if the URL names none
DEFAULT_PORTS = {"NONE": 25, "STARTTLS": 587, "SSL": 465}
EXAMPLE = "smtp+ssl://example.com"
USE_SCHEMES = f"Use smtp:// (no encryption), smtp+tls:// (STARTTLS) or smtp+ssl:// (SSL), e.g. {EXAMPLE}."

SCHEME_REGEX = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<rest>.*)$", re.DOTALL)


@dataclass(frozen=True)
class SmtpServer:
    """
    A parsed SMTP URL.

    Parameters
    ----------
    host: str
        The hostname, or the IP address in its normal form (IPv6 without brackets).
    port: int or None
        The port given in the URL, None if none.
    security: str
        ``"NONE"``, ``"STARTTLS"`` or ``"SSL"``, see :data:`SCHEMES`.
    """

    host: str
    port: int | None
    security: str

    @property
    def effective_port(self) -> int:
        """The port to connect to: the one of the URL, else the default of the encryption."""
        return self.port or DEFAULT_PORTS[self.security]

    @property
    def url(self) -> str:
        """The URL in its normal form: the scheme in lower case, the port only if the URL names one."""
        scheme = next(scheme for scheme, security in SCHEMES.items() if security == self.security)
        if self.port is None:
            return f"{scheme}://[{self.host}]" if ":" in self.host else f"{scheme}://{self.host}"
        return f"{scheme}://{format_server(self.host, self.port)}"


def parse(url: str) -> SmtpServer:
    """
    Parse an SMTP URL, see the module docstring.

    Parameters
    ----------
    url: str
        The URL, e.g. ``"smtp+ssl://example.com"`` or ``"smtp+tls://mail.example.com:2525"``.

    Returns
    -------
    SmtpServer
        The host, the port and the encryption.

    Raises
    ------
    ValueError
        If the URL has no or an unknown scheme, contains credentials, a path, a query or a fragment, or if its host or
        port is invalid.
    """
    match = SCHEME_REGEX.match(url.strip())
    if match is None:
        raise ValueError(f"Must be a URL with the encryption as scheme. {USE_SCHEMES}")
    scheme, rest = match.group("scheme").lower(), match.group("rest")
    if scheme == "smtps":
        raise ValueError("smtps:// is ambiguous. Use smtp+ssl:// for SSL (port 465) or smtp+tls:// for STARTTLS.")
    if scheme not in SCHEMES:
        raise ValueError(f"Unknown scheme {scheme}://. {USE_SCHEMES}")
    if "@" in rest:
        raise ValueError("Must not contain a user name or password. Set them in their own fields.")
    rest = rest.removesuffix("/")
    if any(character in rest for character in "/?#"):
        raise ValueError(f"Must not contain a path, a query or a fragment, only the host and the port, e.g. {EXAMPLE}.")
    if not rest:
        raise ValueError(f"Must name the server after {scheme}://, e.g. {EXAMPLE}.")
    if rest.count(":") > 1 and not rest.startswith("["):
        raise ValueError(f"An IPv6 address must be enclosed in brackets, e.g. {scheme}://[2001:db8::25].")
    host, port = parse_server(rest)
    return SmtpServer(host, port, SCHEMES[scheme])
