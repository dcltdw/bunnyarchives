"""The skill pages: the list, one skill, adding and changing them, and the steps they take (§6).

To anyone who may not see a skill, its page is answered as an address with nothing at it is,
and no list has it. Who may do what is in characters.access.

Sharing, committing and deleting ask first. The question before committing or deleting carries,
signed, what it showed, so that a yes is to what was read. The edit form carries, signed, what
it was loaded with, so that an edit to a box that someone else has changed since is kept as
Awaiting Merge.
"""

import uuid

from django import forms
from django.db.models.functions import Lower
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from characters import catalog
from characters.models import Skill
from characters.rules import LONGEST_NAME, NEEDS_NAME, NOT_DIRECTLY, STEPS, TEXT, spent
from core.access import may
from core.editing import Unreadable, asked_about, changed, loaded, reloaded
from core.forms import text_box, told
from core.merge import Refused, save_or_keep
from core.pages import page, require
from core.save import Create, Delete, Refusal, Restore, save
from core.status import COMMITTED, DRAFT, WORKING, move
from core.views.warning import note_saved, nothing_changed, saved_just_now


UNCHANGED = "You didn't change anything."
UNREADABLE = "This form couldn't be read, so nothing was changed. Here it is as things are now."
MOVED = (
    "This skill has changed since you opened this form, so the boxes you didn't change now "
    "show what is stored."
)
SHARED_ALREADY = "This skill is shared already."
COMMITTED_ALREADY = "This is committed already."
A_TICKED_ONE_DELETED = "A ticked skill has been deleted, so nothing was committed."
ASK_AGAIN_ONE = (
    "This skill has changed since you were asked, so {}. Here it is as it is now."
)
ASK_AGAIN_SEVERAL = (
    "Changed since you were asked, so nothing was committed: {}. Each is shown as it is now."
)
QUESTION_UNREADABLE = (
    "This question couldn't be read, so {}. Check what is shown here, then answer again."
)
NOT_COMMITTED, NOT_REMOVED = "nothing was committed", "it wasn't deleted"
KINDS_CHANGED = "What you may add has changed since you opened this form, so nothing was saved."


class SkillForm(forms.Form):
    """What the boxes may hold. What a skill may be is characters.rules's to say."""

    # A name can't be saved with a space at either end, so trimming one alters nothing stored.
    name = text_box("Name", LONGEST_NAME, strip=True, needed=NEEDS_NAME)
    description = text_box("Description", Skill._meta.get_field("description").max_length)
    needs_prep = forms.BooleanField(label="Needs preparation", required=False)

    def messages(self):
        return told(self, NEEDS_NAME)


PARTS = tuple(SkillForm.base_fields)  # the parts the edit form shows


@page("skill.list")
def skill_list(request):
    viewer = request.viewer

    def readable(skills):
        return [skill for skill in skills if may(viewer, "skill.read", skill).allowed]

    may_see_deleted = may(viewer, "skill.see_deleted").allowed
    with_deleted = may_see_deleted and request.GET.get("deleted") == "1"  # not remembered
    deleted = []
    if with_deleted:
        # Not a working copy that went with its skill, or one that was committed.
        gone = Skill.all_objects.filter(deleted=True, deleted_by_parent=False)
        deleted = readable(each for each in gone.order_by(Lower("name"), "pk") if not spent(each))
    pending = readable(Skill.objects.exclude(status=COMMITTED).order_by(Lower("name"), "pk"))
    committer = may(viewer, "skill.commit").allowed
    context = {
        "in_use": catalog.pickable(),
        "custom": readable(catalog.grantable_custom()),
        "pending": pending,
        "deleted_skills": deleted,
        "committer": committer,
        "to_commit": committer and any(skill.status == WORKING for skill in pending),
        "may_add": bool(_kinds(viewer)),
        "may_add_list": may(viewer, "skill.add_list").allowed,
        "may_see_deleted": may_see_deleted,
        "with_deleted": with_deleted,
        "saved": saved_just_now(request),
    }
    return render(request, "skill_list.html", context)


