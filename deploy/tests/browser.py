"""Enough of a browser to sign in to a running site.

It uses only Python's own library, so that test_server.sh can run it on a server, with that
server's own Python:

    python3 -m deploy.tests.browser <site address> <certificate file> <email>

which signs in to https://<site address> on this computer, and fails if it can't. The
password is RIGHT, below: the account is one the test made.
"""

import http.client
import re
import socket
import ssl
import sys
from http.cookies import SimpleCookie
from urllib.parse import urlencode

RIGHT = "correct horse battery"
WRONG = "wrong horse battery"
# A page that only someone signed in may see.
SIGNED_IN_ONLY = "/awaiting-merge/"


class Response:
    def __init__(self, raw):
        self.status = raw.status
        self.headers = raw.headers
        self.body = raw.read()


class Browser:
    """It keeps cookies and says where a form was sent from.

    `site` has http_port, https_port, context (which certificates to believe) and, if it isn't
    "localhost", host. The connection is made to `ip`, but always asks for the site's host, so
    the visitor's address is the only difference between one on 127.0.0.1 and one on ::1.
    """

    def __init__(self, site, ip="127.0.0.1"):
        self.site, self.ip = site, ip
        self.host = getattr(site, "host", "localhost")
        self.cookies = {}
        self.set_cookies = []  # every Set-Cookie line, as it came

    def connection(self, scheme="https", sni=None):
        port = self.site.https_port if scheme == "https" else self.site.http_port
        raw = socket.create_connection((self.ip, port), timeout=30)
        # The port only goes into the Host header, which a browser sends without the usual one.
        connection = http.client.HTTPConnection(
            self.host, 80 if port in (80, 443) else port, timeout=30
        )
        connection.sock = (
            self.site.context.wrap_socket(raw, server_hostname=sni or self.host)
            if scheme == "https"
            else raw
        )
        return connection

    def request(self, method, path, body=None, headers=None, scheme="https", **options):
        headers = dict(headers or {})
        if self.cookies and scheme == "https":
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        connection = self.connection(scheme)
        try:
            try:
                connection.request(method, path, body, headers, **options)
            except (BrokenPipeError, ConnectionResetError):
                pass  # refused before it was all sent: the answer says why
            response = Response(connection.getresponse())
        finally:
            connection.close()
        for line in response.headers.get_all("Set-Cookie", []):
            self.set_cookies.append(line)
            for name, morsel in SimpleCookie(line).items():
                if morsel.value and morsel["max-age"] != "0":
                    self.cookies[name] = morsel.value
                else:
                    self.cookies.pop(name, None)
        return response

    def sign_in(self, email, password=RIGHT, headers=None):
        """Load the form, then send it."""
        page = self.request("GET", "/sign-in/", headers=headers)
        token = re.search(rb'name="csrfmiddlewaretoken" value="(\w+)"', page.body).group(1)
        body = urlencode(
            {"csrfmiddlewaretoken": token.decode(), "email": email, "password": password}
        )
        port = self.site.https_port
        return self.request(
            "POST",
            "/sign-in/",
            body,
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": f"https://{self.host}" + ("" if port == 443 else f":{port}"),
                **(headers or {}),
            },
        )


def check_signing_in(browser, email):
    """A page for those signed in sends to the sign-in page, and opens once signed in."""
    response = browser.request("GET", SIGNED_IN_ONLY)
    assert response.status == 302, (response.status, response.body)
    assert "/sign-in/" in response.headers["Location"], response.headers["Location"]
    response = browser.sign_in(email)
    assert (response.status, response.headers["Location"]) == (302, "/"), (
        response.status,
        response.body,
    )
    response = browser.request("GET", SIGNED_IN_ONLY)
    assert response.status == 200, (response.status, response.body)


class _Server:
    """A real server, reached on this computer."""

    http_port, https_port = 80, 443

    def __init__(self, host, certificate):
        self.host = host
        self.context = ssl.create_default_context(cafile=certificate)


def main(arguments):
    host, certificate, email = arguments
    check_signing_in(Browser(_Server(host, certificate)), email)
    print(f"Signed in to https://{host}.")


if __name__ == "__main__":
    main(sys.argv[1:])
