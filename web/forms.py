"""Forms of the server-rendered pages: the profile of the signed-in user (see :func:`web.views.profile`)."""

from typing import Any

from django import forms
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordMixin
from django.contrib.auth.models import AbstractUser

from core.ratelimit import EMAIL_CHANGES_PER_USER, PASSWORD_CHECKS_PER_USER
from service.users import clean_user_data, email_in_use

PROFILE_FIELDS = ("first_name", "last_name", "email")
# The error of an address of another user. Unlike the user management of the admins, it does not name that user: any
# user could find out the username that belongs to an address.
EMAIL_IN_USE = "The email address is already used by another user."
EMAIL_CHANGES_LIMIT = "Too many email changes. Try again later."
# A new email address needs the current password: someone at an unattended session could otherwise set their own address
# and take the account over with "Forgot your password?"
PASSWORD_REQUIRED = "Enter your current password to change your email address."
PASSWORD_INCORRECT = "The password is not correct."
PASSWORD_TRIES_EXCEEDED = "Too many password attempts. Try again later."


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

    A new email address (not only in another case, and not an empty one) needs the current password
    (``current_password``), checked at most ``PASSWORD_CHECKS_PER_USER`` times per user and window.
    """

    first_name = forms.CharField(label="First name", required=False, strip=False)
    last_name = forms.CharField(label="Last name", required=False, strip=False)
    email = forms.CharField(label="Email", required=False, strip=False)
    current_password = forms.CharField(label="Current password", required=False, strip=False)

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
        values = {name: value for name, value in (super().clean() or {}).items() if name in PROFILE_FIELDS}
        cleaned, errors = clean_user_data(values, frozenset(PROFILE_FIELDS))
        self._merge(cleaned, errors)
        email = cleaned.get("email")
        if email and "email" not in errors and self.email_changes(email):
            # The password first: without it, nothing about the new address is checked or counted
            self._check_password(errors)
            if "current_password" in errors:
                pass
            elif not EMAIL_CHANGES_PER_USER.hit(str(self.user.pk)):
                errors["email"] = [EMAIL_CHANGES_LIMIT]
            elif email_in_use(email, exclude=self.user) is not None:
                errors["email"] = [EMAIL_IN_USE]
        self.cleaned_data.update(cleaned)
        for name, messages in errors.items():
            for message in messages:
                self.add_error(name, message)
        return self.cleaned_data

    def email_changes(self, email: str | None) -> bool:
        """
        Whether `email` is a new address: another one than the current, ignoring the case. Removing the address is not.
        """
        return email is not None and email != "" and email.casefold() != self.user.email.casefold()

    def _check_password(self, errors: dict[str, list[str]]) -> None:
        """Check the current password of a change of the email address, see the class docstring."""
        password = self.cleaned_data.get("current_password", "")
        if not password:
            errors["current_password"] = [PASSWORD_REQUIRED]
        elif not PASSWORD_CHECKS_PER_USER.hit(str(self.user.pk)):
            errors["current_password"] = [PASSWORD_TRIES_EXCEEDED]
        elif not self.user.check_password(password):
            errors["current_password"] = [PASSWORD_INCORRECT]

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


class LimitedPasswordChangeForm(PasswordChangeForm):
    """
    The password change of the profile: the old password is checked at most ``PASSWORD_CHECKS_PER_USER`` times per
    user and window, also when it is correct, so that the form cannot be used to guess the password. Above the limit,
    the old password is not checked and the field shows :data:`PASSWORD_TRIES_EXCEEDED`.

    The new password is checked first (both fields the same, the password validators): the old password is only
    checked, and counted, once the new one is valid, so that a typo in the new password costs no check.

    The fields of the new password are ``new_password`` and ``new_password_repeated``, instead of Django's
    ``new_password1`` and ``new_password2``.
    """

    new_password, new_password_repeated = SetPasswordMixin.create_password_fields(
        label1="New password", label2="New password confirmation"
    )
    new_password1 = None  # type: ignore[assignment]  # Replaced by new_password
    new_password2 = None  # type: ignore[assignment]  # Replaced by new_password_repeated
    field_order = ["old_password", "new_password", "new_password_repeated"]

    def clean_old_password(self) -> str:
        """Take the old password as it is: it is checked in :meth:`clean`, after the new password."""
        return str(self.cleaned_data["old_password"])

    def clean(self) -> dict[str, Any]:
        """Check the new password, then count and check the old one, see the class docstring."""
        self.validate_passwords("new_password", "new_password_repeated")
        self.validate_password_for_user(self.user, "new_password_repeated")
        cleaned = self.cleaned_data
        if "old_password" not in cleaned or self.has_error("new_password") or self.has_error("new_password_repeated"):
            return cleaned
        if not PASSWORD_CHECKS_PER_USER.hit(str(self.user.pk)):
            error = forms.ValidationError(PASSWORD_TRIES_EXCEEDED, code="password_tries_exceeded")
            self.add_error("old_password", error)
        else:
            try:
                super().clean_old_password()
            except forms.ValidationError as error:
                self.add_error("old_password", error)
        return cleaned

    def save(self, commit: bool = True) -> Any:
        """Set the new password, see :meth:`django.contrib.auth.forms.SetPasswordForm.save`."""
        return self.set_password_and_save(self.user, "new_password", commit=commit)