@page("skill.list")
def show_skill(request, skill_id):
    viewer = request.viewer
    skill = _seen(request, skill_id)
    if skill.deleted:
        asked = request.GET.get("deleted") == "1" and may(viewer, "skill.see_deleted").allowed
        if not asked or spent(skill):
            raise Http404
    require(request, "skill.read", skill)
    live = not skill.deleted
    editor = may(viewer, "skill.edit", skill).allowed
    copy = catalog.working_copy(skill) if live else None
    context = _details(request, skill) | {
        "saved": saved_just_now(request),
        "copy": copy if copy and may(viewer, "skill.read", copy).allowed else None,
        "may_edit": live and editor and skill.status != COMMITTED,
        "may_share": live and editor and skill.status == DRAFT,
        "may_commit": live and skill.status == WORKING and may(viewer, "skill.commit").allowed,
        "may_revise": live and editor and skill.status == COMMITTED and copy is None,
        "may_delete": live and may(viewer, "skill.delete", skill).allowed,
        "may_put_back": not live and may(viewer, "skill.put_back", skill).allowed,
    }
    return render(request, "skill.html", context)


@page("skill.change")
def new_skill(request):
    kinds = _kinds(request.viewer)  # False for ordinary ones, True for custom ones
    if request.method != "POST":
        return _form(request, None, {"custom": False}, kinds=kinds)
    custom = "custom" in request.POST or kinds == [True]

    def again(errors):
        typed = _typed(request) | {"custom": custom}
        return _form(request, None, typed, errors=errors, kinds=kinds)

    # A tag lost since the form was opened would turn "not ticked" into the other kind, which
    # can't be changed afterwards.
    if request.POST.get("offered") != _offered(kinds):
        now = " It can now only be a skill that isn't custom." if kinds == [False] else ""
        return again([KINDS_CHANGED + now])
    require(request, "skill.create", Skill(custom=custom))
    form = SkillForm(request.POST)
    if not form.is_valid():
        return again(form.messages())
    skill = Skill(**form.cleaned_data, custom=custom, owner_id=request.viewer.person_id)
    try:
        save(Create(skill), by=request.viewer.actor())
    except Refusal as refusal:
        return again([str(refusal)])
    note_saved(request)
    return redirect("show_skill", skill.pk)


@page("skill.add_list")
def add_list(request):
    context = {
        "names": request.POST.get("names", ""),
        "errors": [],
        "most": catalog.MOST_AT_ONCE,
    }
    if request.method == "POST":
        try:
            catalog.add_many(context["names"], request.viewer.actor())
        except Refusal as refusal:
            context["errors"] = [str(refusal)]
        else:
            note_saved(request)
            return redirect("skill_list")
    return render(request, "skill_add_list.html", context)


@page("skill.change")
def edit_skill(request, skill_id):
    skill = _asked_for(request, "skill.edit", skill_id)
    if request.method != "POST":
        if skill.deleted:
            raise Http404
        if skill.status == COMMITTED:
            return _not_directly(request, skill)
        return _loaded_form(request, skill)
    return _edit_posted(request, skill)


