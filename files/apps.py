from django.apps import AppConfig
from django.db.models.signals import post_migrate, pre_migrate


class FilesConfig(AppConfig):
    name = "files"

    def ready(self):
        from core import tidy
        from files import database, store

        pre_migrate.connect(database.make_first, sender=self)
        post_migrate.connect(database.migrate_files, sender=self)
        tidy.add_job("Unused files", store.forget_unused, files_only=True)
