from django.apps import AppConfig


class CoreConfig(AppConfig):
    """Records, the change log, Roles and grants."""

    name = "core"

    def ready(self):
        # These register after_save checks, which are in force only once imported. So a
        # caller who imports only core.save is held to them too.
        from core import grants, logo, ops, policies, roles  # noqa: F401
