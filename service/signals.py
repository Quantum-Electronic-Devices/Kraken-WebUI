"""Keep the cache of :mod:`service.effective` in sync with the database, and the password flag in the session."""

from typing import Any

from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from service import effective, password_change
from service.models import ServiceSettings


@receiver(post_save, sender=ServiceSettings)
def settings_saved(sender: Any, instance: ServiceSettings, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """Replace the cached values with the saved ones."""
    effective.store(instance)


@receiver(post_delete, sender=ServiceSettings)
def settings_deleted(sender: Any, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """Forget the cached values. They are read again on next use."""
    effective.invalidate()


@receiver(user_logged_in)
def copy_password_flag(sender: Any, request: Any, user: Any, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """Copy whether the user must change the password into the new session, see :mod:`service.password_change`."""
    password_change.remember_in_session(request, user)
