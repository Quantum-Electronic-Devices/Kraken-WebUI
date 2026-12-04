"""Views of the topology JSON API."""

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET

from configdb.repository import DatabaseRefused, DatabaseUnavailable, get_repository
from core.api import api_login_required, error_response
from service import mongo_uri
from topology.graph import build_graph


@require_GET
@api_login_required
def graph(request: HttpRequest) -> JsonResponse:  # pylint: disable=unused-argument
    """
    Return the topology graph built from the configuration database.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    JsonResponse
        The graph as documented in :mod:`topology.graph`, or a 503 error if the database is unavailable,
        502 if it refused the request.
    """
    try:
        repository = get_repository()
        result = build_graph(
            repository.list("hosts"),
            repository.list("generic-sensors"),
            repository.list("tinkerforge-sensors"),
            repository.list("labnode-sensors"),
        )
    except DatabaseRefused as exc:
        return error_response(mongo_uri.redact(str(exc)), status=502)
    except DatabaseUnavailable as exc:
        # pymongo may echo parts of the URI: never return a password to the browser.
        details = mongo_uri.redact(str(exc)) or None
        return error_response("The configuration database is unavailable.", status=503, details=details)
    return JsonResponse(result)
