"""Keep the cache of :mod:`service.effective` in sync with the database."""

from typing import Any

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from service import effective
from service.models import ServiceSettings


@receiver(post_save, sender=ServiceSettings)
def settings_saved(sender: Any, instance: ServiceSettings, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """Replace the cached values with the saved ones."""
    effective.store(instance)


@receiver(post_delete, sender=ServiceSettings)
def settings_deleted(sender: Any, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """Forget the cached values. They are read again on next use."""
    effective.invalidate()
