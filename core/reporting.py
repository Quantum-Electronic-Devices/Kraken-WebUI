"""
The filter of the error pages of debug mode: also hides the passwords in connection strings.

Django's :class:`~django.views.debug.SafeExceptionReporterFilter` hides the settings and the local variables whose
names look secret (``PASSWORD``, ``TOKEN``, ...), but not a password inside a URL such as
``mongodb://user:password@host`` or ``smtp://user:password@host``: the hosts of the databases and of the SMTP server
are in the settings, and in many local variables, under names like ``host`` or ``uri``. This filter also replaces the
password of every ``scheme://user:password@`` in the settings, the request headers, the cookies and the local
variables of the traceback with :data:`~service.uri_credentials.MASK`, using the parser of
:mod:`service.uri_credentials` for any scheme. The user name stays visible, like on the admin settings page.

A local variable is masked by its text as shown on the page, so a connection string inside a dict, a list or an
object is found as well; such a value is then shown as its masked text.
"""

import functools
import re
from typing import Any

from django.http import HttpRequest
from django.template.defaultfilters import pprint
from django.views.debug import SafeExceptionReporterFilter

from service.uri_credentials import REST_IN_TEXT, UriCredentials

# A URL with any scheme in free text, e.g. "redis://user:password@cache:6379/0" in the text of a dict.
URL_IN_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://" + REST_IN_TEXT)


@functools.lru_cache(maxsize=32)
def _credentials(scheme: str) -> UriCredentials:
    """The credential helpers for one scheme (with ``://``)."""
    return UriCredentials((scheme,))


def redact_urls(text: str) -> str:
    """Replace the password of every URL in the text with :data:`~service.uri_credentials.MASK`."""

    def mask(match: re.Match[str]) -> str:
        url = match.group(0)
        return str(_credentials(url[: url.index("://") + 3]).mask(url))

    return URL_IN_TEXT.sub(mask, text)


class Masked:  # pylint: disable=too-few-public-methods
    """A value shown on the error page as its masked text instead of its own representation."""

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text


class UrlCredentialsFilter(SafeExceptionReporterFilter):
    """Hide what Django hides, and also the passwords in connection strings, see the module docstring."""

    def cleanse_setting(self, key: Any, value: Any) -> Any:
        """Cleanse a setting (or a request header, a cookie) like Django, and mask the passwords in its strings."""
        if isinstance(value, str):
            value = redact_urls(value)
        return super().cleanse_setting(key, value)

    def get_traceback_frame_variables(self, request: HttpRequest | None, tb_frame: Any) -> Any:
        """The local variables of a frame, cleansed like Django, with the passwords in their text masked."""
        variables = []
        for name, value in super().get_traceback_frame_variables(request, tb_frame):
            text = pprint(value)
            masked = redact_urls(text)
            variables.append((name, value if masked == text else Masked(masked)))
        return variables
