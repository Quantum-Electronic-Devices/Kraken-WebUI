"""The storage of the static files in production."""

from servestatic.storage import CompressedManifestStaticFilesStorage


class StaticFilesStorage(CompressedManifestStaticFilesStorage):  # pylint: disable=too-many-ancestors  # Django's mixins
    """
    Hashed and compressed static files, whose JavaScript module imports point to the hashed files as well.

    The templates load the hashed page scripts, but without rewriting their imports (``from "../lib/api.js"``) the
    modules they import were served under their plain names: with a short cache lifetime instead of an immutable one,
    and a browser could mix modules of two releases after an update.
    """

    support_js_module_import_aggregation = True
