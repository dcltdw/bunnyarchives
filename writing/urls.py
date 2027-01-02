from django.urls import path

from writing import views

urlpatterns = [
    path("documents/", views.document_list, name="document_list"),
    path("documents/new/", views.new_document, name="new_document"),
    path("documents/<uuid:document_id>/", views.show_document, name="show_document"),
    path("documents/<uuid:document_id>/edit/", views.edit_document, name="edit_document"),
    path("documents/<uuid:document_id>/file/", views.document_file, name="document_file"),
    path("documents/<uuid:document_id>/issue/", views.issue_document, name="issue_document"),
    path("documents/<uuid:document_id>/replace/", views.replace_document, name="replace_document"),
    path("documents/<uuid:document_id>/share/", views.share_document, name="share_document"),
    path("documents/<uuid:document_id>/commit/", views.commit_document, name="commit_document"),
    path("documents/<uuid:document_id>/reopen/", views.reopen_document, name="reopen_document"),
    path(
        "documents/<uuid:document_id>/take-back/",
        views.take_back_document,
        name="take_back_document",
    ),
    path("documents/<uuid:document_id>/delete/", views.delete_document, name="delete_document"),
]