def _edit_posted(request, skill):
    """An edit form has been sent.

    A deleted skill's form is never shown again, as it would show what the skill held. A real
    edit of one is still kept for whoever made it. That is also what happens to an edit of a
    working copy that has been committed since.
    """

    def gone():
        return _deleted(request)

    def afresh(message):
        if skill.deleted:
            return gone()
        if skill.status == COMMITTED:
            return _not_directly(request, skill)
        return _loaded_form(request, skill, errors=[message])

    state = request.POST.get("state", "")

    def again(errors):
        if skill.deleted:
            return gone()
        return _form(request, skill, _typed(request), state=state, errors=errors)

    form = SkillForm(request.POST)
    if not form.is_valid():
        return again(form.messages())
    try:
        update = changed(state, skill, form.cleaned_data)
    except Unreadable:
        return afresh(UNREADABLE)
    if update is None:
        return afresh(UNCHANGED)
    try:
        done = save_or_keep(update, by=request.viewer.actor())
    except Refusal as refusal:
        # What it says may be about a box that now shows something other than is stored.
        new_state, moved = reloaded(state, skill, PARTS, update.values)
        if not moved:
            return again([str(refusal)])
        typed = _typed(request)
        boxes = _stored(skill) | {name: typed[name] for name in update.values}
        return _form(request, skill, boxes, state=new_state, errors=[str(refusal), MOVED])
    if isinstance(done, Refused):
        return _kept(request, skill.pk, done)
    note_saved(request)
    return redirect("show_skill", skill.pk)


def _kept(request, skill_id, refused):
    skill = Skill.objects.filter(pk=skill_id).first()  # None if it was deleted meanwhile
    parts = [Skill._meta.get_field(item.part).verbose_name for item in refused.awaiting]
    context = {"items": list(zip(refused.awaiting, parts))}
    if skill and may(request.viewer, "skill.read", skill).allowed:
        context |= _details(request, skill)
    return render(request, "skill_kept.html", context)


@page("skill.change")
def share_skill(request, skill_id):
    # A link changes nothing. Someone who had to sign in first arrives this way.
    if request.method != "POST":
        return redirect("show_skill", skill_id)
    skill = _asked_for(request, "skill.edit", skill_id)
    back = reverse("show_skill", args=[skill.pk])
    if skill.deleted:
        return _deleted(request)
    if skill.status != DRAFT:
        return nothing_changed(request, SHARED_ALREADY, back)
    if "confirm" not in request.POST:
        return _ask(
            request,
            [skill],
            title=f"Share “{skill.name}”?",
            warnings=["All staff can see it at once, and it can't be made a Draft again."],
            button="Share this skill",
            back=back,
        )
    try:
        move(skill, WORKING, request.viewer.actor(), allowed=STEPS)
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect("show_skill", skill.pk)


@page("skill.change")
def revise_skill(request, skill_id):
    if request.method != "POST":
        return redirect("show_skill", skill_id)
    skill = _asked_for(request, "skill.edit", skill_id)
    if skill.deleted:
        return _deleted(request)
    try:
        copy = catalog.revise(skill, request.viewer.actor())
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), reverse("show_skill", args=[skill.pk]))
    return redirect("edit_skill", copy.pk)


@page("skill.commit")
def commit_skill(request, skill_id):
    if request.method != "POST":
        return redirect("show_skill", skill_id)
    skill = _seen(request, skill_id)
    return _commit(request, [skill], back=_page_of(skill))


@page("skill.commit")
def commit_skills(request):
    """Those ticked on the list."""
    if request.method != "POST":
        return redirect("skill_list")
    back = reverse("skill_list")
    try:
        ids = [uuid.UUID(each) for each in dict.fromkeys(request.POST.getlist("skill"))]
    except ValueError:
        raise Http404 from None
    if not ids:
        return nothing_changed(request, "No skill was ticked.", back)
    return _commit(request, [_seen(request, each) for each in ids], back=back)


