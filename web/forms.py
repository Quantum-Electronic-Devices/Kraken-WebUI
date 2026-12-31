"""Forms of the server-rendered pages: the profile of the signed-in user (see :func:`web.views.profile`)."""

from typing import Any

from django import forms
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.models import AbstractUser

from core.ratelimit import EMAIL_CHANGES_PER_USER, PASSWORD_CHECKS_PER_USER
from service.users import PASSWORD_TRIES_EXCEEDED, check_current_password, clean_user_data, email_in_use

PROFILE_FIELDS = ("first_name", "last_name", "email")
# The error of an address of another user. Unlike the user management of the admins, it does not name that user: any
# user could find out the username that belongs to an address.
EMAIL_IN_USE = "The email address is already used by another user."
EMAIL_CHANGES_LIMIT = "Too many email changes. Try again later."
# A new email address needs the current password: someone at an unattended session could otherwise set their own address
# and take the account over with "Forgot your password?"
PASSWORD_REQUIRED = "Enter your current password to change your email address."
# The error of a new password that is the old one entered
SAME_PASSWORD = "The new password must differ from the old one."
# The error of a new password with a void nonce, see service.password_change.password_nonce
ACCOUNT_CHANGED = "Your password or your account was changed meanwhile. Nothing was saved. Reload the page."


class SavePasswordForm(SetPasswordForm):
    """
    Stores only the password. Django's forms store the whole user as it was read at the start of the request, which
    would undo a change an admin made since then, e.g. a demotion.
    """

    def save(self, *_args: Any, **_kwargs: Any) -> Any:
        user = super().save(commit=False)
        user.save(update_fields=["password"])
        return user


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

    A new email address (also the own one in another case, as the part before the @ is case-sensitive, RFC 5321; not an
    empty one) needs the current password (``current_password``), checked at most ``PASSWORD_CHECKS_PER_USER`` times
    per user and window (:func:`service.users.check_current_password`). Only a save that would otherwise succeed costs
    a check: the format of the address and the other fields are validated first. Without the right password, the
    address is neither checked against those of the other users nor counted as an email change
    (``EMAIL_CHANGES_PER_USER``), so a guess tells nothing about it.

    With ``check_password=False`` the current password is not checked (and nothing about the new address that comes
    after it): the form only validates what costs no check, see :func:`web.views.save_profile`.
    """

    first_name = forms.CharField(label="First name", required=False, strip=False)
    last_name = forms.CharField(label="Last name", required=False, strip=False)
    email = forms.CharField(label="Email", required=False, strip=False)
    current_password = forms.CharField(label="Current password", required=False, strip=False)

    def __init__(self, user: AbstractUser, *args: Any, check_password: bool = True, **kwargs: Any) -> None:
        kwargs.setdefault("initial", {name: getattr(user, name) for name in PROFILE_FIELDS})
        super().__init__(*args, **kwargs)
        self.user = user
        self.check_password = check_password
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
            # The format of the address and the other fields are valid (see above). The password next: without it,
            # nothing else about the new address is checked or counted
            self._check_password(errors)
            if errors or not self.check_password:
                pass  # Incorrect password, or another field is invalid: the password was not checked then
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
        Whether `email` is a new address: another one than the current, also if it differs only in case (the part before
        the @ is case-sensitive, RFC 5321, so it may reach another mailbox). Removing the address is not.
        """
        return email is not None and email != "" and email != self.user.email

    def _check_password(self, errors: dict[str, list[str]]) -> None:
        """
        Check the current password of a change of the email address, see the class docstring. A missing password is
        an error in any case, but while another field is invalid (`errors`), the password is not checked: the save
        would fail anyway, so it must not cost one of the checks.
        """
        password = self.cleaned_data.get("current_password", "")
        if password and (errors or not self.check_password):
            return
        error = check_current_password(self.user, password, PASSWORD_REQUIRED)
        if error is not None:
            errors["current_password"] = [error]

    def save(self) -> list[str]:
        """Store the values and return the fields whose value changed. The form must be valid."""
        changed = [name for name in PROFILE_FIELDS if getattr(self.user, name) != self.cleaned_data[name]]
        for name in changed:
            setattr(self.user, name, self.cleaned_data[name])
        if changed:
            self.user.save(update_fields=changed)
        return changed


class LimitedPasswordChangeForm(SavePasswordForm, PasswordChangeForm):  # pylint: disable=too-many-ancestors
    """
    The password change of the profile: the old password is checked at most ``PASSWORD_CHECKS_PER_USER`` times per
    user and window, also when it is correct, so that the form cannot be used to guess the password. Above the limit,
    the old password is not checked and the field shows :data:`service.users.PASSWORD_TRIES_EXCEEDED`.

    The new password is checked first (both fields the same, the password validators, and another than the old one
    entered): the old password is only checked, and counted, once the new one is valid, so that a typo in the new
    password costs no check. With ``check_password=False`` the old password is not checked at all, see
    :func:`web.views.save_profile`.
    """

    def __init__(self, user: Any, *args: Any, check_password: bool = True, **kwargs: Any) -> None:
        super().__init__(user, *args, **kwargs)
        self.check_password = check_password

    def clean_old_password(self) -> str:
        """Take the old password as it is: it is checked in :meth:`clean`, after the new password."""
        return str(self.cleaned_data["old_password"])

    def clean(self) -> dict[str, Any]:
        """Check the new password, then count and check the old one, see the class docstring."""
        cleaned: dict[str, Any] = super().clean() or self.cleaned_data
        new_invalid = self.has_error("new_password1") or self.has_error("new_password2")
        if not new_invalid and cleaned.get("old_password") == cleaned.get("new_password1"):
            # A password an admin set must be replaced (service.password_change), and keeping it changes nothing
            self.add_error("new_password1", forms.ValidationError(SAME_PASSWORD, code="password_unchanged"))
            new_invalid = True
        if not self.check_password or "old_password" not in cleaned or new_invalid:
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
