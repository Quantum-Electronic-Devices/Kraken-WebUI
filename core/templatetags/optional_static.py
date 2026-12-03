"""``{% optional_static %}``: the URL of a static file that may be missing, e.g. the downloaded QED logos."""

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.simple_tag
def optional_static(path: str) -> str:
    """
    Return the URL of a static file, or an empty string if it does not exist.

    ``{% static %}`` raises an error for a file missing from the manifest of the production storage, which would break
    every page when an asset download (``sync-git-assets``) failed.
    """
    if finders.find(path) is None:
        return ""
    try:
        return static(path)
    except ValueError:  # Found in the source tree, but not collected (collectstatic ran before the download)
        return ""
