"""Tests of ``{% module_script %}``: the module script with the ``modulepreload`` links of its imports."""

import tempfile
from pathlib import Path
from unittest import mock

from django.template import Context, Template
from django.test import SimpleTestCase, override_settings

from core.templatetags import modules

PAGES = ("header", "topology", "live", "config_list", "config_edit", "admin_settings", "admin_users")


def static_dir(files):
    """A temporary static files directory with the given {path: source} as the only one. Returns the override."""
    tmp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with  # Cleaned up by the caller
    for name, source in files.items():
        path = Path(tmp.name, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp, override_settings(STATICFILES_DIRS=[tmp.name], STATIC_URL="/static/")


class ModuleGraphTestCase(SimpleTestCase):
    """Clears the cached graphs around each test."""

    def setUp(self):
        modules._cached_graph.cache_clear()  # pylint: disable=protected-access
        self.addCleanup(modules._cached_graph.cache_clear)  # pylint: disable=protected-access

    def use_static(self, files):
        """Serve the static files ``files`` ({path: source}) for this test."""
        tmp, override = static_dir(files)
        self.addCleanup(tmp.cleanup)
        self.enterContext(override)


class ImportsTests(ModuleGraphTestCase):
    """The imports read from a module."""

    def test_import_forms(self):
        """Named, default, namespace, side-effect and multi-line imports and re-exports; relative paths only."""
        self.use_static({"js/pages/page.js": """
import { a, b } from "../lib/a.js";
import b from '../lib/b.js';
import * as c from "./c.js";
import "../lib/side.js";
import {
  d,
  e,
} from "../lib/d.js";
export { f } from "../lib/f.js";
export * from "../lib/g.js";
const lazy = () => import("../vendor/lazy.js");
import uplot from "/static/vendor/absolute.js";
"""})
        self.assertEqual(
            modules._imports("js/pages/page.js"),  # pylint: disable=protected-access
            [
                "js/lib/a.js",
                "js/lib/b.js",
                "js/pages/c.js",
                "js/lib/side.js",
                "js/lib/d.js",
                "js/lib/f.js",
                "js/lib/g.js",
            ],
        )

    def test_missing_module(self):
        """A module that is not a static file is an error, so a typo in a template does not go unnoticed."""
        with self.assertRaisesMessage(ValueError, "The module js/pages/missing.js is not a static file"):
            modules.module_graph("js/pages/missing.js")


class GraphTests(ModuleGraphTestCase):
    """All modules a module imports, directly or indirectly."""

    def test_transitive_and_cycles(self):
        """Indirect imports are found once each, in the order they are found; cycles end, the module itself is left
        out."""
        self.use_static(
            {
                "js/page.js": 'import "./a.js";\nimport "./b.js";',
                "js/a.js": 'import "./c.js";\nimport "./page.js";',
                "js/b.js": 'import "./c.js";\nimport "./a.js";',
                "js/c.js": 'import "./b.js";',
            }
        )
        self.assertEqual(modules.module_graph("js/page.js"), ("js/a.js", "js/b.js", "js/c.js"))

    def test_cached_in_production(self):
        """The files are read once in production and on every render during development."""
        self.use_static({"js/page.js": 'import "./a.js";', "js/a.js": ""})
        read = modules._imports  # pylint: disable=protected-access
        with mock.patch.object(modules, "_imports", wraps=read) as imports:
            with override_settings(DEBUG=False):
                modules.module_graph("js/page.js")
                modules.module_graph("js/page.js")
            self.assertEqual(imports.call_count, 2)  # page.js and a.js, once
            with override_settings(DEBUG=True):
                modules.module_graph("js/page.js")
                modules.module_graph("js/page.js")
            self.assertEqual(imports.call_count, 6)

    def test_pages(self):
        """The page modules import the library modules, also indirectly; uPlot is loaded on demand only."""
        for page in PAGES:
            with self.subTest(page=page):
                self.assertTrue(modules.module_graph(f"js/pages/{page}.js"))
        self.assertIn("js/lib/api.js", modules.module_graph("js/pages/topology.js"))
        # topology.js -> topology/render.js -> live/channels.js
        self.assertIn("js/live/channels.js", modules.module_graph("js/pages/topology.js"))
        self.assertNotIn("vendor/uplot/uPlot.esm.js", modules.module_graph("js/pages/live.js"))


class ModuleScriptTests(ModuleGraphTestCase):
    """The rendered tag."""

    def render(self, source):
        """Render ``source`` after loading the tag library."""
        return Template("{% load modules %}" + source).render(Context())

    def test_script_with_preloads(self):
        """The preload links come first, then the script."""
        self.use_static({"js/page.js": 'import "./a.js";', "js/a.js": 'import "./b.js";', "js/b.js": ""})
        self.assertEqual(
            self.render("{% module_script 'js/page.js' %}"),
            '<link rel="modulepreload" href="/static/js/a.js">'
            '<link rel="modulepreload" href="/static/js/b.js">'
            '<script type="module" src="/static/js/page.js"></script>',
        )

    def test_no_duplicates(self):
        """Modules preloaded or loaded by an earlier tag of the page are not preloaded again."""
        self.use_static(
            {
                "js/header.js": 'import "./lib.js";',
                "js/page.js": 'import "./lib.js";\nimport "./header.js";\nimport "./own.js";',
                "js/lib.js": "",
                "js/own.js": "",
            }
        )
        self.assertEqual(
            self.render("{% module_script 'js/header.js' %}{% module_script 'js/page.js' %}"),
            '<link rel="modulepreload" href="/static/js/lib.js">'
            '<script type="module" src="/static/js/header.js"></script>'
            '<link rel="modulepreload" href="/static/js/own.js">'
            '<script type="module" src="/static/js/page.js"></script>',
        )

    def test_url_escaped(self):
        """The URLs are escaped."""
        self.use_static({'js/a"b.js': ""})
        self.assertIn('src="/static/js/a%22b.js"', self.render("{% module_script 'js/a\"b.js' %}"))
