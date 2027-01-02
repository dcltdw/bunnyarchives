"""Uploaded files are only ever held in memory, and only so much of each is taken.

Django's own handlers would write a large one to a temporary file, unencrypted, so this is the
only handler (settings).
"""

from io import BytesIO

from django.core.files.uploadedfile import InMemoryUploadedFile
from django.core.files.uploadhandler import FileUploadHandler, SkipFile

from bunnyarchives import limits

LIMITS = limits.LIMITS  # by address; anywhere else, limits.USUAL


class InMemory(FileUploadHandler):
    """Holds each file in memory. One over the address's limit is dropped, and the rest of the
    form is still read: dropped(request) says which were.
    """

    def new_file(self, *args, **kwargs):
        super().new_file(*args, **kwargs)
        self.most = limits.most_file_bytes(self.request.path_info)
        self.file = BytesIO()

    def receive_data_chunk(self, raw_data, start):
        if start + len(raw_data) > self.most:
            self.file.close()  # what has come of it so far is let go
            self.request.dropped_uploads = [*dropped(self.request), self.field_name]
            raise SkipFile
        self.file.write(raw_data)

    def file_complete(self, file_size):
        self.file.seek(0)
        return InMemoryUploadedFile(
            file=self.file,
            field_name=self.field_name,
            name=self.file_name,
            content_type=self.content_type,
            size=file_size,
            charset=self.charset,
            content_type_extra=self.content_type_extra,
        )


def dropped(request) -> list[str]:
    """The fields of the form whose file was over the limit. Read request.FILES first."""
    return list(getattr(request, "dropped_uploads", []))
