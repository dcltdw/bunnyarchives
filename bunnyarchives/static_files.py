"""WhiteNoise serves our stylesheet and scripts. This adapts it to run under uvicorn."""

from django.http import HttpResponse
from whitenoise.middleware import WhiteNoiseMiddleware


class StaticFiles(WhiteNoiseMiddleware):
    """Sends each file whole rather than streaming it.

    WhiteNoise streams with a plain file object, which Django warns about on every request
    under an ASGI server such as uvicorn. Our files are small enough to read in one go.
    """

    @staticmethod
    def serve(static_file, request):
        found = static_file.get_response(request.method, request.META)
        body = b""
        if found.file is not None:  # None for HEAD and "you already have it"
            with found.file as file:
                body = file.read()
        response = HttpResponse(body, status=int(found.status))
        del response["content-type"]  # WhiteNoise's headers say what it is, if anything
        for name, value in found.headers:
            response[name] = value
        return response
