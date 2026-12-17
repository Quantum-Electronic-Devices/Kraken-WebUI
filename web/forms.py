"""Forms of the server-rendered pages: the profile of the signed-in user (see :func:`web.views.profile`)."""

from typing import Any

from django import forms
from django.contrib.auth.models import AbstractUser

from core.ratelimit import RateLimit
from service.users import clean_user_data, email_in_use

PROFILE_FIELDS = ("first_name", "last_name", "email")
# The error of an address of another user. Unlike the user management of the admins, it does not name that user: any
# user could find out the username that belongs to an address.
EMAIL_IN_USE = "The email address is already used by another user."
EMAIL_CHANGES_LIMIT = "Too many email changes. Try again later."

# The new email addresses a user may try per hour: the answer tells whether an address is used by another user, so the
# limit keeps a user from testing a list of addresses
EMAIL_CHANGES_PER_USER = RateLimit(3, 60 * 60)


class ProfileForm(forms.Form):
    """
    The name and the email address of the signed-in user.

    The values are validated like those of the user management of the admin settings
    (:func:`service.users.clean_user_data`): the email address is optional, but no other user may have it, ignoring
    the case (:func:`service.users.email_in_use`), so that it can be used to sign in. The error does not tell who has
    the address.

    Someone else, e.g. an admin, may change the values while the page is open. The page sends the values it was loaded
    with (``base_<field>``, see :attr:`base`) and the values are merged three-way, like the admin settings: a field the
    user did not change takes the current value, a field only the user changed keeps theirs, and a field both changed
    differently is a conflict. A conflict is not saved: the field shows the current value in its error, and saving again
    keeps the user's value, because the page then sends the current value as its base.
    """

    first_name = forms.CharField(label="First name", required=False, strip=False)
    last_name = forms.CharField(label="Last name", required=False, strip=False)
    email = forms.CharField(label="Email", required=False, strip=False)

    def __init__(self, user: AbstractUser, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("initial", {name: getattr(user, name) for name in PROFILE_FIELDS})
        super().__init__(*args, **kwargs)
        self.user = user
        # The fields that took a value changed by someone else since the page was loaded
        self.merged: list[str] = []

    @property
    def base(self) -> dict[str, str]:
        """The current values: the page sends them back as ``base_<field>``, the base of the three-way merge."""
        return {name: getattr(self.user, name) for name in PROFILE_FIELDS}

    def _merge(self, cleaned: dict[str, Any], errors: dict[str, list[str]]) -> None:
        """Merge the values of the form with the current ones, see the class docstring."""
        merged_data = {name: self.data.get(name) for name in self.data}  # A copy, the data of a request is immutable
        for name, current in self.base.items():
            base = self.data.get(f"base_{name}")
            mine = cleaned.get(name)
            if base is None or name in errors or mine == current or current == base:
                continue  # No base (an old page), an invalid value, nothing to merge, or only the user changed it
            if mine == base:
                # Only someone else changed it: take their value, also into the form if it is shown again
                cleaned[name] = current
                merged_data[name] = current
                self.merged.append(name)
            else:
                now = f"to “{current}”" if current else "to empty"
                errors[name] = [f"Changed meanwhile {now}. Save again to replace it with your value."]
        self.data = merged_data

    def clean(self) -> dict[str, Any]:
        cleaned, errors = clean_user_data(super().clean() or {}, frozenset(PROFILE_FIELDS))
        self._merge(cleaned, errors)
        email = cleaned.get("email")
        if email and email.lower() != (self.user.email or "").lower():
            if not EMAIL_CHANGES_PER_USER.hit(str(self.user.pk)):
                errors["email"] = [EMAIL_CHANGES_LIMIT]
            elif email_in_use(email, exclude=self.user) is not None:
                errors["email"] = [EMAIL_IN_USE]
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
