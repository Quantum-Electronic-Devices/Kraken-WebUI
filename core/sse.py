"""
The response of a Server-Sent Events stream, shared by the live data (:mod:`realtime.views`) and the changes of the
configuration database (:mod:`configdb.views`).
"""

from collections.abc import AsyncIterator

from django.http import StreamingHttpResponse

from core.shutdown import install_shutdown_handlers


def event_stream_response(events: AsyncIterator[str]) -> StreamingHttpResponse:
    """
    Return the response that streams Server-Sent Events.

    The response is neither cached nor buffered by a reverse proxy, and the stream ends at once when the server shuts
    down, see :mod:`core.shutdown`.

    Parameters
    ----------
    events: AsyncIterator of str
        Generates the events, e.g. ``"event: status\\ndata: {}\\n\\n"``.

    Returns
    -------
    StreamingHttpResponse
        The ``text/event-stream`` response.
    """
    install_shutdown_handlers()
    response = StreamingHttpResponse(events, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"  # Disable the buffering of reverse proxies like nginx
    return response
