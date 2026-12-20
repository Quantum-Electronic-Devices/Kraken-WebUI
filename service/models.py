"""
The user model, the settings stored by the admin settings page, and when the user accounts were last changed.
"""

import uuid
from typing import Any

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models

SINGLETON_PK = 1


class User(AbstractUser):
    """
    A user of the web interface (``AUTH_USER_MODEL``): Django's user, keyed by a random UUID.

    The UUID identifies the user everywhere: in the URLs of the API, the live updates, the sessions and the links that
    are mailed. The username is only the name to sign in with and the label that is shown.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)


class ServiceSettings(models.Model):
    """
    The settings overridden on the admin settings page. There is only one row (``pk=1``).

    Every field is optional: None means "not set on the settings page", i.e. the value from the environment or the
    built-in default is used. The passwords are stored in plain text, because they are needed to connect. The SQLite
    database must therefore be protected like the environment file.
    """

    config_db_host = models.CharField(max_length=2048, null=True, blank=True)
    config_db_username = models.CharField(max_length=255, null=True, blank=True)
    config_db_password = models.CharField(max_length=255, null=True, blank=True)
    config_db_name = models.CharField(max_length=63, null=True, blank=True)
    config_db_timeout = models.FloatField(null=True, blank=True)

    data_db_host = models.CharField(max_length=2048, null=True, blank=True)
    data_db_username = models.CharField(max_length=255, null=True, blank=True)
    data_db_password = models.CharField(max_length=255, null=True, blank=True)
    data_db_name = models.CharField(max_length=63, null=True, blank=True)
    data_db_timeout = models.FloatField(null=True, blank=True)

    mqtt_hosts = models.CharField(max_length=2048, null=True, blank=True)
    mqtt_username = models.CharField(max_length=255, null=True, blank=True)
    mqtt_password = models.CharField(max_length=255, null=True, blank=True)
    mqtt_topics = models.CharField(max_length=4096, null=True, blank=True)
    realtime_history_size = models.PositiveIntegerField(null=True, blank=True)

    session_days = models.PositiveSmallIntegerField(null=True, blank=True)
    log_level = models.CharField(max_length=8, null=True, blank=True)

    # A URL whose scheme selects the encryption, e.g. smtp+ssl://example.com, see service.smtp_url
    email_host = models.CharField(max_length=255, null=True, blank=True)
    email_username = models.CharField(max_length=255, null=True, blank=True)
    email_password = models.CharField(max_length=255, null=True, blank=True)
    email_from = models.CharField(max_length=255, null=True, blank=True)
    email_timeout = models.FloatField(null=True, blank=True)

    updated_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = "service settings"
        verbose_name_plural = "service settings"

    def __str__(self) -> str:
        return "Service settings"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the singleton. The primary key is always :data:`SINGLETON_PK`."""
        self.pk = SINGLETON_PK
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "ServiceSettings":
        """
        Return the stored settings, creating the (empty) row if it does not exist yet.

        Returns
        -------
        ServiceSettings
            The singleton.
        """
        instance, _ = cls.objects.select_related("updated_by").get_or_create(pk=SINGLETON_PK)
        return instance


class AccountsChange(models.Model):
    """
    When and by whom the user accounts were last changed: by an admin on the users page, or by a user on the profile
    page. There is only one row (``pk=1``). Sign-ins do not count.
    """

    updated_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = "change of the user accounts"
        verbose_name_plural = "changes of the user accounts"

    def __str__(self) -> str:
        return "Last change of the user accounts"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the singleton. The primary key is always :data:`SINGLETON_PK`."""
        self.pk = SINGLETON_PK
        super().save(*args, **kwargs)


class UserProfile(models.Model):
    """
    What Kraken stores about a user next to Django's user model: whether the user confirmed the email address, whether
    the user must change the password an admin set, and when and by whom the role was last changed.

    A user without a profile counts as confirmed: the addresses stored before the profiles existed and the addresses set
    by an admin are trusted. An address a user enters on the profile page is not, until the user opens the link mailed
    to it (see :mod:`service.verification`). A user without a profile need not change the password (see
    :mod:`service.password_change`).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE, related_name="kraken_profile"
    )
    email_verified = models.BooleanField(default=True)
    must_change_password = models.BooleanField(default=False)
    # The last change of the role by an admin, see service.users.record_role_change(); shown on the users page when
    # another admin changed the role meanwhile. None before the first change, and the admin once deleted.
    role_changed_at = models.DateTimeField(null=True, blank=True)
    role_changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def __str__(self) -> str:
        return f"Profile of {self.user}"
