from django.apps import AppConfig


class CoreTestsConfig(AppConfig):
    """Record types that exist only for core's tests.

    core.testing.Runner installs this app, so their tables never reach a real database.
    """

    name = "core.tests"
    label = "core_tests"
