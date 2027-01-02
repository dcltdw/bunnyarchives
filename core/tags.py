"""The fixed list of tags: the registry in §15 of the requirements.

Tags are how access is given. What each one allows is declared where it is checked. A tag is
added here only together with a row in the registry.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Tag:
    name: str
    gates: str  # in plain words, what holding it allows


TAGS: dict[str, Tag] = {
    name: Tag(name, gates)
    for name, gates in (
        ("root", "Everything (sudo-style mode switch)"),
        ("RootLogReader", "Reading the root action log"),
        ("Staff", "Nothing by itself; marks the person as staff"),
        (
            "TagAdmin",
            "Granting and revoking all tags but root; creating and editing Roles; "
            "permission settings",
        ),
        ("AuditReader", "Reading the audit trail. Medical values in it also need MedicalReader"),
        ("PolicyAdmin", "Changing all policy values"),
        ("OpsAdmin", "Editing the server settings"),
        ("EmailReader", "Reading whole emails, except links that let someone in"),
        ("DeletedContentReader", "Revealing deleted content"),
        (
            "AccountManager",
            "Creating accounts for other people; setting temporary passwords (only root can "
            "for a holder of root or TagAdmin)",
        ),
        ("AccountDeleter", "Deleting another person's account"),
        ("AccountRestorer", "Restoring a deleted account, before or after the purge"),
        (
            "WaiverReader",
            "Reading and accepting waivers; confirming and clearing the minor mark; "
            "recording guardian consent",
        ),
        ("DocumentDeleter", "Deleting Documents"),
        ("CatalogEditor", "Editing the Skill Catalog, including categories"),
        ("CustomSkillCreator", "Creating custom skills"),
        ("Committer", "Committing work and moving it back to Working. Not for Events"),
        ("RegistrationApprover", "Approving new player registrations"),
        ("RegistrationManager", "Releasing unpaid spots"),
        ("PaymentRecorder", "Recording payments at the door and confirming vouched ones"),
        ("StaffFreeReg", "Free staff registration"),
        ("CommunityFundManager", "Community fund operations"),
        ("RefundRecorder", "Recording refunds, credits and donations for a player"),
        ("BanViewer", "Seeing bans, with the personal data kept, and the blocked-IP list"),
        ("BanManager", "Setting and lifting bans, and changing the blocked-IP list"),
        ("CheckIn", "Marking and unmarking attendance"),
        (
            "PaperFormEntry",
            "Entering a paper form: the account, the registration and the medical answers. "
            "Not reading anyone else's",
        ),
        ("DocumentIssuer", "Issuing Documents to characters, taking them back and replacing them"),
        ("CharacterApprover", "Approving PCs; retiring a player's character"),
        ("LetterReader", "Reading post-event letters"),
        ("ItemCatalogEditor", "Editing the Items catalog"),
        ("InventoryEditor", "Inventory entries, owners and storage designations"),
        (
            "EventCreator",
            "Creating, editing and publishing Events; deleting one that is still a Draft",
        ),
        ("EventCloser", "Closing and reopening an Event"),
        (
            "MedicalReader",
            "Seeing medical data and emergency contacts (the severe-allergy flag doesn't need "
            "this tag); taking them offline, which also needs OfflineCopy; printing the medical "
            "sheet",
        ),
        ("KitchenReader", "Seeing dietary needs only, for people at the event"),
        ("WikiPublisher", "Publishing to the player wiki"),
        (
            "WikiModerator",
            "Permanently removing player notes and group pages; resetting wiki names; "
            "cancelling group invitations",
        ),
        ("OfflineCopy", "Making a personal offline copy"),
        (
            "EventHost",
            "Handing an event to the main laptop, restoring its backup onto another laptop, "
            "handing it back, and taking it back without the laptop. Setting up or restoring a "
            "laptop also needs MedicalReader",
        ),
    )
}

# Holders of these also enter a code from an authenticator app when they sign in.
NEEDS_SECOND_STEP = frozenset({"root", "TagAdmin", "MedicalReader"})
