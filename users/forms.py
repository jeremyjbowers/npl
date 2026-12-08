from django import forms
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError

from allauth.account.forms import SignupForm

from users.models import User
from users.names import DOMAIN_IN_NAME_MESSAGE, name_contains_domain


def _clean_person_name(value):
    if name_contains_domain(value):
        raise ValidationError(DOMAIN_IN_NAME_MESSAGE, code="domain_in_name")
    return value


class UserAdminForm(forms.ModelForm):
    """Admin add/change form for a league login.

    Sign-in is an email link. A blank password is a real account: nothing
    usable is stored, and the person requests a link the same way other
    owners do. Typing a password is optional and is stored hashed.
    """

    class Meta:
        model = User
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._adding = self.instance.pk is None
        password = self.fields.get("password")
        if password is None:
            return
        password.required = False
        password.strip = False
        password.widget = forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "off"},
        )
        if self._adding:
            password.help_text = ""
        else:
            password.help_text = (
                "Leave blank to keep this account unchanged. "
                "Owners sign in with an email link."
            )

    def clean_first_name(self):
        return _clean_person_name(self.cleaned_data.get("first_name", ""))

    def clean_last_name(self):
        return _clean_person_name(self.cleaned_data.get("last_name", ""))

    def clean_password(self):
        raw = self.cleaned_data.get("password") or ""
        if not raw or self._password_unchanged(raw):
            return raw
        password_validation.validate_password(raw, self.instance)
        return raw

    def save(self, commit=True):
        user = super().save(commit=False)
        raw = self.cleaned_data.get("password") or ""
        if self._adding:
            if raw:
                user.set_password(raw)
            else:
                user.set_unusable_password()
        elif raw and not self._password_unchanged(raw):
            user.set_password(raw)
        else:
            user.password = self._stored_password()
        if commit:
            user.save()
            self.save_m2m()
        return user

    def _password_unchanged(self, raw):
        if self._adding:
            return False
        return raw == self._stored_password()

    def _stored_password(self):
        return (
            User.objects.filter(pk=self.instance.pk)
            .values_list("password", flat=True)
            .first()
        )


class SpamResistantSignupForm(SignupForm):
    """Reject first/last names that contain domains, even if posted as extra fields."""

    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)

    def clean_first_name(self):
        return _clean_person_name(self.cleaned_data.get("first_name", ""))

    def clean_last_name(self):
        return _clean_person_name(self.cleaned_data.get("last_name", ""))

    def clean(self):
        cleaned = super().clean()
        for field in ("first_name", "last_name"):
            value = (cleaned or {}).get(field) or self.data.get(field) or ""
            if name_contains_domain(value):
                self.add_error(field, DOMAIN_IN_NAME_MESSAGE)
        return cleaned
