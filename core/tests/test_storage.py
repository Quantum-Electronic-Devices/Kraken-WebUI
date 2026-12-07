"""Tests of the storage of the static files in production."""

import json
import posixpath
import re
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

# The static imports (``from "../lib/api.js"``) and the dynamic ones (``import("../vendor/...")``) of a module
IMPORT = re.compile(r"""(?:\bfrom|\bimport\s*\()\s*["'](\.{1,2}/[^"']+)["']""")


class StaticFilesStorageTests(SimpleTestCase):
    """collectstatic writes hashed modules that import the hashed modules."""

    root: Path
    manifest: dict[str, str]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(tmp := tempfile.TemporaryDirectory())  # pylint: disable=consider-using-with
        cls.root = Path(tmp.name)
        storages = {
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "core.storage.StaticFilesStorage"},
        }
        with override_settings(STATIC_ROOT=cls.root, STORAGES=storages):
            call_command("collectstatic", interactive=False, verbosity=0)
        cls.manifest = json.loads((cls.root / "staticfiles.json").read_text(encoding="utf-8"))["paths"]

    def hashed_source(self, name):
        """The content of the hashed copy of the static file ``name``."""
        return (self.root / self.manifest[name]).read_text(encoding="utf-8")

    def test_page_imports_hashed_modules(self):
        """A page script imports the hashed library modules."""
        source = self.hashed_source("js/pages/topology.js")
        api = Path(self.manifest["js/lib/api.js"]).name
        self.assertRegex(api, r"^api\.[0-9a-f]{12}\.js$")
        self.assertIn(f'from "../lib/{api}"', source)
        self.assertNotIn('from "../lib/api.js"', source)

    def test_dynamic_import_hashed(self):
        """The dynamic import of uPlot is rewritten as well."""
        uplot = Path(self.manifest["vendor/uplot/uPlot.esm.js"]).name
        self.assertIn(f'import("../../vendor/uplot/{uplot}")', self.hashed_source("js/pages/live.js"))

    def test_all_imports_hashed(self):
        """Every relative import of every module points to a hashed file of the manifest."""
        hashed = set(self.manifest.values())
        modules = [name for name in self.manifest if name.endswith(".js")]
        self.assertGreater(len(modules), 30)
        for name in modules:
            for target in IMPORT.findall(self.hashed_source(name)):
                with self.subTest(module=name, target=target):
                    self.assertIn(
                        posixpath.normpath(posixpath.join(posixpath.dirname(self.manifest[name]), target)), hashed
                    )
