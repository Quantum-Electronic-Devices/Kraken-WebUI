"""
Keep the cache of :mod:`service.effective` in sync with the database and the password flag in the session, and end the
sessions of deactivated users.
"""

from typing import Any

from django.contrib.auth import SESSION_KEY
from django.contrib.auth.signals import user_logged_in
from django.contrib.sessions.models import Session
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from service import effective, password_change
from service.models import ServiceSettings, User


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


@receiver(post_save, sender=User)
def end_sessions_of_inactive_user(
    sender: Any, instance: User, **kwargs: Any  # pylint: disable=unused-argument
) -> None:
    """
    Delete the sessions of a deactivated user. They are refused while the user is inactive, but a session that is
    kept would go on once the user is reactivated: whoever took an account over must not get it back with it.
    """
    if instance.is_active:
        return
    for session in Session.objects.filter(expire_date__gt=timezone.now()):
        if session.get_decoded().get(SESSION_KEY) == str(instance.pk):
            session.delete()
