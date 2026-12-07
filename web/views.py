"""
Page shells of the web interface.

Each page renders the site layout and a mount element that carries the URLs of the JSON API endpoints in ``data-*``
attributes. The page's JavaScript module (``static/js/pages/<page>.js``) reads them and renders the content, so the
views stay thin and all data access goes through the tested API.
"""

from importlib.metadata import PackageNotFoundError, version
from typing import Any
from uuid import UUID

from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from configdb.schema import COLLECTIONS
from service import effective
from web.live_line import config_live_line

SECONDS_PER_DAY = 24 * 60 * 60


def app_version() -> str:
    """Return the installed version of the web interface or "dev" when running from a source checkout."""
    try:
        return version("kraken-webui")
    except PackageNotFoundError:
        return "dev"


class LoginView(auth_views.LoginView):
    """
    The login page. Without "keep me signed in" the session ends when the browser is closed, with it the session lasts
    the effective ``session_days`` (see :mod:`service.effective`). A changed session length applies to future logins.
    """

    extra_context = {"version": app_version()}

    def form_valid(self, form: Any) -> HttpResponse:
        response = super().form_valid(form)
        if self.request.POST.get("remember_me"):
            self.request.session.set_expiry(effective.value("session_days") * SECONDS_PER_DAY)
        else:
            self.request.session.set_expiry(0)
        return response


def _collections() -> list[dict[str, str]]:
    """The collection tabs of the configuration pages."""
    return [
        {"slug": spec.slug, "label": spec.label, "url": reverse("web:config-list", args=[spec.slug])}
        for spec in COLLECTIONS.values()
    ]


def _spec_or_404(slug: str) -> Any:
    try:
        return COLLECTIONS[slug]
    except KeyError:
        raise Http404(f"Unknown collection {slug!r}.") from None


@login_required
def topology(request: HttpRequest) -> HttpResponse:
    """The sensor topology graph."""
    return render(request, "web/topology.html", {"nav": "topology", "breadcrumbs": [{"label": "Topology"}]})


@login_required
def live(request: HttpRequest) -> HttpResponse:
    """The live data plots. ``?topic=`` preselects channels."""
    context = {
        "nav": "live",
        "selected_topics": request.GET.getlist("topic"),
        "breadcrumbs": [{"label": "Live data"}],
    }
    return render(request, "web/live.html", context)


@login_required
def config(request: HttpRequest) -> HttpResponse:  # pylint: disable=unused-argument
    """Redirect to the first configuration collection."""
    return redirect("web:config-list", slug=next(iter(COLLECTIONS)))


@login_required
def config_list(request: HttpRequest, slug: str) -> HttpResponse:
    """The list of documents of one configuration collection."""
    spec = _spec_or_404(slug)
    context = {
        "nav": "config",
        "spec": spec,
        "collections": _collections(),
        "breadcrumbs": [{"label": "Configuration", "url": reverse("web:config")}, {"label": spec.label}],
        "live": config_live_line(),
    }
    return render(request, "web/config_list.html", context)


@login_required
def config_edit(request: HttpRequest, slug: str, doc_id: UUID | None = None) -> HttpResponse:
    """The editor of one configuration document. Without ``doc_id`` a new document is created."""
    spec = _spec_or_404(slug)
    context = {
        "nav": "config",
        "spec": spec,
        "doc_id": doc_id,
        # The database sections of the channels are greyed out without a sensor data database
        "data_db": effective.data_database_settings()["host"] is not None,
        "breadcrumbs": [
            {"label": "Configuration", "url": reverse("web:config")},
            {"label": spec.label, "url": reverse("web:config-list", args=[slug])},
            {"label": "New" if doc_id is None else "Edit"},
        ],
    }
    return render(request, "web/config_edit.html", context)
