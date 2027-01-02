from django.apps import AppConfig


class WritingConfig(AppConfig):
    """What staff write for the characters: documents. It may import characters, files and mail."""

    name = "writing"

    def ready(self):
        # Importing the rules registers the after_save checks of what a document may be,
        # however it is saved, and access declares who may what, which those checks ask.
        from core import merge
        from files import store
        from writing import access, documents, rules, uploading  # noqa: F401

        # Until this, a file that only a document names would be taken to be unused.
        store.add_user(documents.files_in_use)
        # So that an edit awaiting merge that holds a PDF can be downloaded, not read as an ID.
        merge.add_file_part("document", "file_id", uploading.kept_address)
