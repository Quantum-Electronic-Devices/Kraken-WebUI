"""
The JSON API of the configuration database.

``GET schema/``
    All collections with their label, description, form descriptors (see :mod:`configdb.schema_ui`) and JSON schema.
``GET <slug>/``, ``POST <slug>/``
    List all documents of a collection or create a new one (``201``).
``GET|PUT|PATCH|DELETE <slug>/<uuid>/``
    Read, replace, partially update or delete (``204``) a document.

Errors: ``404`` unknown collection or document, ``422`` validation failed (``details`` holds the pydantic errors),
``409`` duplicate unique key, ``503`` database unavailable, ``405`` method not allowed.
"""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from django.http import HttpRequest, HttpResponse, JsonResponse

from core.api import api_login_required, error_response, parse_json_body, staff_required_for_writes
from service.effective import redact_config_database

from .repository import (
    DatabaseUnavailable,
    DuplicateKey,
    RepositoryError,
    ValidationFailed,
    get_repository,
)
from .schema import COLLECTIONS
from .schema_ui import describe_model


def _method_not_allowed(allowed: tuple[str, ...]) -> JsonResponse:
    response = error_response("Method not allowed.", status=405)
    response["Allow"] = ", ".join(allowed)
    return response


def _repository_error_response(exc: RepositoryError) -> JsonResponse:
    """Translate an error of the repository to the matching HTTP response."""
    if isinstance(exc, ValidationFailed):
        return error_response(str(exc), status=422, details=exc.errors)
    if isinstance(exc, DuplicateKey):
        return error_response(str(exc), status=409, details={"fields": list(exc.fields)})
    if isinstance(exc, DatabaseUnavailable):
        # pymongo may echo parts of the URI: never return a password to the browser.
        details = redact_config_database(str(exc))
        return error_response("The configuration database is unavailable.", status=503, details=details)
    # UnknownCollection and DocumentNotFound
    return error_response(str(exc), status=404)


def _handle(request: HttpRequest, allowed: tuple[str, ...], action: Callable[[], HttpResponse]) -> HttpResponse:
    """Check the method and permissions, then run the action and translate repository errors."""
    if request.method not in allowed:
        return _method_not_allowed(allowed)
    forbidden = staff_required_for_writes(request)
    if forbidden is not None:
        return forbidden
    try:
        return action()
    except ValueError as exc:  # Invalid JSON body
        return error_response(str(exc), status=400)
    except RepositoryError as exc:
        return _repository_error_response(exc)


@api_login_required
def schema(request: HttpRequest) -> HttpResponse:
    """Describe all collections, including the form descriptors and the JSON schema of their documents."""

    def action() -> HttpResponse:
        collections: list[dict[str, Any]] = [
            {
                "slug": spec.slug,
                "collection": spec.collection,
                "label": spec.label,
                "description": spec.description,
                "unique_fields": list(spec.unique_fields),
                "form": describe_model(spec.model),
                "json_schema": spec.model.model_json_schema(),
            }
            for spec in COLLECTIONS.values()
        ]
        return JsonResponse({"collections": collections})

    return _handle(request, ("GET",), action)


@api_login_required
def collection(request: HttpRequest, slug: str) -> HttpResponse:
    """List the documents of a collection (GET) or create a new document (POST)."""

    def action() -> HttpResponse:
        repository = get_repository()
        if request.method == "POST":
            return JsonResponse(repository.create(slug, parse_json_body(request)), status=201)
        return JsonResponse({"documents": repository.list(slug)})

    return _handle(request, ("GET", "POST"), action)


@api_login_required
def document(request: HttpRequest, slug: str, doc_id: UUID) -> HttpResponse:
    """Read (GET), replace (PUT), partially update (PATCH) or delete (DELETE) a document."""

    def action() -> HttpResponse:
        repository = get_repository()
        if request.method == "DELETE":
            repository.delete(slug, doc_id)
            return HttpResponse(status=204)
        if request.method in ("PUT", "PATCH"):
            data = parse_json_body(request)
            return JsonResponse(repository.update(slug, doc_id, data, partial=request.method == "PATCH"))
        return JsonResponse(repository.get(slug, doc_id))

    return _handle(request, ("GET", "PUT", "PATCH", "DELETE"), action)
