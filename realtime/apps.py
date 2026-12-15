"""App configuration of the realtime app."""

from django.apps import AppConfig


class RealtimeConfig(AppConfig):
    """See the package docstring."""

    name = "realtime"

    def ready(self) -> None:
        """Connect the signals that close the WebSocket connections of ended sessions, see :mod:`realtime.signals`."""
        # pylint: disable=import-outside-toplevel  # the models are not ready when this module is imported
        from django.contrib.auth import get_user_model
        from django.contrib.auth.signals import user_logged_out
        from django.db.models.signals import post_delete, post_save

        from realtime import signals
        from service.models import UserProfile

        user_model = get_user_model()
        user_logged_out.connect(signals.user_logged_out, dispatch_uid="realtime.user_logged_out")
        post_save.connect(signals.user_changed, sender=user_model, dispatch_uid="realtime.user_saved")
        post_save.connect(
            signals.email_verification_changed, sender=UserProfile, dispatch_uid="realtime.email_verification_saved"
        )
        post_delete.connect(signals.user_changed, sender=user_model, dispatch_uid="realtime.user_deleted")
