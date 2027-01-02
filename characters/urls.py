from django.urls import path

from characters.views.skills import (
    add_list,
    commit_skill,
    commit_skills,
    delete_skill,
    edit_skill,
    new_skill,
    put_back_skill,
    revise_skill,
    share_skill,
    show_skill,
    skill_list,
)

urlpatterns = [
    path("skills/", skill_list, name="skill_list"),
    path("skills/new/", new_skill, name="new_skill"),
    path("skills/add-list/", add_list, name="add_skill_list"),
    path("skills/commit/", commit_skills, name="commit_skills"),
    path("skills/<uuid:skill_id>/", show_skill, name="show_skill"),
    path("skills/<uuid:skill_id>/edit/", edit_skill, name="edit_skill"),
    path("skills/<uuid:skill_id>/revise/", revise_skill, name="revise_skill"),
    path("skills/<uuid:skill_id>/commit/", commit_skill, name="commit_skill"),
    path("skills/<uuid:skill_id>/share/", share_skill, name="share_skill"),
    path("skills/<uuid:skill_id>/delete/", delete_skill, name="delete_skill"),
    path("skills/<uuid:skill_id>/put-back/", put_back_skill, name="put_back_skill"),
]
