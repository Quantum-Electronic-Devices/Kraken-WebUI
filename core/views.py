"""Shared views."""

from django.http import HttpRequest, JsonResponse


def health_check(request: HttpRequest) -> JsonResponse:  # pylint: disable=unused-argument
    """The endpoint used by the Docker health check and the smoke test."""
    return JsonResponse({"status": "ok"})
