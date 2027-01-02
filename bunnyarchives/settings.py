"""Settings for bunnyarchives.

Set by environment variables:

BUNNY_MODE       how the program runs. Only "site" so far, which is also the default.
BUNNY_KEYS_FILE  the key file (see bunnyarchives/keys.py).
BUNNY_DATA_DIR   the folder for the database. Default: data/ in this folder.
BUNNY_DATABASE_MUST_EXIST  "1" or "on" on a server, once its database is made: none is ever
                 made again, so a wrong or emptied folder is an error, not a new, empty site.
BUNNY_HOSTS      web addresses the site answers to, separated by commas. Default: this computer.
BUNNY_DEBUG      "1" or "on" while developing. Never on a real site: it won't start with
                 a public web address in BUNNY_HOSTS (see bunnyarchives/hosts.py).
BUNNY_SETUP_FILE answers for the setup wizard, written in advance (see first_run). Optional.
BUNNY_MAIL       where email goes: "ses:<region>", such as ses:us-east-2, through Amazon SES
                 with the server's own AWS role, or "print", which prints it, for BUNNY_DEBUG
                 only. Default: none is sent, and it waits (see mail/sending.py).
BUNNY_SITE_ADDRESS  the site's own web address, such as larp.example.org, which links in
                 emails lead to. Every server has it, for Caddy. Default: this computer.
"""

import copy
import datetime
import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP
from django.utils.functional import SimpleLazyObject
from django.utils.log import DEFAULT_LOGGING

from bunnyarchives.hosts import has_port, is_local
from bunnyarchives.keys import get_key
from bunnyarchives.limits import LARGEST

BASE_DIR = Path(__file__).resolve().parent.parent

MODE = os.environ.get("BUNNY_MODE", "site")
if MODE != "site":
    raise ImproperlyConfigured(f"BUNNY_MODE is {MODE!r}. The only mode so far is 'site'.")

_SWITCH = {"": False, "0": False, "off": False, "1": True, "on": True}


def _switched_on(name):
    value = os.environ.get(name, "")
    if value not in _SWITCH:
        raise ImproperlyConfigured(f"{name} is {value!r}. Use 1 or on, or 0 or off.")
    return _SWITCH[value]


DEBUG = _switched_on("BUNNY_DEBUG")

_hosts = os.environ.get("BUNNY_HOSTS") or "localhost,127.0.0.1,[::1]"
ALLOWED_HOSTS = [host.strip() for host in _hosts.split(",") if host.strip()]
if DEBUG and (_ported := [host for host in ALLOWED_HOSTS if has_port(host)]):
    raise ImproperlyConfigured(
        f"BUNNY_HOSTS has a port in {', '.join(map(repr, _ported))}. Leave the port out: give "
        "only the name or number, such as localhost or 192.168.1.23."
    )
if DEBUG and (_public := [host for host in ALLOWED_HOSTS if not is_local(host)]):
    raise ImproperlyConfigured(
        f"BUNNY_DEBUG is on, but BUNNY_HOSTS has a public web address: "
        f"{', '.join(map(repr, _public))}. Debugging shows the program's insides to whoever "
        "visits, so it is only for this computer and your own network. Turn BUNNY_DEBUG off, "
        "or take that address out of BUNNY_HOSTS."
    )

MAIL = os.environ.get("BUNNY_MAIL", "")
if MAIL == "print" and not DEBUG:
    raise ImproperlyConfigured(
        "BUNNY_MAIL is 'print', which prints every email, secret links included. It is only "
        "for use with BUNNY_DEBUG."
    )
if MAIL not in ("", "print") and not re.fullmatch(r"ses:[a-z]{2}(-[a-z]+)+-[0-9]", MAIL):
    raise ImproperlyConfigured(
        f"BUNNY_MAIL is {MAIL!r}. Use ses: and the region, such as ses:us-east-2, or print, or "
        "leave it out."
    )
SITE_ADDRESS = os.environ.get("BUNNY_SITE_ADDRESS", "")

# Lazy, so that loading the settings doesn't read the key file.
SECRET_KEY = SimpleLazyObject(lambda: get_key("django-secret"))

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "core",
    "files",
    "mail",
    "people",
    "events",
    "characters",
    "writing",
    "first_run",
    "operations",
]

MIDDLEWARE = [
    "people.private_paths.OnlyTheSiteAsReferrer",  # first: it has the last word on a header
    "django.middleware.security.SecurityMiddleware",
    "bunnyarchives.static_files.StaticFiles",
    "core.logo.SendLogo",  # here, as it is sent whoever is asking
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "people.middleware.SignInLimits",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "core.middleware.CampaignTime",
    "operations.middleware.ClosedAfterRestore",
    "first_run.middleware.BootstrapLock",
    "core.middleware.Permissions",  # last: see core/middleware.py
]

