"""The list of NPCs, which is staff's alone (§6). To make one is characters.views.characters.

It also has the NPCs whose owner's account was deleted, which went with it: handing one over
brings it back, and no other page shows it, so all staff see them there. Whose they were isn't
said, and one that was deleted by itself isn't here.
"""

from django.db.models.functions import Lower
from django.shortcuts import render

from characters import standing
from characters.models import Character
from characters.views.common import staff_choices
from core.pages import page
from core.views.warning import saved_just_now


@page("character.list_npcs")
def npc_list(request):
    by_name = (Lower("name"), "pk")
    live = Character.objects.filter(npc=True).select_related("owner").order_by(*by_name)
    went = Character.all_objects.filter(npc=True, deleted_by_parent=True)
    context = {
        "npcs": [(npc, Character.STANDINGS[npc.standing]) for npc in live],
        # Signed first, which brings each up to date.
        "orphans": [
            {"seen": standing.shown_owner(npc), "npc": npc}
            for npc in went.order_by(*by_name)
        ],
        "saved": saved_just_now(request),
    }
    if context["orphans"]:
        context["staff"] = staff_choices()
    return render(request, "npc_list.html", context)
