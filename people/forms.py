"""The forms for signing up and for changing a password.

`sensitive_variables` on the views also keeps what these work with out of error reports.
"""

from django import forms
from django.contrib.auth.password_validation import validate_password

from people.hashing import tidy_password
from people.models import Person, check_name, tidy_email

MUST_DIFFER = "Choose a password that is different from your current one."


def check_new_password(password):
    """Refuse, with the reasons, a password that is not good enough.

    What is checked is what will be stored: see tidy_password.
    """
    try:
        stored = tidy_password(password)
    except ValueError as error:  # too long; its message doesn't quote it
        raise forms.ValidationError(str(error)) from None
    validate_password(stored)


class PasswordField(forms.CharField):
    """A password, taken exactly as typed and never sent back.

    It has no maximum length here, which would make the browser cut a pasted one short.
    """

    def __init__(self, *, autocomplete, autofocus=False, **kwargs):
        attrs = {"autocomplete": autocomplete}
        if autofocus:
            attrs["autofocus"] = True
        super().__init__(strip=False, widget=forms.PasswordInput(attrs=attrs), **kwargs)


def new_password_field(label):
    return PasswordField(
        label=label,
        autocomplete="new-password",
        help_text="At least 12 characters. Common ones are refused.",
        validators=[check_new_password],
    )


class _Form(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix="", **kwargs)


class SignUpForm(_Form):
    """Not a ModelForm: that would say when an email already has an account."""

    name = forms.CharField(
        label="Name",
        max_length=Person._meta.get_field("name").max_length,
        strip=False,  # or a tab or line break at an end would be dropped, not refused
        validators=[check_name],
        widget=forms.TextInput(attrs={"autocomplete": "name", "autofocus": True}),
    )
    email = forms.EmailField(
        label="Email",
        max_length=Person._meta.get_field("email").max_length,
        widget=forms.EmailInput(attrs={"autocomplete": "username"}),
    )
    password = new_password_field("Password")

    def clean_name(self):
        return self.cleaned_data["name"].strip()  # only spaces can be left to take off

    def clean_email(self):
        email = tidy_email(self.cleaned_data["email"])
        # Again, as an account would store it: putting it in small letters can change what
        # is allowed, and save must never be the one to find out.
        Person._meta.get_field("email").run_validators(email)
        return email


class ChangePasswordForm(_Form):
    """Whether the current password is right is for the view to check, as that is counted."""

    current_password = PasswordField(
        label="Current password", autocomplete="current-password", autofocus=True
    )
    new_password = new_password_field("New password")

    def clean(self):
        cleaned = super().clean()
        current, new = cleaned.get("current_password"), cleaned.get("new_password")
        if current and new:
            try:
                same = tidy_password(current) == tidy_password(new)
            except ValueError:  # the current one is too long to be anyone's
                same = False
            if same:
                self.add_error("new_password", MUST_DIFFER)
        return cleaned
