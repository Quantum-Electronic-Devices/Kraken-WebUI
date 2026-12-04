"""
The authentication backend of the web interface: users sign in with their username or their email address.

The login form keeps a single field (named ``username``, so that password managers keep working). The input is
looked up as a username first, exactly like Django's :class:`~django.contrib.auth.backends.ModelBackend`. Only if no
user has this username, and the input looks like an email address, it is looked up as an email address
(case-insensitive). An email address that belongs to more than one user that may sign in is ambiguous and never
matches: the backend does not guess. The user management of the admin settings keeps email addresses unique (see
:func:`service.users.email_in_use`), but users created otherwise (e.g. ``createsuperuser``) may share one.
"""

from typing import Any

from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import AbstractBaseUser
from django.http import HttpRequest
from django.views.decorators.debug import sensitive_variables

UserModel = get_user_model()


class UsernameOrEmailBackend(ModelBackend):
    """
    Authenticate with the username or the email address and the password.

    Inactive users cannot sign in (:meth:`~django.contrib.auth.backends.ModelBackend.user_can_authenticate`). If no
    user is found, the password hasher runs anyway, so that the response time does not tell whether an account
    exists. Permissions and the session handling are those of :class:`~django.contrib.auth.backends.ModelBackend`.
    """

    def find_user(self, login: str) -> Any:
        """
        Find the user for the input of the login form.

        Parameters
        ----------
        login: str
            The username or the email address.

        Returns
        -------
        User or None
            The user with this username, else the only user that may sign in with this email address, else None.
        """
        manager = UserModel._default_manager  # pylint: disable=protected-access
        try:
            return manager.get_by_natural_key(login)
        except UserModel.DoesNotExist:
            pass
        if "@" not in login:
            return None
        lookup = {f"{UserModel.get_email_field_name()}__iexact": login}
        candidates = [user for user in manager.filter(**lookup) if self.user_can_authenticate(user)]
        return candidates[0] if len(candidates) == 1 else None

    @sensitive_variables("password")
    def authenticate(  # type: ignore[override]
        self, request: HttpRequest | None, username: str | None = None, password: str | None = None, **kwargs: Any
    ) -> AbstractBaseUser | None:
        """
        Return the user for a username or email address and a password, None if the credentials are wrong.

        Parameters
        ----------
        request: HttpRequest or None
            The request.
        username: str or None
            The input of the login form: the username or the email address.
        password: str or None
            The password.
        **kwargs
            The username can also be given by the name of the username field of the user model.

        Returns
        -------
        User or None
            The user if the credentials are correct and the user may sign in.
        """
        if username is None:
            username = kwargs.get(UserModel.USERNAME_FIELD)
        if username is None or password is None:
            return None
        user = self.find_user(username)
        if user is None:
            # Run the password hasher like ModelBackend does, to mitigate timing attacks that enumerate the users.
            UserModel().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

    @sensitive_variables("password")
    async def aauthenticate(  # type: ignore[override]
        self, request: HttpRequest | None, username: str | None = None, password: str | None = None, **kwargs: Any
    ) -> AbstractBaseUser | None:
        """
        The async version of :meth:`authenticate`.

        The name is fixed by Django: :func:`django.contrib.auth.aauthenticate` calls ``aauthenticate()`` of every
        backend (the leading "a" marks Django's async variants, like ``aget_user()``). It must be overridden, because
        :class:`~django.contrib.auth.backends.ModelBackend` implements it separately and would skip the email lookup.
        """
        return await sync_to_async(self.authenticate)(request, username, password, **kwargs)
