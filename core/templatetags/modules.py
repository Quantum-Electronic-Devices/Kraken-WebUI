"""
``{% module_script %}``: load a JavaScript module along with ``modulepreload`` links for all modules it imports.

Without the links, the browser discovers the imports of a module only once it has loaded that module, so the modules
of a page load level by level (page -> lib/api.js -> ...). The links let it fetch them all at once. The imports are
read from the static files (the static imports only: dynamic ones are loaded on demand on purpose) and the URLs come
from the static files storage, so they match the hashed imports written by collectstatic.
"""

from __future__ import annotations

import functools
import posixpath
import re
from pathlib import Path

from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString

register = template.Library()

# The static imports and re-exports of a module: import "./x.js", import { a } from "./x.js", export * from "./x.js"
IMPORT = re.compile(r"""\b(?:import|export)\s*(?:[\w$*{}\s,]+?\s*from\s*)?["'](\.{1,2}/[^"']+)["']""")

# The modules a template has emitted already, e.g. the library modules of the header that the page imports as well
EMITTED = "core.modules.emitted"


def _imports(path: str) -> list[str]:
    """The static paths of the modules that the module at the static path ``path`` imports directly."""
    found = finders.find(path)
    if found is None:
        raise ValueError(f"The module {path} is not a static file")
    source = Path(found).read_text(encoding="utf-8")
    return [posixpath.normpath(posixpath.join(posixpath.dirname(path), target)) for target in IMPORT.findall(source)]


def _graph(path: str) -> tuple[str, ...]:
    """All modules ``path`` imports, directly or indirectly, in the order they are found, without ``path`` itself."""
    found: dict[str, None] = {}
    pending = [path]
    while pending:
        for module in _imports(pending.pop(0)):
            if module != path and module not in found:
                found[module] = None
                pending.append(module)
    return tuple(found)


# The static files do not change while the server runs, except during development
_cached_graph = functools.lru_cache(maxsize=None)(_graph)


def module_graph(path: str) -> tuple[str, ...]:
    """All modules ``path`` imports, read once in production and on every call in development."""
    return _graph(path) if settings.DEBUG else _cached_graph(path)


@register.simple_tag(takes_context=True)
def module_script(context: template.Context, path: str) -> SafeString:
    """The ``<script type="module">`` of ``path``, preceded by the ``modulepreload`` links of the modules it imports."""
    if EMITTED not in context.render_context:
        context.render_context[EMITTED] = set()
    emitted: set[str] = context.render_context[EMITTED]
    modules = [module for module in module_graph(path) if module not in emitted]
    emitted.update(modules)
    emitted.add(path)
    links = format_html_join("", '<link rel="modulepreload" href="{}">', ((static(module),) for module in modules))
    return format_html('{}<script type="module" src="{}"></script>', links, static(path))
