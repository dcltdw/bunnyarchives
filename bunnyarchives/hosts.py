"""Which entries of BUNNY_HOSTS keep the site to this computer and its own network."""

import ipaddress
import re

# A machine's own name on a network, with no dots. A number alone is not one.
_ONE_WORD = re.compile(r"(?=[a-z0-9-]*[a-z])[a-z0-9-]+")
_LOCAL_ENDINGS = (".localhost", ".local")  # no public name ends like this


def is_local(host: str) -> bool:
    """Whether an entry of ALLOWED_HOSTS lets the site answer to no public web address.

    It is read as Django reads it: "*" is any address, and a name that begins with a dot is
    every name that ends that way. An IPv6 address may be in square brackets or not.
    Anything not known to be local counts as public.
    """
    host = host.lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return address.is_loopback or address.is_private or address.is_link_local
    host = host.removesuffix(".")
    if host == "localhost" or host.endswith(_LOCAL_ENDINGS):
        return True
    return _ONE_WORD.fullmatch(host) is not None
