"""Forms of the server-rendered pages: the profile of the signed-in user (see :func:`web.views.profile`)."""

from typing import Any

from django import forms
from django.contrib.auth.models import AbstractUser

from service.users import clean_user_data, email_in_use

PROFILE_FIELDS = ("first_name", "last_name", "email")


class ProfileForm(forms.Form):
    """
    The name and the email address of the signed-in user.

    The values are validated like those of the user management of the admin settings
    (:func:`service.users.clean_user_data`): the email address is optional, but no other user may have it, ignoring
    the case (:func:`service.users.email_in_use`), so that it can be used to sign in.
    """

    first_name = forms.CharField(label="First name", required=False, strip=False)
    last_name = forms.CharField(label="Last name", required=False, strip=False)
    email = forms.CharField(label="Email", required=False, strip=False)

    def __init__(self, user: AbstractUser, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("initial", {name: getattr(user, name) for name in PROFILE_FIELDS})
        super().__init__(*args, **kwargs)
        self.user = user

    def clean(self) -> dict[str, Any]:
        cleaned, errors = clean_user_data(super().clean() or {}, frozenset(PROFILE_FIELDS))
        if "email" in cleaned and (message := email_in_use(cleaned["email"], exclude=self.user)) is not None:
            errors["email"] = [message]
        self.cleaned_data.update(cleaned)
        for name, messages in errors.items():
            for message in messages:
                self.add_error(name, message)
        return self.cleaned_data

    def save(self) -> list[str]:
        """
        Store the values. The form must be valid.

        Returns
        -------
        list of str
            The fields whose value changed.
        """
        changed = [name for name in PROFILE_FIELDS if getattr(self.user, name) != self.cleaned_data[name]]
        for name in changed:
            setattr(self.user, name, self.cleaned_data[name])
        if changed:
            self.user.save(update_fields=changed)
        return changed
