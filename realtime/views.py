"""
Views of the live data JSON API.

All views are async, because the hub and the MQTT listener live on the event loop of the ASGI server. Every view
starts the MQTT listener if it is not running yet.

The live stream (``stream/``) uses Server-Sent Events. The stream starts with a ``retry:`` field. Data points are
collected for ``BATCH_INTERVAL`` seconds and then sent as one ``data`` event containing a JSON array::

    retry: 5000

    event: data
    data: [{"topic":"sensors/lab1/temperature","timestamp":1700000000.5,"value":21.5,"unit":"°C","uuid":"...","sid":0}]

If the browser cannot keep up, the oldest points are dropped and an ``overflow`` event with the number of dropped
points is sent: ``event: overflow`` / ``data: {"dropped": 42}``. If there is no data, a ``: keepalive`` comment is sent
every ``KEEPALIVE_INTERVAL`` seconds.

Values that are NaN or +-Infinity (overloads) are not valid JSON and are sent as ``null`` everywhere in this API.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from django.http import HttpRequest, JsonResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.views.decorators.http import require_GET

from core.api import async_api_login_required, error_response
from core.shutdown import install_shutdown_handlers
from realtime.hub import Subscription, get_hub, json_safe
from realtime.mqtt import ensure_listener_started, get_listener_status, get_presence
from realtime.presence import LOG_KINDS
from realtime.topics import validate_topic_filter

# The time in seconds data points are collected before they are sent as one event.
BATCH_INTERVAL = 0.2
# The maximum time in seconds without any data before a keepalive comment is sent.
KEEPALIVE_INTERVAL = 15.0
# The time in milliseconds the browser waits before reconnecting a lost stream.
RETRY_MILLISECONDS = 5000
# The maximum number of topic filters per request.
MAX_TOPIC_FILTERS = 100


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
    topic_filters = tuple(dict.fromkeys(request.GET.getlist("topic")))
    if len(topic_filters) > MAX_TOPIC_FILTERS:
        raise ValueError(f"At most {MAX_TOPIC_FILTERS} topics are allowed.")
    for topic_filter in topic_filters:
        validate_topic_filter(topic_filter)
    return topic_filters


def format_batch(subscription: Subscription) -> str:
    """
    Format the buffered points of a subscription as Server-Sent Events.

    Parameters
    ----------
    subscription: Subscription
        The subscription.

    Returns
    -------
    str
        An ``overflow`` event if points were dropped, followed by a ``data`` event if there are points. An empty string
        if there is nothing to send.
    """
    chunks = []
    dropped = subscription.take_dropped()
    if dropped:
        chunks.append(f"event: overflow\ndata: {json.dumps({'dropped': dropped})}\n\n")
    points = subscription.drain()
    if points:
        data = json.dumps([point.as_dict() for point in points], separators=(",", ":"), allow_nan=False)
        chunks.append(f"event: data\ndata: {data}\n\n")
    return "".join(chunks)


async def event_stream(topic_filters: tuple[str, ...]) -> AsyncIterator[str]:
    """
    Generate the Server-Sent Events of the live stream.

    The subscription is created when the generator is first iterated and closed when the generator is closed or
    cancelled, i.e. when the client disconnects.

    Parameters
    ----------
    topic_filters: tuple of str
        Valid MQTT topic filters. If empty, all topics are streamed.

    Yields
    ------
    str
        The events.
    """
    loop = asyncio.get_running_loop()
    with get_hub().subscribe(topic_filters) as subscription:
        yield f"retry: {RETRY_MILLISECONDS}\n\n"
        last_write = loop.time()
        while not subscription.closed:
            if await subscription.wait(max(0.0, KEEPALIVE_INTERVAL - (loop.time() - last_write))):
                # Collect the points arriving during the batch interval, so that they are sent as one event.
                await asyncio.sleep(BATCH_INTERVAL)
                chunk = format_batch(subscription)
                if chunk:
                    yield chunk
                    last_write = loop.time()
            else:
                yield ": keepalive\n\n"
                last_write = loop.time()


@require_GET
@async_api_login_required
async def stream(request: HttpRequest) -> HttpResponseBase:
    """
    Stream the live data as Server-Sent Events, see the module docstring for the format.

    Parameters
    ----------
    request: HttpRequest
        The request. Optional ``topic`` query parameters (MQTT topic filters, may be repeated) restrict the stream.

    Returns
    -------
    HttpResponseBase
        The ``text/event-stream`` response or a 400 error if a topic filter is invalid.
    """
    try:
        topic_filters = get_topic_filters(request)
    except ValueError as exc:
        return error_response("Invalid topic filter.", status=400, details=str(exc))
    # The stream ends at once, when the server shuts down. See core.shutdown.
    install_shutdown_handlers()
    ensure_listener_started()
    response = StreamingHttpResponse(event_stream(topic_filters), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"  # Disable the buffering of reverse proxies like nginx
    return response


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
    return _json_response([channel.as_dict() for channel in get_hub().channels(topic_filters)])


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
        ``value`` and ``timestamp``) and the columns ``timestamps`` and ``values``, oldest first. A 400 error if a
        parameter is invalid.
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
    presence = get_presence()
    return _json_response(presence.as_dict() if presence is not None else {"nodes": [], "hosts": [], "devices": []})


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
    presence = get_presence()
    logs = presence.logs(str(node_id)) if presence is not None else dict.fromkeys(LOG_KINDS)
    return _json_response({"node_id": str(node_id)} | logs)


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
    hub = get_hub()
    return _json_response(get_listener_status() | {"channels": hub.channel_count, "subscribers": hub.subscriber_count})
