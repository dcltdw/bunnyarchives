"""An installation's own logo, uploaded in place of the default one (§22).

What is uploaded is never stored or shown: `prepare` makes a fresh, small copy of it. That
is kept in the database (core.models.SiteLogo), and `SendLogo` sends it, from an address that
changes with each upload.

Who may change it is for the page to ask (ops.edit): `change` doesn't.
"""

import base64
import io
import uuid
import warnings

from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.templatetags.static import static
from PIL import ExifTags, Image, UnidentifiedImageError

from bunnyarchives.keys import BadKey, MissingKey
from core.models import PartVersion, SiteLogo
from core.save import (
    Actor,
    Create,
    Delete,
    Refusal,
    Saved,
    Update,
    after_save,
    save,
    value_and_version,
)

MOST_DOTS = 40_000_000  # a small file can unpack into a huge picture
FITS = (512, 256)  # dots across and down: twice what is shown, for sharp screens
_KINDS = ["PNG", "JPEG", "WEBP"]  # not SVG, which can hold scripts
_QUALITY = 82
_FOLDER = "/logo/"  # the uploaded logo's address is in it
# The database can't be read: pages show the default logo, so that error pages still work.
_UNREADABLE = (DatabaseError, MissingKey, BadKey)

_NOT_A_PICTURE = "That isn't a PNG, JPEG or WebP picture."
_DAMAGED = "That picture is damaged and can't be opened."
_TOO_MANY_DOTS = "That picture is too large: 40 million dots (pixels) at most."
_GREY_16 = "That kind of grey picture can't be used. Save it as a JPEG and try again."


def _opened(data: bytes) -> Image.Image:
    """The picture in `data`, going by what is in it. Its size is known, but not yet unpacked."""
    try:
        return Image.open(io.BytesIO(data), formats=_KINDS)
    except Image.DecompressionBombError:
        raise Refusal(_TOO_MANY_DOTS) from None
    except UnidentifiedImageError:
        raise Refusal(_NOT_A_PICTURE) from None
    except Exception:
        # Whatever a decoder raises at someone's broken file, the answer is the same.
        raise Refusal(_DAMAGED) from None


# The turn that stands a picture upright, for each orientation a camera may note.
_TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
# The turns that swap width and height.
_SIDEWAYS = {_TURNS[5], _TURNS[6], _TURNS[7], _TURNS[8]}


def _turn(picture: Image.Image) -> Image.Transpose | None:
    """How to turn a photo that is stored sideways; not at all if that can't be read."""
    try:
        return _TURNS.get(picture.getexif().get(ExifTags.Base.Orientation))
    except Exception:  # the note is broken, which says nothing about the picture
        return None


def _copy_of(picture: Image.Image) -> bytes:
    """A new WebP that holds what the picture looks like, and nothing else."""
    # Shrunk before it is turned and converted, as each of those makes a whole copy.
    if picture.format == "PNG":
        picture.load()  # its note on orientation may come after the picture itself
    turn = _turn(picture)
    # Numbered colours, and one colour named as see-through, don't survive shrinking as they are.
    if picture.mode in ("1", "P") or "transparency" in picture.info:
        picture = picture.convert("RGBA" if picture.has_transparency_data else "RGB")
    # Keeps the shape and never enlarges. A JPEG not yet unpacked is unpacked small.
    picture.thumbnail(FITS[::-1] if turn in _SIDEWAYS else FITS)
    if turn is not None:
        picture = picture.transpose(turn)
    copy = picture.convert("RGBA" if picture.has_transparency_data else "RGB")
    copy.info.clear()  # where and with what it was taken, notes and colour profile
    out = io.BytesIO()
    copy.save(out, "WEBP", quality=_QUALITY)
    return out.getvalue()


def prepare(data: bytes) -> bytes:
    """What to keep of an uploaded file: see `_copy_of`. Raises Refusal, saying why."""
    # Pillow's warning of a huge picture would reach the log. It is refused below all the same.
    with warnings.catch_warnings(action="ignore", category=Image.DecompressionBombWarning):
        picture = _opened(data)
    if picture.width * picture.height > MOST_DOTS:
        raise Refusal(_TOO_MANY_DOTS)
    # Pillow turns these white instead of scaling them down.
    if picture.mode.startswith(("I", "F")):
        raise Refusal(_GREY_16)
    try:
        return _copy_of(picture)
    except Exception:  # as in _opened
        raise Refusal(_DAMAGED) from None


def change(picture: bytes | None, by: Actor) -> Saved:
    """Use `picture`, as `prepare` made it, for the logo. None: use the default logo."""
    value = "" if picture is None else base64.b64encode(picture).decode("ascii")
    with transaction.atomic():
        row = SiteLogo.objects.first()
        if row is not None:
            return save(Update(row, {"picture": value}), by=by)
        return save(*([Create(SiteLogo(picture=value))] if value else []), by=by)


def _uploaded():
    return SiteLogo.objects.exclude(picture="")


def version() -> uuid.UUID | None:
    """The uploaded logo's version. None while the default one is used, or if it can't be told.

    The picture isn't read, as every page asks this.
    """
    try:
        found = PartVersion.objects.filter(
            record_kind=SiteLogo.kind, part="picture", record_id__in=_uploaded().values("pk")
        )
        return found.values_list("change_id", flat=True).first()
    except _UNREADABLE:
        return None


def _address_of(found: uuid.UUID) -> str:
    return f"{_FOLDER}{found}.webp"


def address() -> str:
    """Where a page gets the logo from."""
    found = version()
    return static("logo.webp") if found is None else _address_of(found)


class SendLogo:
    """Middleware that answers for the uploaded logo, before anyone's sign-in is looked at.

    So it shows signed out, during setup, while the site is closed, with a temporary password
    and while a code is due. It gives the logo and nothing else.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        if request.method in ("GET", "HEAD") and path.startswith(_FOLDER):
            try:
                found = value_and_version(_uploaded(), "picture")
            except _UNREADABLE:
                found = None
            if found and path == _address_of(found[1]):
                return _sent(base64.b64decode(found[0]))
        return self.get_response(request)


def _sent(picture: bytes) -> HttpResponse:
    response = HttpResponse(picture, content_type="image/webp")  # uvicorn leaves it off a HEAD
    response["Content-Length"] = len(picture)
    # A new upload has a new address, so a browser may keep this one for good.
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


@after_save("site_logo")
def _check_one_logo(ops, by):
    """There is never more than one logo, however it is saved."""
    if any(isinstance(op, Delete) and op.record.kind == "site_logo" for op in ops):
        raise Refusal("The logo can only be changed, not deleted.")
    if SiteLogo.all_objects.count() > 1:
        raise Refusal("There is only one logo.")
