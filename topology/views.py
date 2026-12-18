"""Views of the topology JSON API."""

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET

from configdb.repository import DatabaseRefused, DatabaseUnavailable, get_repository
from configdb.views import database_error_response
from core.api import api_login_required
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
    except (DatabaseRefused, DatabaseUnavailable) as exc:
        return database_error_response(exc)
    return JsonResponse(result)
