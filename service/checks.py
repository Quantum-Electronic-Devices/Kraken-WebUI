"""
System checks of the service app.

Users can sign in with their email address (see :mod:`service.backends`), which only works for an address that belongs
to a single user. The web interface keeps the addresses unique, but users created otherwise (e.g. with
``createsuperuser`` or before the addresses were checked) may share one. The check needs the database, so Django runs
it with ``migrate`` (at every start of the Docker image) and ``check --database default``, not with every command.
"""

from collections import defaultdict
from typing import Any

from django.contrib.auth import get_user_model
from django.core.checks import CheckMessage, Tags, Warning, register  # pylint: disable=redefined-builtin
from django.db import DatabaseError, router


@register(Tags.database)
def check_shared_emails(app_configs: Any = None, databases: Any = None, **kwargs: Any) -> list[CheckMessage]:
    """
    Warn about email addresses shared by several active users, ignoring the case.

    Parameters
    ----------
    app_configs: list or None
        The apps to check, unused: the users belong to the project.
    databases: list of str or None
        The databases that may be queried. The check does nothing unless the database of the users is among them.
    **kwargs
        Unused.

    Returns
    -------
    list of Warning
        One warning (``service.W001``) per shared address.
    """
    del app_configs, kwargs
    model = get_user_model()
    alias = router.db_for_read(model)
    if alias not in (databases or ()):
        return []
    try:
        users = list(
            model._default_manager.using(alias)  # pylint: disable=protected-access
            .filter(is_active=True)
            .exclude(email="")
            .order_by("username")
            .values_list("username", "email")
        )
    except DatabaseError:  # Not migrated yet
        return []
    owners: dict[str, list[str]] = defaultdict(list)
    for username, email in users:
        owners[email.lower()].append(username)
    return [
        Warning(
            f"Several active users share the email address {email!r}: {', '.join(map(repr, names))}.",
            hint="None of them can sign in with this address. Give each user its own address on the admin users page.",
            obj=model,
            id="service.W001",
        )
        for email, names in sorted(owners.items())
        if len(names) > 1
    ]
