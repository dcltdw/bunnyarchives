"""What the forms of more than one page share."""

from django import forms


class _Text(forms.CharField):
    def to_python(self, value):
        # A browser sends each line ending as two characters, which are kept as one.
        return super().to_python(value).replace("\r\n", "\n")


def text_box(label, longest, *, strip=False, needed=""):
    """Not trimmed unless asked, so that an untouched box is left as it was saved.

    `needed`, if given, says that the box may not be left empty.
    """
    messages = {"max_length": f"{longest:,} characters at most.", "required": needed}
    return _Text(
        label=label,
        required=bool(needed),
        max_length=longest,
        strip=strip,
        error_messages=messages,
    )


def told(form, sentence) -> list[str]:
    """What is wrong with `form`, each after its box's name, but for the whole `sentence`."""
    return [
        each if each == sentence else f"{form.fields[box].label}: {each}"
        for box, errors in form.errors.items()
        for each in errors
    ]