def _commit(request, skills, *, back):
    one = len(skills) == 1
    if any(skill.deleted and not spent(skill) for skill in skills):
        return nothing_changed(request, catalog.DELETED if one else A_TICKED_ONE_DELETED, back)
    todo = [skill for skill in skills if skill.status != COMMITTED]
    if not todo:
        return nothing_changed(request, COMMITTED_ALREADY, back)
    notice, moved = "", []
    if "confirm" in request.POST:
        try:
            catalog.commit(todo, request.viewer.actor(), seen=request.POST.get("seen", ""))
        except catalog.Changed as refusal:
            moved = refusal.skills
        except Unreadable:
            notice = QUESTION_UNREADABLE.format(NOT_COMMITTED)
        except Refusal as refusal:
            return nothing_changed(request, str(refusal), back)
        else:
            note_saved(request)
            if one:  # a working copy has gone into its skill
                return redirect("show_skill", todo[0].revises_id or todo[0].pk)
            return redirect("skill_list")
    # Brings them up to date too, so that what is shown and said is what it carries.
    seen = asked_about((skill, TEXT) for skill in todo)
    moved = {skill.pk for skill in moved}
    if moved and len(todo) == 1:
        notice = ASK_AGAIN_ONE.format(NOT_COMMITTED)
    elif moved:
        names = ", ".join(skill.name for skill in todo if skill.pk in moved)
        notice = ASK_AGAIN_SEVERAL.format(names)
    return _ask(
        request,
        todo,
        title=f"Commit “{todo[0].name}”?" if len(todo) == 1 else "Commit these skills?",
        warnings=_commit_warnings(todo),
        button="Commit this skill" if len(todo) == 1 else "Commit these skills",
        back=back,
        ids=[skill.pk for skill in todo],
        seen=seen,
        notice=notice,
        moved=moved,
    )


def _commit_warnings(skills) -> list[str]:
    """What committing these will do."""
    new = [skill for skill in skills if skill.revises_id is None]
    warnings = []
    if any(not skill.custom for skill in new):
        which = "it" if len(skills) == 1 else "those that aren't custom"
        warnings.append(f"Players see {which} at once.")
    if any(skill.custom for skill in new):
        warnings.append("Players can't pick a custom skill: staff give it.")
    if len(new) < len(skills):
        warnings.append(
            "A working copy replaces the skill it is a copy of, which stays the same skill."
        )
    warnings.append("A committed skill isn't changed directly: it is revised in a working copy.")
    return warnings


@page("skill.change")
def delete_skill(request, skill_id):
    if request.method != "POST":
        return redirect("show_skill", skill_id)
    skill = _asked_for(request, "skill.delete", skill_id)
    if skill.deleted:
        return _deleted(request)
    notice = ""
    if "confirm" in request.POST:
        try:
            catalog.delete(skill, request.viewer.actor(), seen=request.POST.get("seen", ""))
        except catalog.Changed:
            notice = ASK_AGAIN_ONE.format(NOT_REMOVED)
        except Unreadable:
            notice = QUESTION_UNREADABLE.format(NOT_REMOVED)
        except Refusal as refusal:
            return nothing_changed(request, str(refusal), reverse("skill_list"))
        else:
            note_saved(request)
            return redirect("skill_list")
    seen = asked_about([(skill, catalog.ASKED_TO_DELETE)])  # which brings it up to date
    copy = skill.revises_id is not None
    return _ask(
        request,
        [skill],
        title=f"Delete {'the working copy ' if copy else ''}“{skill.name}”?",
        warnings=_delete_warnings(skill),
        button="Delete this working copy" if copy else "Delete this skill",
        back=_page_of(skill),
        seen=seen,
        notice=notice,
    )


def _delete_warnings(skill) -> list[str]:
    """What deleting it will do, who loses it first."""
    warnings = []
    if skill.revises_id is not None:
        warnings.append("The skill it is a copy of stays as it is.")
    else:
        if skill.status == COMMITTED:
            who = "staff can't give it once it is deleted" if skill.custom else (
                "players will stop seeing it"
            )
            warnings.append(f"It is in use: {who}.")
        if catalog.working_copy(skill):
            warnings.append("Its working copy is deleted with it, and comes back with it.")
    warnings.append("Only someone who may see deleted things can put it back.")
    return warnings


@page("skill.see_deleted")
def put_back_skill(request, skill_id):
    if request.method != "POST":
        return redirect("show_skill", skill_id)
    skill = _asked_for(request, "skill.put_back", skill_id)
    back = _page_of(skill)
    if not skill.deleted:
        return nothing_changed(request, "This skill isn't deleted.", back)
    if not spent(skill):
        back += "?deleted=1"
    try:
        save(Restore(skill), by=request.viewer.actor())
    except Refusal as refusal:
        return nothing_changed(request, str(refusal), back)
    note_saved(request)
    return redirect("show_skill", skill.pk)


