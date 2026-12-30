"""Which entries of BUNNY_HOSTS keep the site to this computer and its own network."""

import ipaddress
import re

# A machine's own name on a network, with no dots. A number alone is not one.
_ONE_WORD = re.compile(r"(?=[a-z0-9-]*[a-z])[a-z0-9-]+")
_LOCAL_ENDINGS = (".localhost", ".local")  # no public name ends like this
# This computer, and home and office networks. Listed here, as what Python calls private
# takes in more, such as 6to4 addresses that stand for public ones.
_LOCAL_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)
_WITH_PORT = re.compile(r"(\[[^\]]*\]|[^:\[\]]+):[0-9]+")


def has_port(host: str) -> bool:
    """Whether an entry of BUNNY_HOSTS ends in a port, which it must not."""
    return _WITH_PORT.fullmatch(host) is not None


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
        return any(address in network for network in _LOCAL_NETWORKS)
    host = host.removesuffix(".")
    if host == "localhost" or host.endswith(_LOCAL_ENDINGS):
        return True
    return _ONE_WORD.fullmatch(host) is not None
