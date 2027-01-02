"""Who may do what with documents (§4, §23).

Staff read and write them: a Draft is its owner's alone. A player reads one that one of their
characters holds, and learns nothing else of it. To anyone else its pages are answered as
addresses with nothing at them are.

Any staff change one until it is committed. Committing and moving it back take Committer;
issuing, taking back and replacing take DocumentIssuer; deleting takes DocumentDeleter. Each
takes Staff as well, without which a document isn't seen at all.
"""

from core.access import (
    AllOf,
    AnyOf,
    Because,
    InStatus,
    NeedsTags,
    OrNone,
    Owner,
    Rule,
    SignedIn,
    declare,
)
from core.status import COMMITTED, DRAFT, ISSUED, WORKING
from writing.models import Issuance
from writing.versions import Versions


class _Holder(Rule):
    """One of the viewer's characters holds it now.

    Only PCs count: an NPC is staff's, who read a document as staff.
    """

    def judge(self, viewer, record):
        if record is not None and not record.deleted:
            theirs = Issuance.objects.filter(
                document=record.pk,
                character__owner=viewer.person_id,
                character__npc=False,
                character__deleted=False,
            )
            if theirs.exists() and Versions().current(record.pk) is None:
                return True, Because.KIND, "one of your characters holds it"
        return False, Because.WRONG_KIND, ""

    def takes(self):
        return "a character of yours holding it"


_STAFF = NeedsTags("Staff")
# Who sees it as staff do, with who it has gone to.
_WORKINGS = AnyOf(
    AllOf(InStatus(WORKING, COMMITTED, ISSUED), _STAFF),
    AllOf(InStatus(DRAFT), Owner(), _STAFF),
)
_ISSUER = NeedsTags("Staff", "DocumentIssuer")

declare("document.list", SignedIn(), "see your documents")
declare("document.list_all", _STAFF, "see the documents staff have written")
declare(
    "document.read",
    # So that staff are told there is nothing stored, as of a skill.
    OrNone(AnyOf(_WORKINGS, _Holder()), without=_STAFF),
    "read this document",
)
declare("document.see_workings", _WORKINGS, "see who a document has gone to")
declare("document.create", _STAFF, "write a document")
declare("document.edit", _WORKINGS, "change this document")
declare("document.commit", NeedsTags("Staff", "Committer"), "commit a document")
declare("document.issue", _ISSUER, "issue a document")
declare("document.take_back", _ISSUER, "take a document back")
declare("document.replace", _ISSUER, "replace a document")
declare("document.delete", NeedsTags("Staff", "DocumentDeleter"), "delete a document")
