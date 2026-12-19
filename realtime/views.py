"""
Views of the live data JSON API.

All views are async, because the hub and the MQTT listener live on the event loop of the ASGI server. Every view
starts the MQTT listener if it is not running yet. The live data itself is pushed to the pages over their WebSocket
(the stream ``data``, see :mod:`realtime.consumers`).

Values that are NaN or +-Infinity (overloads) are not valid JSON and are sent as ``null`` everywhere in this API.
"""

from typing import Any
from uuid import UUID

from django.http import HttpRequest, JsonResponse
from django.http.response import HttpResponseBase
from django.views.decorators.http import require_GET

from core.api import async_api_login_required, error_response
from realtime import snapshots
from realtime.hub import get_hub, json_safe
from realtime.mqtt import ensure_listener_started
from realtime.topics import parse_topic_filters


def _json_response(data: Any) -> JsonResponse:
    """Create a JSON response that refuses non-finite floats, which are not valid JSON."""
    return JsonResponse(data, safe=False, json_dumps_params={"allow_nan": False})


def get_topic_filters(request: HttpRequest) -> tuple[str, ...]:
    """
    Return the topic filters passed as ``topic`` query parameters.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    tuple of str
        The unique topic filters in the given order. Empty if no filter was given.

    Raises
    ------
    ValueError
        If a filter is invalid or there are too many filters.
    """
    return parse_topic_filters(request.GET.getlist("topic"))


@require_GET
@async_api_login_required
async def channels(request: HttpRequest) -> HttpResponseBase:
    """
    Return the known channels with their metadata and latest value.

    Parameters
    ----------
    request: HttpRequest
        The request. Optional ``topic`` query parameters (MQTT topic filters) restrict the list.

    Returns
    -------
    HttpResponseBase
        A JSON list of channels, see :meth:`realtime.hub.Channel.as_dict`, or a 400 error.
    """
    try:
        topic_filters = get_topic_filters(request)
    except ValueError as exc:
        return error_response("Invalid topic filter.", status=400, details=str(exc))
    ensure_listener_started()
    return _json_response(snapshots.channels(topic_filters))


@require_GET
@async_api_login_required
async def history(request: HttpRequest) -> HttpResponseBase:
    """
    Return the buffered data points of the channels, so that a newly opened plot can be pre-filled.

    Parameters
    ----------
    request: HttpRequest
        The request. Optional ``topic`` query parameters (MQTT topic filters) restrict the channels. The optional
        ``since`` query parameter (Unix timestamp) only returns points newer than this timestamp.

    Returns
    -------
    HttpResponseBase
        A JSON list with one object per channel with the metadata of :meth:`realtime.hub.Channel.as_dict` (without
        ``value`` and ``timestamp``) and the columns ``timestamps``, ``values`` and ``sids``, oldest first. ``sids``
        holds the id of the channel of the sensor of each point: a sensor may publish several readings with different
        ids and the same timestamp to one topic. A 400 error if a parameter is invalid.
    """
    try:
        topic_filters = get_topic_filters(request)
        since = float(request.GET.get("since", "-inf"))
    except ValueError as exc:
        return error_response("Invalid query parameter.", status=400, details=str(exc))
    ensure_listener_started()
    result = []
    for channel in get_hub().channels(topic_filters):
        points = [point for point in channel.history if point.timestamp > since]
        data = channel.as_dict()
        del data["value"], data["timestamp"]
        data["timestamps"] = [point.timestamp for point in points]
        data["values"] = [json_safe(point.value) for point in points]
        data["sids"] = [point.sid for point in points]
        result.append(data)
    return _json_response(result)


@require_GET
@async_api_login_required
async def devices(request: HttpRequest) -> HttpResponseBase:  # pylint: disable=unused-argument
    """
    Return the Kraken nodes, the hosts they serve and the devices the hosts currently see, see
    :mod:`realtime.presence`.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    HttpResponseBase
        ``{"nodes": [...], "hosts": [...], "devices": [...]}``, see
        :meth:`realtime.presence.PresenceRegistry.as_dict`. All lists are empty if the listener is not running.
    """
    ensure_listener_started()
    return _json_response(snapshots.devices())


@require_GET
@async_api_login_required
async def node_logs(request: HttpRequest, node_id: UUID) -> HttpResponseBase:  # pylint: disable=unused-argument
    """
    Return the last log entries a Kraken node published per log level, see :mod:`realtime.presence`.

    Parameters
    ----------
    request: HttpRequest
        The request.
    node_id: UUID
        The id of the node.

    Returns
    -------
    HttpResponseBase
        ``{"node_id": str, "critical": [...] | null, "error": ..., "warning": ..., "info": ..., "debug": ...}``, see
        :meth:`realtime.presence.PresenceRegistry.logs`. A list is null, if the node did not publish it or the listener
        is not running.
    """
    ensure_listener_started()
    return _json_response(snapshots.node_logs(str(node_id)))


@require_GET
@async_api_login_required
async def status(request: HttpRequest) -> HttpResponseBase:  # pylint: disable=unused-argument
    """
    Return the state of the MQTT listener.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    HttpResponseBase
        The listener state, see :func:`realtime.mqtt.get_listener_status`, plus the number of ``channels`` and
        ``subscribers`` of the hub.
    """
    ensure_listener_started()
    return _json_response(snapshots.status())
