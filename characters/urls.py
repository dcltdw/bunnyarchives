from django.urls import path

from characters.views.approval import character_approval, submit_character
from characters.views.characters import (
    character_list,
    delete_character,
    edit_character,
    new_character,
    new_npc,
    show_character,
)
from characters.views.npcs import npc_list
from characters.views.picks import character_skills
from characters.views.printing import print_character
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
from characters.views.staff_notes import staff_notes
from characters.views.standing import (
    activate_character,
    bring_back_character,
    hand_over_npc,
    npc_standing,
    retire_character,
)

urlpatterns = [
    path("characters/", character_list, name="character_list"),
    path("characters/new/", new_character, name="new_character"),
    path("characters/npcs/", npc_list, name="npc_list"),
    path("characters/npcs/new/", new_npc, name="new_npc"),
    path("characters/<uuid:character_id>/", show_character, name="show_character"),
    path("characters/<uuid:character_id>/edit/", edit_character, name="edit_character"),
    path("characters/<uuid:character_id>/skills/", character_skills, name="character_skills"),
    path("characters/<uuid:character_id>/staff-notes/", staff_notes, name="staff_notes"),
    path("characters/<uuid:character_id>/approval/", character_approval, name="character_approval"),
    path("characters/<uuid:character_id>/submit/", submit_character, name="submit_character"),
    path("characters/<uuid:character_id>/delete/", delete_character, name="delete_character"),
    path("characters/<uuid:character_id>/print/", print_character, name="print_character"),
    path("characters/<uuid:character_id>/activate/", activate_character, name="activate_character"),
    path("characters/<uuid:character_id>/retire/", retire_character, name="retire_character"),
    path(
        "characters/<uuid:character_id>/bring-back/",
        bring_back_character,
        name="bring_back_character",
    ),
    path("characters/<uuid:character_id>/standing/", npc_standing, name="npc_standing"),
    path("characters/<uuid:character_id>/hand-over/", hand_over_npc, name="hand_over_npc"),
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