# Accounts are records, in people. See people/sign_in.py for why Django's own backend is not used.
AUTH_USER_MODEL = "people.Person"
AUTHENTICATION_BACKENDS = ["people.sign_in.SignedInPeople"]
# Django wants the email unique for every account. Ours is unique among those that have one.
SILENCED_SYSTEM_CHECKS = ["auth.W004"]
# Argon2id is slow to guess, and no other kind of hash is accepted.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
# A new password must be long, not one that many people use, not like the person's own name or
# email address, and hard to guess. The most it may have is in people/strength.py.
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
        # It counts only which letters the two share. At Django's 0.7 it refused about one good
        # passphrase in five for someone with a long name.
        "OPTIONS": {"user_attributes": ("name", "email"), "max_similarity": 0.85},
    },
    {"NAME": "people.strength.GuessingStrength", "OPTIONS": {"min_score": 3}},  # of 0 to 4
]
LOGIN_URL = "sign_in"
# How long a sign-in lasts from when it was made, however much it is used.
SIGN_IN_LASTS = datetime.timedelta(days=28)
SESSION_COOKIE_AGE = int(SIGN_IN_LASTS.total_seconds())

ROOT_URLCONF = "bunnyarchives.urls"
ASGI_APPLICATION = "bunnyarchives.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "core.ops.context",
                "first_run.context.banner",
            ],
        },
    }
]

# Nothing sent to the program is written to a file, as Django's temporary files aren't
# encrypted. asgi.py refuses a request over the size in limits.py, and Django holds anything
# up to that, and the files in it, in memory.
FILE_UPLOAD_MAX_MEMORY_SIZE = LARGEST
FILE_UPLOAD_HANDLERS = ["files.uploads.InMemory"]
# The page that issues a document has a box for every character there is, which over years
# passes Django's 1,000 fields. What is sent there is still held to 2 MB, as everywhere but the
# upload address.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 5_000

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
# Serve the files from where they are, with no "collectstatic" step, debugging or not.
WHITENOISE_USE_FINDERS = True

DATA_DIR = Path(os.environ.get("BUNNY_DATA_DIR") or BASE_DIR / "data")
SETUP_FILE = os.environ.get("BUNNY_SETUP_FILE") or None

DATABASES = {
    "default": {
        "ENGINE": "cipherdb",
        "NAME": str(DATA_DIR / "bunnyarchives.sqlite3"),
        "OPTIONS": {
            # The key's name, never the key.
            "key_name": "database",
            # A transaction takes the write lock as it starts, so two saves can't both
            # read before either writes.
            "transaction_mode": "IMMEDIATE",
            "must_exist": _switched_on("BUNNY_DATABASE_MUST_EXIST"),
        },
    },
    # Uploaded files, in a database of their own so that the main one stays small (files).
    # "manage.py migrate" brings both up to date (files.database).
    "files": {
        "ENGINE": "cipherdb",
        "NAME": str(DATA_DIR / "bunnyarchives-files.sqlite3"),
        "OPTIONS": {
            "key_name": "database",
            "transaction_mode": "IMMEDIATE",
            "must_exist": _switched_on("BUNNY_DATABASE_MUST_EXIST"),
            # A backup holds off saving while it copies this one, which may be big.
            "timeout": 60,
        },
    },
}
DATABASE_ROUTERS = ["files.router.Router"]

USE_TZ = True
TIME_ZONE = "UTC"

# Our pages may load our own files only. data: is for small pictures written into a page.
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    # default-src does not cover these two: where a form may be sent, and what a page's own
    # <base> may say.
    "form-action": [CSP.SELF],
    "base-uri": [CSP.SELF],
}

SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True

# Browsers that have visited over https use nothing else for this long. Not said for
# subdomains, and no preloading: neither can be undone quickly.
SECURE_HSTS_SECONDS = 0 if DEBUG else int(datetime.timedelta(days=30).total_seconds())

# Django's own logging prints nothing unless DEBUG is on, so a failing page would leave no
# explanation. This adds one thing to it: with DEBUG off, errors (not warnings, such as a
# page not found) go to standard error. The traceback includes each error's message, so
# keys and personal data must never be put in one.
LOGGING = copy.deepcopy(DEFAULT_LOGGING)
LOGGING["handlers"]["errors_without_debug"] = {
    "class": "logging.StreamHandler",
    "level": "ERROR",
    "filters": ["require_debug_false"],
}
LOGGING["loggers"]["django"]["handlers"].append("errors_without_debug")

TEST_RUNNER = "core.testing.Runner"
# What core.testing runs before each test that is not about a new site.
TEST_SET_UP_SITE = "first_run.testing.set_up_site"
