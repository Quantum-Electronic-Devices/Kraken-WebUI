"""
``{% app_version %}``: the version of the web interface, see :func:`core.version.app_version`.

The layout of the pages of the signed-out user (``registration/layout.html``) shows it below the card, so their views
need not pass it.
"""

from django import template

from core.version import app_version

register = template.Library()
register.simple_tag(app_version, name="app_version")
