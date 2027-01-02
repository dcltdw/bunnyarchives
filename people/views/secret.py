"""What the pages share whose address holds a secret sent by email (people/links.py).

Each is never stored (never_cache), and people/private_paths.py keeps its address out of logs and
out of what the browser says of where it came from.
"""

from django.shortcuts import render


def no_good(request):
    """The one answer to a link that is used, out of date or made up."""
    return render(request, "link_no_good.html", status=404)
