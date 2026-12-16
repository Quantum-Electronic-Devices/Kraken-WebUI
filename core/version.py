"""The version of the web interface: on the login page, in the API and in the banner at the start."""

from importlib.metadata import PackageNotFoundError, version


def app_version() -> str:
    """Return the installed version of the web interface or "dev" when running from a source checkout."""
    try:
        return version("kraken-webui")
    except PackageNotFoundError:
        return "dev"
