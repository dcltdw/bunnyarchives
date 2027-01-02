"""Which database each app is in: uploaded files in their own, so the main one stays small."""

APP = "files"
DATABASE = "files"  # the alias in settings.DATABASES


class Router:
    def db_for_read(self, model, **hints):
        return DATABASE if model._meta.app_label == APP else None

    db_for_write = db_for_read

    def allow_relation(self, first, second, **hints):
        # Nothing can refer across two databases.
        ours = [each._meta.app_label == APP for each in (first, second)]
        return all(ours) if any(ours) else None

    def allow_migrate(self, db, app_label, **hints):
        if app_label == APP:
            return db == DATABASE
        return False if db == DATABASE else None