def _seen(request, skill_id) -> Skill:
    """The skill with this ID, deleted or not, if whoever is asking may see it.

    One they may not see is answered as one that never was.
    """
    skill = Skill.all_objects.filter(pk=skill_id).first()
    if skill is None or not may(request.viewer, "skill.read", skill).allowed:
        raise Http404
    return skill


def _asked_for(request, action, skill_id) -> Skill:
    """The skill with this ID, if whoever is asking may see it and do `action` to it."""
    skill = _seen(request, skill_id)
    require(request, action, skill)
    return skill


def _page_of(skill) -> str:
    """Where to go back to: its page, or the list for a committed copy, which has none."""
    if spent(skill):
        return reverse("skill_list")
    return reverse("show_skill", args=[skill.pk])


def _offered(kinds) -> str:
    """What the add form says it offered, to compare with what may be added when it is sent."""
    return " ".join("custom" if custom else "ordinary" for custom in kinds)


def _kinds(viewer) -> list[bool]:
    """Which kinds of skill `viewer` may add: False for ordinary ones, True for custom ones."""
    return [
        custom
        for custom in (False, True)
        if may(viewer, "skill.create", Skill(custom=custom)).allowed
    ]


def _details(request, skill) -> dict:
    """What _skill.html shows of a skill to whoever is asking."""
    original = None
    if skill.revises_id is not None:
        original = Skill.objects.filter(pk=skill.revises_id).first()
        if original and not may(request.viewer, "skill.read", original).allowed:
            original = None
    return {
        "skill": skill,
        "original": original,
        "staff": may(request.viewer, "skill.read_status", skill).allowed,
        "mine": skill.owner_id == request.viewer.person_id,
    }


def _ask(
    request, skills, *, title, warnings, button, back, ids=(), seen="", notice="", moved=()
):
    """Ask before a step that can't be undone. The button sends the same again, confirmed.

    `seen` is what the question carries of what it shows; `notice` says why it is asked again,
    and `moved` are the IDs of those that have changed.
    """
    context = {
        "title": title,
        "warnings": warnings,
        "skills": [
            _details(request, skill) | {"moved": skill.pk in moved} for skill in skills
        ],
        "button": button,
        "back": back,
        "ids": ids,
        "seen": seen,
        "notice": notice,
    }
    return render(request, "skill_confirm.html", context)


def _deleted(request):
    return nothing_changed(request, catalog.DELETED, reverse("skill_list"))


def _not_directly(request, skill):
    return nothing_changed(request, NOT_DIRECTLY, reverse("show_skill", args=[skill.pk]))


def _loaded_form(request, skill, errors=()):
    """The edit form, with what is stored now."""
    state = loaded(skill, PARTS)  # which brings `skill` up to date, so fill in the boxes after
    return _form(request, skill, _stored(skill), state=state, errors=errors)


def _stored(skill) -> dict:
    """What the boxes hold for `skill` as it is."""
    return {name: getattr(skill, name) for name in PARTS}


def _typed(request) -> dict:
    """What was in the boxes, to show them again."""
    return {
        "name": request.POST.get("name", ""),
        "description": request.POST.get("description", ""),
        "needs_prep": "needs_prep" in request.POST,  # a box that isn't ticked sends nothing
    }


def _form(request, skill, boxes, *, state="", errors=(), kinds=()):
    """The form to add a skill, or, given one, to change it."""
    context = {
        "skill": skill,
        "boxes": boxes,
        "state": state,
        "errors": errors,
        "offered": _offered(kinds),
        "ask_kind": len(kinds) > 1,
        "only_custom": list(kinds) == [True],
    }
    return render(request, "skill_form.html", context)
