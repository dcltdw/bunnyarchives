# Bunnyarchives — Requirements (Running Doc)

Architecture is out of scope. This document tracks discovered requirements as they're gathered; it should grow as more surfaces.

---

## Cross-Cutting Principles

- **One deployment serves one campaign.** Bunnyarchives is not multi-tenant; another campaign adopting it would run its own deployment.
- **Mistakes are reversible.** Every operation should be reversible by an appropriately-permissioned person. Named exceptions:
  - Under first-one-in-wins conflict handling, a refused stale edit is never applied — though it is preserved as an Awaiting Merge record (§12, §18).
  - **PII is hard-deleted** on account deletion and does not come back (§5). Everything else is soft-deleted and restorable, apart from the exceptions below.
  - **The root action log is append-only** — not modifiable or deletable, including by root (§15).
  - **Ban records persist**, including their retained PII copy, even after the source account is deleted. Un-banning is reversible; the ban record is not erased (§5).
  - **Legal documents (e.g. waivers) persist forever, unchanged** (§5).
  - **Some wiki content is deleted permanently**: old versions of published pages, pages taken down, and notes removed by a moderator (§25).
  - **A submitted post-event letter can't be brought back once its author replaces it** (§10).
- **Notifications go to email.** Keep an abstraction seam so another service could be swapped in — it's an easy barrier to create — but no other implementation is expected.
- **Players and staff are both people.** One person can be both (staff register for events, run NPCs, may play PCs). Player and staff are facets of a common "Person" concept. **A person is staff if they hold the `Staff` tag** (§15).
- **IDs are always random GUIDs, and are never reused**, not even after a restore from backup. Seeing a GUID should tell anyone "this is an ID". Names and codes that people read are separate from the ID.
- **Everyone can use it.** Meaning is never shown by colour alone, every chart has a text or table version, and everything works from a keyboard.
- **It works in a browser on laptops, tablets and phones.** Personal offline copies are the exception: laptops only in 1.0 (§18). **1.0 is built and tested on Macs and iPhones.** Windows and Android come later.


## Terminology

- **Revision** — the staleness marker on an editable unit, used by conflict handling (§12).
- **Supersession** — a *new document* replacing an old one, chained by reference (§4). Not an edit to the old one.
- **Edition** — an externally published rulebook version (§1).
- **Tag** — reserved exclusively for the permission system (§15).
- **Label** — inert organizational metadata on content; never gates anything (§23).
- **Status** — the behavior-bearing lifecycle state of authored content: Draft → Working → Committed → Issued (§23).
- **Draft** — the authoring status: unfinished, owner-only unless the type says otherwise (§23). *Not* the refusal artifact.
- **Awaiting Merge** — a refused edit preserved for manual resolution (§12). Formerly loosely called a "draft".
- **Activity** — the unified encounter/module/task entity (§14). Encounter vs. module is vocabulary only; task is operational work.
- **Run** — one showing of an Activity, with its own start time, space and status (§14). An Activity shown three times has three Runs.
- **Cast Group** — a named, sized role-group within an Activity, carrying its own alert chain (§16).
- **Item** — an in-game printable tag/card; a definition, never stock (§19).
- **Inventory** — out-of-game physical things with real quantities, owners, and storage designations (§19).
- **Phase** — a coarse scheduling bucket of the event day, day-qualified for multi-day events (§16). Runs are scheduled to phases; T=0 is the precise start, pinned separately.
## 1. Character Creation Wizard

- Two tiers: minimal (next field only) and somewhat helpful (brief reminders). A third, which quotes the rulebook, is a later phase.
- **The player chooses the tier, and can switch tiers mid-flow.**
- **The wizard must never LLM-summarize the rulebook.**
- **The system knows which edition of the rulebook it references.**
- **The current edition is a policy** (P19), changed via `PolicyAdmin`; §22 timing rules govern when a flip takes effect.
- Unanswered questions route through a query mechanism (email) to humans, **and bunnyarchives tracks the state of that query** (open/answered/ignored), not just fire-and-forget.
  - Answers may arrive in other ways, such as in person; the tracking ticket is updated to match. **The player can mark a ticket DONE; all other status changes are Staff-only.**

## 2. Events

- Held ~4x/year by default — **frequency is configurable**, default is 4. Events are currently single-day Saturdays in practice, but **the system must not enforce any day-of-week constraint**.
- Seam for multi-day events (3-day, 5-day, etc.) exists from the start, even though events are 1-day for now.
- **Multi-day events affect the entire event model**, not just scheduling — including:
  - Check-in can happen at any time during the event (e.g., a player may check in on Day 2).
  - **Attending any part of a multi-day event counts as having attended it** (relevant to §7, §10).
  - Registering/paying for only part of a multi-day event is **not** needed functionality.
- **Events have a capacity** — waitlist mechanics in §3. **It counts players only**; staff don't use up spots.

## 3. Registration & Payment

- RSVP + payment; payment may be detached from RSVP (e.g., season passes).
- **Capacity & waitlist**: when a spot frees up, the system waits a short delay (in case the opening was a mistake), then notifies the first person on the waitlist via email and moves them from waitlist to registered-but-unpaid.
- **Unpaid spots don't expire.** Staff with `RegistrationManager` release them by hand. The person is emailed, and the spot goes to the waitlist as above.
- **Season pass duration is configurable**: either a number of events or a fixed end date. **No grandfathering** — a change applies to outstanding passes; remediation is the existing manual refund/credit path (§22, risk R10).
- **Missed-event credit**: manual by default (staff-applied per player). Automated/policy-driven credit is a **later-phase feature**.
- **Refunds are entirely manual, at staff discretion** — no automated refund flow.
- **Recording a refund, credit or donation for a player needs `RefundRecorder`**, and the player is emailed what was recorded. This includes choices recorded when an event is cancelled.
- **Event cancellation**: if an entire event is canceled, staff need an easy way to record each player's choice, typically one of: full refund; partial or full donation of the money to the LARP (no refund, no future credit); credit transferred to the next event. (Illustrative, not locked: one admin screen with tickboxes covering all players in one go.)
- **Staff discounts**: always free (100% comp), no partial-discount case. Free registration is denoted by a dedicated staff tag (e.g., `StaffFreeReg`). Audit trail = the registration record itself.
- **Community fund**:
  - Single ongoing pool (not reset per event).
  - Donations accepted from anyone: a **dedicated donation page** exists, and regular registration checkout offers a **donate option**.
  - **Policy dictates whether Community Fund Managers must approve each use of funds, or players may self-select** fund use.
  - Balance visibility is a policy (§22). Like all policies it is changed via `PolicyAdmin`; Directors are expected holders of that tag.
  - Donor identity **and donation amounts** are visible only to a dedicated staff tag: **Community Fund Managers**. This tag exists solely for this purpose.
- **Paying for another player's registration**:
  - **It works only from a link or code that the player being paid for creates.** There is no box to type a name or email into, because the answer would reveal who plays (§7).
  - Beneficiary always receives confirmation.
  - If a specific person paid, they also receive confirmation.
  - If paid via community fund, confirmation instead routes to Community Fund Managers.
- **Registration transfer to a future event**:
  - Default: no extra charge regardless of price difference.
  - Overridable by policy (P31), for all events or for one.
  - Some special events may disallow transfers entirely, or require additional payment to transfer in.

### Registration States

A registration is always in one of these states:

| State | Meaning | Uses a spot |
|---|---|---|
| **Awaiting approval** | The account is new and staff must approve it first (P9) | No |
| **Waitlisted** | The event is full | No |
| **Unpaid** | Has a spot, and payment is still due | Yes |
| **Paid** | Paid by the player, by someone else, with a season pass, with credit or from the community fund | Yes |
| **Free** | Staff, with `StaffFreeReg` | Only if they will also play |
| **Released** | Staff released an unpaid spot | No |
| **Cancelled** | The player cancelled, or the event was cancelled | No |
| **Transferred** | Moved to a later event | No |

- **Every change of state is kept**, with who made it and when.
- **"Plans to pay at the door" is a mark on an unpaid registration.** The player or staff can set it, and it feeds the door-payment list (§16).
- **A player can cancel their own registration** at any time until they are checked in. Any refund is up to staff, as above. The spot goes to the waitlist.
- **Someone who is unpaid can still be checked in.** They are flagged as unpaid until the payment is recorded (§8).
- **Someone who will both play and staff uses a spot**, because they are also a player.

## 4. Documents (Player-Facing)

- **Documents are communal artifacts owned by Staff.** They are *issued to characters*, not owned by the receiving player.
- **One document may be issued to many characters**, simultaneously or at different times. Model this as **Document** (the artifact) and **Issuance** (character X received document Y, on date Z).
- **Content is identical across all issuances.** No per-recipient variation; no templating.
- **Issuance targets a Character, not a Person.** A player whose character retires no longer has access to that character's documents through a new character. Retrieval is character-scoped.
- **A document is text, a PDF of at most 20 MB, or both.** bunnyarchives doesn't check a PDF for hidden details, as with published ones (R15).
- **Any staff member can write and edit a document until it is committed.** Committing needs `Committer`, and issuing needs `DocumentIssuer`.
- **Players aren't emailed when a document is issued.**
- **Recipients are not visible to each other.** A player cannot learn who else received the same document.
- Issued at check-in (letters, rumors, other materials) by staff with `DocumentIssuer`; retrievable by players at will after the fact.
- **Staff can plan an issuance beforehand**: this document, for this character, at this event. **Check-in shows what is planned for each character, and turns each one into an Issuance when it is handed over.** A planned issuance is not visible to the player.
- **A handout recorded offline carries the exact text handed out** (§18). If the document has changed online since then, staff are shown the mismatch and nothing is issued automatically.
- **Documents aren't limited to check-in**: additional documents may be issued over the course of an event, and optionally between events as well.
- **For all documents, regardless of when/how issued, retrieval by the player should be easy** — a single consistent place/mechanism, not split by delivery timing.
- **Documents follow the content lifecycle (§23)** — Draft → Working → Committed → **Issued**. Issued is the player-visible state; only Documents reach it.
- **Documents are permanent once issued — cannot be revoked, *except* by explicit staff deletion** (see below). There is no player-facing revocation and no expiry.
- **Deletion (§5 soft-delete model) applies at two levels, with distinct meanings and different tags:**
  - **Delete an Issuance** — fixes a mis-issuance to one character. **It needs `DocumentIssuer`, the same tag as issuing**, so whoever is at the door can undo a wrong hand-out. That character loses access; other recipients are unaffected.
  - **Delete the Document** (`DocumentDeleter`) — removes it from every character who received it, in one action.
  - **Hiding it from the player is the intended effect.** This is deliberate and is the one sanctioned form of revocation.
- However, a new document **may supersede** an old one; system must handle this gracefully (supersession, not deletion — see Terminology).
  - **Everyone who had the old one gets the new one at once.** One person with `DocumentIssuer` does it, in one step. If the new one is deleted later, the old one counts again.
  - **Supersession obscures previous versions from players.** Staff can still reach them, but not casually — e.g., a confirmation dialog, a SUPERSEDED watermark, or other high-visibility markings.

## 5. Player Profiles

- Fields: name, email, emergency contact, **dietary needs** (one field — quick-flag common items like dairy/gluten plus free text, e.g. kosher; subsumes the former *dietary restrictions* and *food allergies*), notable non-food allergies (separate field). Phone optional. **No address field, ever** (no physical mail use case in the system).
- **Emergency contact is structured**: name, relation, phone, email.
- **Non-food allergies**: scope = anything that could induce a reaction requiring an inhaler or, especially, an epi-pen.
- **Severe-allergy flag**: applies to **any allergy, food or non-food**. The player names the allergen and marks it as epi-pen level, on either field. **These must be flagged/highlighted distinctly as true dangers**, easy for staff to spot quickly. **Severity is self-reported by the player.** If the flag is not set, its place shows *None declared* or *Not answered* (below), so nobody mistakes silence for "no allergy".
  - **All staff registered for an event see the flag and the allergen** for everyone at that event, with no medical tag needed. The form tells the player this.
- **All other medical data is tag-gated** (§15): allergy details, dietary needs and the emergency contact. It does **not** generally appear in reports. Any report may opt to include it, but only medical-tag holders see it there.
- **Medical data goes offline only with a medical-tag holder.** Every offline copy includes the severe-allergy flags. The rest is included only if the person making the copy holds the medical tag (§18).
- **A medical field with nothing to show says why**, using one of three labels:
  - *None declared*: the person said they have none.
  - *Not answered*: the person has not said. A purged field returns to this.
  - *Hidden from you: ask ⟨medical holder⟩*: shown to staff without the tag on **every** profile, whether or not there is data, so the label itself reveals nothing.
- **Every registration asks the person to confirm or update their medical data**, including the severe-allergy flag and emergency contact. "None" is an answer.
  - **Once an event has been handed to the main laptop (§18), the form also says "tell staff at check-in about any change"**, because later changes may not reach the laptop or the printed sheet. The laptop shows when its medical details were last updated.
- **Each event has two named medical holders on site**, so there is still one if the other is hurt or away. Each holds the medical tag, and carries a full offline copy (§18) and a printed sheet of medical details and emergency contacts. In 1.0 a full copy needs a Mac; a holder without one uses the main laptop and the printed sheet. **Printing the sheet needs the medical tag**, and it is destroyed after the event.
- **Minors are allowed.** At registration, every player is checked for **valid waiver(s) on file; which waivers are required is configurable** (P5). See [Waivers](#waivers).
- **Sign-up asks "are you under 18?"** Yes sets the minor mark at once. The answer is self-reported, and whoever checks the waiver confirms it, or sets the mark if the answer was wrong.
- **A minor is also asked for the month they turn 18.** Staff are reminded when it arrives, and then clear the mark.
- **All staff can see the mark; other players can't.** A minor is hidden from the player list by default (§7).
  - **Showing a minor in the player list needs a guardian's consent.** The minor can't turn it on alone. This covers their name, character and email, and the "let people find me" setting (§7).
  - **The same consent is needed before a minor can choose a wiki name, write wiki notes, or create or join a group** (§25).
  - **The consent is recorded**: who gave it, when, and either a copy of the guardian's email or the name of the staff member who noted it. The record is kept with the waiver.
  - **If the guardian withdraws consent, the minor is hidden again.** That is recorded the same way.
- **Reading a waiver needs `WaiverReader`**, because waivers hold birth dates and guardian details. Other staff see only whether a valid waiver is on file.

### Waivers

- **A waiver gets on file in one of two ways**: signed on paper, and scanned or photographed by staff; or uploaded by the player. Paper originals are kept.
- **Staff with `WaiverReader` accept or refuse it.** They check that it is the right version, that the name matches, that it is signed and, for a minor, that a guardian signed it. A refusal gives a reason, and the player is emailed.
- **An accepted waiver lasts until a new version is required.** When staff change the required version (P5), older ones stop counting, and players are asked to sign the new one.
- **Registration goes ahead without a valid waiver**, and tells the player what is missing. **Nobody is checked in until every required waiver is accepted**, which can happen at the door.
- **Deleting an account makes its waivers void at once.** The documents are still kept forever (below), but they stop counting as on file. **They stay void even if the account is restored**, so a returning player signs again.
- **Players in the UK or the EU are out of scope.** Keeping waivers and other records after an account is deleted has not been checked against the privacy laws there. A campaign with players there should get qualified advice first.

### Deletion Model (resolved)

- **Deletion is a "marked for deletion" bit, not removal.** It is fundamentally a **filter**, not a security control — deleted objects drop out of default views and out of reports.
- **Account deletion** is invokable by the player ("delete my account") or by staff with `AccountDeleter`. **If staff delete an account, its owner is emailed**, including the date their personal data will be removed. A **deleted account cannot be logged into.**
- **The confirmation screen lists what is kept**, for everyone: name, attendance and payment history, signed waivers, wiki notes, and entries in the audit log. It also says how long backups keep what is erased ([Removals and Backups](#removals-and-backups)).
- **PII is hard-deleted. Everything else is soft-deleted.** Character sheets and PELs persist with the delete bit set.
  - **PII is defined (resolved — blocker cleared): contact channels (email, phone), medical data (dietary needs, allergies, severe-allergy flags, meal selections incl. free text), the month a minor turns 18, third-party contact data (emergency contact, all fields), and credentials (password hash).**
  - **Not PII — survives deletion: name, participation record (attendance history, payment facts), waivers, and creative output** (sheets, PELs, comments, annotations — soft-deleted).
  - **PII purge happens after a 7-day hold.** **Within the hold, undelete is a simple bit-flip** restoring everything, PII included, except staff powers (below) and waivers, which stay void.
  - **Financial data splits.** *That a payment occurred* — amount, date, what for — **persists**. **Card details never reach bunnyarchives** (§8), so there are none to delete.
- **Carve-out: the audit trail retains PII past account deletion.** Hard-delete does not sweep the audit log — otherwise the "who made this change" tracing the log exists for would be destroyed. This is a named exception to the deletion promise, alongside bans.
- **Carve-out: waivers — like all legal documents — persist forever, unchanged.** The *document* persists even though it contains PII (signature, DOB for minors, guardian info); the corresponding profile *fields* still purge. **Being kept is not the same as counting**: the waivers of a deleted account are void ([Waivers](#waivers)).
- **Carve-out: a deleted player's wiki notes stay up** under the person's wiki name, because others may have edited or relied on them. A moderator can remove them (§25).
- **Undelete after purge:** root, or a holder of the **`AccountRestorer`** tag (§15), **re-adds an email address to the account, then starts the Forgot Password flow**, which emails the user to set a new password. This is also the returning-player path: staff undelete the old person record and attach the current email, restoring characters and history.
  - **Staff first confirm who the person is**, in person or against a signed waiver (a void one is fine for this), and record how they did it.
- **A restored account comes back without staff powers**, within the 7-day hold or after it. No tags or Roles return; they must be granted again.
- **Restoring an account always needs `AccountRestorer`**, within the hold or after it.
- **Cascade:** deleting a parent marks its children deleted. **Undeleting a parent undeletes its children.** Each object also carries its own independent bit, so an object deleted separately before its parent stays deleted when the parent is restored.
- **Deleted characters do not occupy character-cap slots** (§6). Note the deliberate asymmetry with skill caps: **character caps gate creation only** ("can I make a new one?"), whereas **skill caps apply retroactively**.
- **Deleted PELs** only arise when a player submits a PEL and then deletes their account; whether a deleted PEL satisfies other criteria is not germane.
- **Visibility of deleted content** requires the **`DeletedContentReader`** tag (§15). For holders, every relevant view offers an **"also include deleted content"** toggle.
  - **This is a UI-level toggle, per page — not an underlying design concern.**
  - **The toggle is not sticky** — it does not persist across views or sessions.
  - **Filters are orthogonal to rules/tags.** Root mode does *not* auto-reveal deleted content; a root user still toggles the filter.
  - **Children of a deleted parent do not surface** unless specifically navigated to. Considered an unlikely path.
- **Deleted content is excluded from offline copies** (§18).
- **Derived content outlives its source.** Where staff have derived material from something later deleted — e.g. plot notes written from a PEL (§17) — the derived material is staff-owned and **persists**. **A provenance line replaces the deleted source**, which holders of `DeletedContentReader` can reveal via the same per-page toggle.

### Removals and Backups

- **Restoring from a backup must not bring back anything that was removed.** Otherwise a restore could let a banned person back in.
- **These are repeated after any restore, before the site reopens**: deletions, purges of personal data, bans, removals of tags and Roles, removals from wiki groups, and, on the wikis, take-downs, moderator removals and updates to published pages (§25).
- **They are therefore recorded separately from the database**, at the moment they happen, and copied to where the backups are kept. The record says what was removed, but doesn't hold the removed content.
- **Erased personal data stays in backups until they expire, about 30 days later** (§20). **There is an exception: a copy of the backups as they were at an earlier time**, which the volunteers make only on purpose, to recover from damage. Nobody can remove such a copy for 30 days after it is made, so erased data can then stay for about 60 days. Either way, AWS can take a few days more to remove a backup or a copy.
- **The delete-account screen says both**, in words like these: *"Apart from what is kept, we erase your personal details 7 days after you delete your account. They then stay in our backups for about 30 days more. If we have to go back to older backups to repair the site, that makes a new copy of those backups, which nobody can delete for 30 days. Those details can then stay for about 60 days after we erase them."*

### Bans

- **Seeing bans needs `BanViewer`. Setting and lifting them needs `BanManager`.** The two cover different things, so one person can hold both.
- **Bans survive account deletion.** The **Ban object holds its own copy of the PII** (**name and email**), so the source object's PII can be hard-deleted while the ban record persists.
- **The system flags a probable match at registration; it does not block.** Evasion by changing name and email is a **known and accepted risk**.
- **Ban PII is visible to anyone who can see bans** — no separate gating.
- **Bans are reversible, but the retained PII is not purged on un-ban.** The ban record functions as a **ban audit log**.
- **The player is told** that deletion will not remove their information, because they are banned.

## 6. Characters

- Players start with **zero characters** (base case) — zero Active is valid at any time.
- **Maximum of 1 Active PC per player** (kind = PC only; NPCs exempt, see below).
- **PCs require staff approval** (`CharacterApprover`) — a status axis parallel to Speculative/Active/Retired: **Not Submitted / Awaiting Approval / Changes Requested / Approved**. The player submits the character when it is ready, so unfinished ones don't fill the approver's queue. An approver who wants changes says what they are, and the player submits it again. The axis applies to PCs only; NPCs are staff-created and ungated.
  - **A character is approved once, when it is first created**, whenever its player joins the campaign. After that, nothing goes back for approval: not new skills, and not changes to the sheet.
  - **Approval doesn't make a character Active; the player does that** (§13). When a PC is approved, the player is emailed and shown a "make active" button. **At check-in, staff with `CheckIn` can activate an approved character with the player present**, because players can't sign in to the main event laptop.
- **A character sheet holds**: the player's name, the character's name, the character's pronouns, skills, a background, long-term goals, short-term goals, open notes, and staff notes. The player's name comes from the account. The goals, the open notes and the staff notes may be left empty.
  - **The player can change everything on their own sheet at any time, except locked skills (below) and the staff notes.** That includes the character's name after approval.
  - **Players never see the staff notes**, or that there are any. They are in no player's page, print or export.
- Skill cap: **one number for every PC** (P6, default 2), which a Director raises over time. **No character can have a different cap.**
- **A policy says whether players can change skills once picked** (P33, default off). While it is off:
  - **Until a character is approved, its player can change its skills freely**, also when staff have asked for changes.
  - **Approval locks the skills it has.**
  - **A skill added after approval locks when its player is checked in at an event**, to play (§9), not when an event starts. Someone who registered and didn't come has no check-in, so their picks stay open. If the cap goes up after event 1, the player can pick a skill and change their mind until they are next checked in. Someone checked in only as staff isn't playing their character, so nothing of it locks.
  - **Staff can still remove or change a locked skill.**
- **Custom skills count toward the cap unless a policy says otherwise** (P34, default on). While they count, staff can't give one to a PC that is at the cap.
- **Global skill cap increases apply retroactively** to existing characters.
- **Adding skills is player self-service**; a system for **character advancement** exists.
- **Character self-service includes a Print option**: outputs player name, character name, event date, and character skills; more fields may be added by configuration (P7), but never the staff notes. The event date is the next event's unless another is chosen.
- **Speculative PC cap is policy-driven**: default 3, applying to **kind = PC only** (P8). **NPCs are uncapped** — the former staff cap of 10 is removed.
- **The rulebook is the authoritative source of the skill list; bunnyarchives holds a manually-maintained Skill Catalog mirroring it**. "Defined in the rulebook" means authority, not storage.
- **Character sheets reference catalog entries by identity (picklist) — never free text.** This is what makes the §16 skill-count report, the §9 prep-flag report, self-service adding, and printing work without fragmentation.
- **Catalog entries are identity-bearing — the label model again (§23):** the UUID is stable across renames; renaming propagates to every sheet; rename collisions are rejected; **a genuinely new skill gets a new UUID** (an edition renaming *Deception* → *Subterfuge* is a rename of the same entry, preserving continuity).
- **The catalog is validating**: entries carry attributes — name, requires-prep flag (§9), and **prerequisites** — and self-service enforces **the cap and the prerequisites**. (No cost attribute in the shipped system — see Advancement.)

### Advancement & Validation

- **The shipped advancement system is the cap, full stop**: the number of skills a character may hold is **set universally by staff** (P6), and **staff will raise that number over time** (retroactive, per §6/§22). There is no currency, no XP, no spend.
- **Priorities, verbatim intent:**
  - **Absolutely needed**: the cap system above.
  - **Nice to have**: seams such that a currency module (e.g. earn XP by attending events or making donations; XP converts to CP; CP is spent on advancement) and a cost module could be swapped in later.
  - **Not needed**: implementing any such alternative system.
  - **More important than the seams**: not complicating currency/costs just to have them. **If the seams don't survive to the end product, that's fine.**
- **Prerequisites are expressive**: a boolean structure (AND/OR) over condition atoms — required skill UUIDs, **counts** ("any 3 of …"), and **non-skill conditions**. **Condition types are pluggable sub-modules with a seam for easy add/drop.**
- **Counts range over an explicit picklist of skills, a category, or a list of categories.** Catalog entries therefore carry a **category attribute**; the **category vocabulary is a policy-managed list** (P20), while assigning categories to a skill is ordinary catalog editing. The list starts empty, and a prerequisite can't count a category until staff have added some.
- **Shipped non-skill condition sub-modules**: **events attended** (reads attendance records, §9), **holds a specific document** (reads Issuance records, §4 — issuance as unlock), and the **staff-manual flag** ("staff says this character qualifies" — the universal escape hatch). Note the cross-module reads these create: prerequisite validation depends on attendance and issuance data.
- **Validity violations are flagged, never auto-resolved.** A soft-deleted prerequisite, or any rule change that strands a character's existing skills, flags the sheet for staff attention; resolution is manual (edition changes ship human-applied conversion rules). Application of the §22 current-state rule.
- **No re-pricing, ever** — acquisitions are completed historical facts (§22) and are never re-processed. Moot in the shipped system (nothing has a price) but binding on any future currency module.
- **Creating a custom skill is gated by its own separate tag**, distinct from catalog editing (plot staff and the rules committee may be different people; one-tag-one-thing, §15). **Custom skills go through the §23 lifecycle like any entry** — a mid-event boon takes the quick Draft → Working → Commit hop before it's grantable.
- **Skill removal from the game = soft-delete of the catalog entry (§5 model).** The delete bit acts as a filter on every character sheet that holds the skill; **undeleting the entry instantly restores it everywhere.** Deleted skills follow the §5 rules: excluded from reports and prints, revealable via `DeletedContentReader`.
- **Catalog entries follow the §23 lifecycle** (Draft → Working → Committed; entries never reach Issued). **The player-facing picklist shows Committed entries only** — staff stage a new edition's skill changes in Working and commit them when the edition publishes. **Revising a committed skill makes a working copy**; players and sheets keep using the committed version until the copy replaces it (§23).
- **Players can't pick a custom skill.** Staff with `CustomSkillCreator` give it to a character, and only staff can take it away.
- **Custom skills are catalog entries too**, marked custom, each with its own UUID: granting one means **"create a brand-new custom skill, or choose from the picklist of existing custom skills."** Amy's *firewalking* and Bob's *waterwalking* are fundamentally different entries; a later grant of *firewalking* to Carol reuses Amy's entry.
- **Catalog editing is gated by its own dedicated tag** (one-tag-one-thing, §15).
- **PC and NPC are one Character entity, distinguished by an immutable `kind` discriminator.** NPCs share the Active/Retired/Speculative status model; all other rules key off kind:
  - **Max 1 Active, the approval axis, and cap/prerequisite validation apply to PCs only.** An Active NPC means "in play in the world," not exclusive; NPC sheets may break player rules by design (they still reference catalog skills by identity, custom skills included).
  - **NPCs never surface in the player list (§7) or the skill-count report (§16)** — reports are over PCs unless a report explicitly states otherwise.
  - **Status transitions**: PC rules as written below; NPC statuses are staff-managed freely.
  - **Documents are issuable to NPCs** — the villain holds the letter; issuance-as-unlock (§6) works unchanged.
- **`kind` is immutable.** PC-to-villain and NPC-to-PC conversions are handled by **re-creating the character as the other kind** — the new character starts fresh; history and issuances stay with the old one, which is typically Retired.
- **NPCs are person-owned** (the creator, by default) **with ownership transfer. Transfer is free** — no dedicated permission; anyone who can edit the NPC can reassign its owner, with accountability via the audit trail (§15).
- **Owner-deletion rescue (rescue-after model)**: when an owner deletes their account, the §5 cascade soft-deletes their NPCs as usual — no blocking, no auto-transfer. **Transferring a deleted person's NPC to a new owner clears the inherited deletion**, restoring it. Zero new machinery; the cascade plus transfer already covers it.
- **Per-event casting (who portrays an NPC) is deliberately out of scope** — Cast Groups (§16) remain a schedule filter only.
- **There is no separate Dead state — Retired covers character death.**

## 7. Player Visibility (Other Players List)

- **Security-motivated**: unauthenticated users see nothing. Even among players, the list is gated to players Staff has marked as having *attended* (not merely registered) at least one event.
- **No list at all is shown to players who haven't attended an event** — explicitly to prevent a malicious actor from registering just to check whether a specific person (e.g., a stalking target) is registered.
- **Sign-up and password reset give the same answer whether or not the email is known**, for the same reason.
- Default visible fields: first name, last name initial, Active PC name (unambiguous — max one Active PC, §6; NPCs never appear here).
- Players can opt to hide name, character, or both. **Minors (§5) start with both hidden**, and showing either needs a guardian's recorded consent.
- Hidden entries are omitted from the list, but a **discreet summary line** appears at the bottom (e.g., "+2 more players with hidden info").
- Players can opt in to publish their email on this list. For a minor, this needs the same consent (§5).
- **A separate setting, "let people find me when inviting to a group"**, controls the wiki group search (§25). It is on by default. For a minor it is off until a guardian consents (§5).

### 7a. Related Staff Controls (surfaced by the above)
- **Every account's email address is confirmed before its first sign-in**, by opening a link sent to it. That goes for accounts set up by staff too. **Accounts made before the site could send email count as confirmed.**
  - **Someone signing up has no account until they open the link**, so a mistyped address leaves nothing behind, and they sign up again.
  - **If staff mistyped an address, someone with `AccountManager` can correct it** until it has been confirmed.
- **Sign-ups and password-reset emails are limited** for each internet address and each email address.
- Ban a player — **blocks both login and registration** (`BanManager`, §5).
- Disallow registration from a specified IP list.
- Global on/off switch for New Player Registration (P30, default **Off** until the site is ready).
- When registration is On, a policy toggle for whether new registrations require manual approval (to catch banned/malicious actors re-registering under a new email). **Approval is performed by a dedicated tag** (`RegistrationApprover`, §15).

## 8. Payment Data Handling

- **Card details and billing address are entered only on the payment company's own page or embedded form.** They never reach bunnyarchives, not even briefly. Handling them ourselves would bring security rules a volunteer team couldn't realistically meet.
- **bunnyarchives keeps** the payment company's reference, the amount, the date and what it was for.
- This applies to every payment: registration and donations (§3) and meal plans (§21).

### Payments at the Door

- **Cards are taken on the payment company's own card reader or app**, never by typing details into bunnyarchives.
- **Staff with `PaymentRecorder` record the payment**: the amount, how it was paid, and when. bunnyarchives adds who recorded it. A reference number is optional.
- **Recording a card payment means that person saw it go through.** It is marked *vouched* until **a different person** checks it against the payment company's records and marks it confirmed. The payment may turn out to have failed (R14), so staff have a list of vouched payments to follow up (§16).
- **"Paid online, receipt seen" is one of the ways to pay.** It is for someone who paid online after the main laptop last synced, so nobody is asked to pay twice. It is vouched like a card payment.
- **If a sync shows that someone paid twice, staff are told**, and can refund one (§3).
- **A door-takings summary** shows how much each person took, by payment type, so the cash can be counted against it.
- **This works on the main event laptop too** (§18), for people already registered. Everyone else uses the paper form (§11).

## 9. Check-In

- Staff with `CheckIn` verify payment (recorded as in §8) and mark attendance at event start; system separately supports marking/unmarking attendance at any time. **Someone unpaid can be checked in**, and is flagged as unpaid (§3).
- **Attendance model (resolved)**: **one record per person per event** — a state mark (last-in-wins, §12), set at check-in whenever that occurs during the event, reversible per the rule below. **Per-day presence is not modeled**; the check-in **timestamp is recorded as metadata** with no semantics ("check in on Day 2" means only that the action stays available all event).
- **The attendance record carries a capacity field: attended-as player / staff / both** — defaulted from the registration, editable at check-in and after. This is what drives dual-kind PEL availability (§10).
- **Attendance implies registration**: no attendance record without a registration record, ever (at-the-door registration §11 covers walk-ons; staff register via `StaffFreeReg`). With no internet, anyone the main event laptop doesn't know is checked in on paper. Their registration, then their attendance, is entered after reconnecting (§11).
- **Any check-in mistake must be reversible.**
- **Checking someone in to play locks the skills picked for their characters before it** (§6, while P33 is off), and undoing the check-in unlocks them. Checking in as staff alone locks nothing.
- **Check-in must work offline**, on the main event laptop (§18).
- Check-in "what to prepare" items:
  - Can live on the **player object** (e.g., "have $15 refund check ready for John") or the **character object** (e.g., "this character always receives 2 Rumors").
  - **Prepare-items are typically not free text** (free-text materials are handouts, i.e. documents §4) — they are a **list of items and desired quantities** (quantities can vary wildly), i.e. the item-collection building block (§19).
  - Recurring character items are **dictated by the character sheet**, not re-confirmed each event.
  - **Report**: "what needs to be ready at check-in?" — a **print list of Items** and a **gather list from Inventory**, aggregated from player and character collections (§19), and a **list of Documents** from the planned issuances (§4). The gather list is expected to be empty; an entry on it is the exception.
  - **A single "checked in?" flag asserts that everything due for handover has been handed over.** An **exceptions field** lets the person doing check-in note deviations: *"Small lantern was broken; Danielle will come by staff center later."*
  - **Report**: for skills requiring prep, shows how many and for which characters.

## 10. Post-Event Letter (PEL) System

- Template authored by Staff; PEL becomes available only to players who *attended* the event (not merely registered) — read from the attendance record (§9).
- Made of multiple sections/questions; answers may feed into various collated reports.
- **Routing mechanism** to send a player's section answer to one or more staff members exists as a **seam now, implemented in a later phase**.
- Visibility tiers:
  - Not fixed at two levels — **fully configurable**. Any piece of PEL info can be gated to a **staff tag**. **As shipped, `LetterReader` reads all of it** (§15).
  - Staff tags **may not be strictly hierarchical** (i.e., tags don't necessarily nest/inherit).
- Deadline: PELs are always accepted, but a deadline may exist as an **incentive** (not a hard cutoff) for on-time submission. **The incentive itself is staff-set and out of system scope.**
- **PELs cannot be edited once submitted** — but a new submission within the incentive deadline is allowed and **clobbers** the previous one.
- Staff have their own PEL variant — different template, same underlying process.
- **A person who both played a PC and NPC'd at the same event** (expected to be very rare) submits **one PEL of each kind** — the player-facing one and the staff-facing one, driven by the attendance record's capacity field (*both*, §9).
- **The staff-facing PEL is seeded with links to the staff member's Activity Closeout writeups** from that event (§24) — "this is what you did at the event." Amy completed three closeouts; her staff PEL opens with three links.

## 11. Staff & Roles

- **Director is a Role, not a tag** (§15): a set of specific tags, including `TagAdmin` and `PolicyAdmin`. It is not a hardcoded special case. It does not include root; a Director who also holds root must switch into it (§15).
- Access model (see §15): granular permissions attach to **tags**; holders of `TagAdmin` assign people to tags. Effective permission is the **AND of all relevant tag permissions — a DENY anywhere wins**.
- Staff can register for events at no cost (`StaffFreeReg` tag, §3); can indicate availability for early setup, late strike, or partial-day-only presence — **set by the person or by an Event lead** (both mechanisms exist).
  - Availability conflicts between the two mechanisms resolve as **last-in wins** — an instance of the general state-transition rule (§12), not an exception. The use case is: "Hey, John — can you mark me as available for that? Thanks!"
- **Staff member status** during an event: default value set is **NOT ARRIVED, OFF SITE, ON SITE, IN AN ENCOUNTER, IN A MODULE, RESTING, SLEEPING, HAS LEFT** — the set is configurable (more/fewer states). Surfaced on a staff-status dashboard (§16) that also works offline (§18).
- At-the-door registration: **no offline support** — payment can't reasonably be queued offline, so this flow assumes connectivity.
  - **With no internet, use a paper form.** This covers walk-ons and anyone who registered online after the main event laptop last synced.
  - **Before accepting a form, door staff look the name up in the ban list**, which is on the main event laptop (§18). If the event was not handed over to a laptop, the check waits until the form is entered.
  - **The form asks for**: name, email, waiver (with guardian details for a minor), medical details including severe allergies, emergency contact, and payment (amount, method and who took it).
  - **Door staff tell a medical holder (§5) at once about any severe allergy on a form**, because the system doesn't know about it yet.
  - **The Check-in Role enters the forms afterwards.** Entering one is its own action (`PaperFormEntry`): it creates the account and the registration, and types in the medical answers. It doesn't let that person read anyone else's medical details.
  - **When the form is entered**, the ban list is checked again, the registration is recorded, and attendance is marked. The paper is then destroyed, like the medical sheet (§5), except for a signed waiver, which is kept.

## 12. Staff-Only Character Notes

- **The first version is one box of staff notes on each character.** The headings below come with the working notes (§14).
- Section headings (e.g., "for next event," "archive," "to do," "potential ideas," "lines & veils," "plots") are **configurable via global policy**, not by individual staff members.
- **Edit conflict handling**: **first-one-in wins**, where **"first in" means first to reach the server** — not first by wall-clock. An offline edit made earlier but synced later loses. Deliberate; write it down because someone at an event will feel wronged by it. While an event is run from the main laptop, its records can be edited only there (§18), so nobody online can get in first. Anything else edited on the laptop is settled when it syncs.
- **The versioned unit is declared per object type**, fine-grained by default: the **section** for sectioned objects (working-knowledge notes), the **field** for form-like objects (character sheets). Edits to *different* units of the same object never conflict.
- **Content vs. state rule**: **content edits are first-one-in-wins; state transitions and signals are last-in-wins** (idempotent where possible) — status flips, availability marks (§11), check-in marks, staff status, and schedule changes including T=0 (§16). Refusing a status flip because someone else flipped it first is nonsense.
- **For state, "last in" means last *made*, not last to arrive.** Every change stores both when it was made and when it was received. If an older change arrives late, the newer one stands and staff are shown the late one.
- **A refused edit is preserved as an *Awaiting Merge* record, scoped to its owner.** It stores: owner, target unit, **the base revision it was made against, and the complete submitted content**. **Diffs are derived on demand — never stored as the source of truth.** (A stored patch can fail to apply once the base moves on; stored full content diffs cleanly against anything, at any time.)
- **On refusal, the owner is notified by email — notice plus link only, no content.** The diff (submitted vs. current, derived on demand) is viewed in-app, keeping edit content inside the permission system (resolves R11). **The refusal also shows on screen at save or sync, and each person has a list of their edits awaiting merge.**
- **Side-by-side in-app merge/resolution UI is deferred.** Minimum viable resolution: the in-app diff plus ordinary editing.
- Same model for offline sync conflicts (§18) — one rule across the system.

## 13. PC Status Changes

- Staff with `CharacterApprover` can move Active → Retired. Players can also move Active → Retired themselves. **This overlap is intentional.**
- If Staff retires a player's character:
  - The player **cannot reverse it themselves**.
  - The player **must be notified**.
  - Staff with the same tag **can reverse it** (general "mistakes are reversible" principle applies).
- **Retired → Active is possible but expected to be rare** — its most common use is undoing a mistaken retirement. (Staff-retired characters remain staff-only to reverse, per above.)
- Only players can move Speculative → Active (subject to the approval axis, §6), with one exception: check-in staff, with the player present (§6).

## 14. Plots, Encounters, Modules

- **Plots**: long-running threads spanning multiple events.
- **bunnyarchives 1.0 ships with a staff wiki and a player wiki** for free-form pages (§25). Plots, Activities and Documents stay in bunnyarchives.
- **Encounters, Modules, and Tasks are one unified entity** — a scheduled **Activity** with a `kind` ∈ {encounter, module, task}. Encounter/module is **staff vocabulary, not behavior** (the terms are largely synonymous in practice). **Task** is an *operational* job — *cook breakfast*, *breakfast cleanup* — scheduled to a phase and staffed like anything else, but not a piece of play: no plot link, no priority. Shared machinery once: schedule, dashboards, on-deck alerts, comments, summaries, staffing via Cast Groups (§16), item collections (§19), space occupancy. What actually differs at runtime is **the Space an activity runs in** (exclusive vs. shared — §16) and **its own prep time** (10 minutes for one, an hour for another). **Every activity lists what Items and what Inventory it needs** (§19 collections), **counted for one showing (Run)**; inventory needs feed the contention flag (§19).
- **Plot linkage is optional for both kinds.** Activities almost always belong to a plot, but need not. (§17 continuity sees only plot-linked activities — an unlinked one is invisible there by construction.)
- **An Activity may run multiple times within an event** — definition vs. **Run**, the Document/Issuance shape. Typical intent: every player goes on a module at least once; twice is fine if numbers break that way; three times has in-fiction consequences.
  - **Run participation is not tracked by the system — honor system, tracked by players.** If three players miss a module everyone was meant to do, staff handle it through other mechanisms ("note it in your PEL"). Deliberate non-feature.
  - **Each Run has its own phase, start time (T=0), space and status** (§16). It can also have its own cast; otherwise it uses the Activity's.
  - **The Activity keeps what its Runs share**: priority, alert offsets, comments and closeout (§24).
  - **An Activity shown once has one Run**, and staff never need to see the word.
- **Space** (resolved, with §16): a named place where activities run. **Each Space is exclusive or shared.** Exclusive: one run at a time (the Garage). **Shared spaces carry a capacity** — the normal number of parallel runs (the main hall fits three). **Overlap beyond exclusivity or capacity is flagged, never blocked**: many-small-things-all-at-once is sometimes the design (chaos as a feature).
- **Encounters** (kind): scoped to **exactly one event**, though it may have several Runs there — the same underlying plot thread can produce a separate encounter (with its own priority) at each event. E.g., a P3 encounter at Event 1 generates strong player interest, so the "next chapter" encounter in the same plot is scored P1 at Event 2.
  - Priority: P1 (must run) / P2 (should run) / P3 (nice if it runs) / P4 (fine if it doesn't).
  - Scheduled via specific time or general label ("morning," "afternoon," "anytime").
  - Status is described in §16. **Delayed** means rescheduled within the *same* event. **Deferred** means not run this event, and intended for a future one, likely but not necessarily the next.
  - **Deferred encounters seed the next event's encounter list**, under a section marked "Deferred from last event." The copy keeps the text, priority, needs and Cast Groups, but not the people, times or comments. If the next event doesn't exist yet, the copy waits until it does. An Activity with a Run that finished is not carried forward.
  - Reports: "encounters that ran," "...that ran delayed," "...that were deferred."
- **Modules** (kind): typically run in designated named spaces; may need multiple staff and one or more briefing handouts; have expected duration, **prep time**, setup/strike assignments and timing (scheduled start is T=0 — §16). **Modules share the encounter lifecycle** (§16), including seeding the next event's list.
  - Can be **recurring within a single event** (multiple showings same day) — not recurring across events.
- **Comments** (encounters & modules):
  - **Append-only audit trail** is the default mechanism.
  - A separate **"working knowledge" section is freely editable** (not audit-trailed) for living/collaborative notes.
- All activities have a short summary field for use in reports.

## 15. Access Control (Cross-Cutting)

**Four access-relevant mechanisms exist, and only one is tags.** (1) **Status** — lifecycle states carry visibility (Draft is owner-only by default; Issued is player-visible; §23). (2) **Ownership** — some rules key on the owner relationship (Awaiting Merge records §12, NPCs §6). (3) **Tags** — the grant machinery below. (4) **Filters** — orthogonal to all of the above (deleted-content visibility, §5). Do not "simplify" one into another; the separation is deliberate.

- **Every kind of record has default permissions**, listed under [Default Access](#default-access). A campaign can change them for a whole kind of record.
- **Two sets of fields have their own rules**: medical fields (§5) and the sections of a post-event letter (§10). Setting permissions on any other single field, or on one record, is a later phase.
- **Tags are the access primitive.** Tags are deliberately low-level, purpose-scoped groups (Community Fund Managers exists solely for the community fund). Tags are **self-naming** (e.g., `RegistrationApprover`, `StaffFreeReg`) and **may not be strictly hierarchical** (no implied nesting/inheritance).
- **The `Staff` tag marks a person as staff**, and gives them the default access listed for staff under [Default Access](#default-access). Where this document says *staff-only*, *staff-visible* or *all staff*, it means holders of `Staff`. It never counts in the AND rule below, so it can't reduce what another tag allows. Actions with their own tag in the registry need that tag, not just `Staff`.
- **Roles are adopted, as live objects**: a Role is a named set of tags. Granting a Role grants the set; **editing a Role changes every holder's effective tags** — this is what keeps "Director" meaningful as the org evolves. People may hold loose tags alongside Roles. **Roles do not nest.** **Creating or editing a Role needs `TagAdmin`, and a Role can never include root.**
- **Each tag in the registry gates its own action, and is relevant to that action only.** So `DocumentIssuer` and `DocumentDeleter` don't affect each other, and one person can hold both.
- **An action can require several tags.** The person must hold every one, and the registry lists them.
- **Effective permission is the AND (intersection) of all relevant tags' permissions — a DENY anywhere results in DENY.** Consequence: holding an R-only tag alongside a CRUD tag leaves the person with R only; the R tag's missing grants deny C/U/D.
  - **The AND rule applies where a campaign's own permission settings name more than one tag on the same content.** With the settings that ship, it never takes effect. It matters only when a campaign names several tags itself, for example on the sections of a post-event letter, and the access-change warning below is the only guard against a mistake there.
  - **No grant means no access.** If no tag the person holds allows an action, and no status or ownership rule does either, it is denied.
  - Guardrail against losing access by holding two tags: **mutually exclusive tag groups** — a person may hold at most one tag from such a group. A Role edit that would break this for any holder is refused.
  - **AND is retained deliberately**, with three mitigations:
    1. **Access-change warning**: before any change to a person's tags, a Role, or permission settings is saved, the system shows who is affected and what access each person gains or loses. **Losses are highlighted**, because granting a tag can *reduce* access, and removing one can *widen* it.
    2. **Permission explainability**: any page can answer "what permissions are relevant here?" — a per-tag contribution breakdown (e.g. *Tag A grants CRU, Tag B grants R; intersection R, which is why you can't create*).
    3. **The Forbidden page explains itself**: on direct navigation to a page without R access, the person's held tags are listed. **If and only if the denial is a conflict** — some held tag would have granted R but another relevant tag denies it — **the in-conflict tags are called out**, highlighted; the person's remaining, irrelevant tags are listed separately, unhighlighted. (Self-inspection only: a person sees their own tags, never anyone else's.)
- **One tag controls permission for exactly one thing — no re-use.**
- **Granting and revoking tags is gated by a single `TagAdmin` tag** (all non-root tags). It also covers permission settings, since its holder could reach the same result by granting tags. **The root tag is grantable only from root mode.** Per-tag granter lists are a future refinement (deferred). TagAdmin is knowingly the second-most-powerful tag — its holder can self-grant anything but root; the audit trail is the check.
- **Root tag**: exactly one tag has CRUD on everything. This is distinct from what Directors hold: Directors (the highest-ranking people) hold a Role made of specific tags (§11). If they also hold root, they must deliberately **switch personas into the root tag, sudo-style**, for anything beyond that.

### Tag Registry

One row per tag. Every future "gated by its own tag" statement in this document must add a row. The names are final.

| Tag | Gates | Ref |
|---|---|---|
| root | Everything (sudo-style mode switch) | §15 |
| `RootLogReader` | Reading the root action log | §15 |
| `Staff` | Nothing by itself; marks the person as staff | §15 |
| `TagAdmin` | Granting/revoking all non-root tags; creating and editing Roles; permission settings | §15 |
| `AuditReader` | Reading the audit trail. Medical values in it also need the medical tag | §15 |
| `PolicyAdmin` | Changing all policy values | §22 |
| `OpsAdmin` | Editing the OpsParameters table | §22 |
| `EmailReader` | Reading whole emails, except links that let someone in | §15 |
| `DeletedContentReader` | Revealing deleted content (per-page toggle) | §5 |
| `AccountManager` | Creating accounts for other people; setting temporary passwords (for a holder of root or `TagAdmin`, only root can) | §15 |
| `AccountDeleter` | Deleting another person's account | §5 |
| `AccountRestorer` | Restoring a deleted account, before or after the purge | §5 |
| `WaiverReader` | Reading and accepting waivers; confirming and clearing the minor mark; recording guardian consent | §5 |
| `DocumentDeleter` | Deleting Documents | §4 |
| `CatalogEditor` | Skill Catalog editing (incl. categories) | §6 |
| `CustomSkillCreator` | Creating custom skills | §6 |
| `Committer` | Working → Committed transitions, and moving Committed work back to Working. Not for Events | §23 |
| `RegistrationApprover` | Approving new player registrations | §7a |
| `RegistrationManager` | Releasing unpaid spots | §3 |
| `PaymentRecorder` | Recording payments at the door and confirming vouched ones | §8 |
| `StaffFreeReg` | Free staff registration | §3, §11 |
| `CommunityFundManager` | Community fund operations | §3 |
| `RefundRecorder` | Recording refunds, credits and donations for a player | §3 |
| `BanViewer` | Seeing bans (incl. retained PII) and the blocked-IP list | §5, §7 |
| `BanManager` | Setting and lifting bans, and changing the blocked-IP list | §5, §7 |
| `CheckIn` | Marking and unmarking attendance | §9 |
| `PaperFormEntry` | Entering a paper form: creates the account and registration, and types in the medical answers. It doesn't allow reading anyone else's | §11 |
| `DocumentIssuer` | Issuing Documents to characters, and undoing a wrong issue | §4 |
| `CharacterApprover` | Approving PCs; retiring a player's character | §6, §13 |
| `LetterReader` | Reading post-event letters | §10 |
| `ItemCatalogEditor` | Items catalog editing | §19 |
| `InventoryEditor` | Inventory entries, owners, storage designations | §19 |
| `EventCreator` | Creating, editing and publishing Events; deleting one that is still a Draft | §24 |
| `EventCloser` | Closing and reopening an Event | §24 |
| `MedicalReader` | Called *the medical tag* elsewhere in this document. Seeing medical data and emergency contacts (except the severe-allergy flag); taking them offline (with `OfflineCopy`); printing the medical sheet | §5, §18 |
| `KitchenReader` | Seeing dietary needs only, for people at the event. Exists only while meals are turned on (P17) | §21 |
| `WikiPublisher` | Publishing to the player wiki. Any staff member can take a page down | §25 |
| `WikiModerator` | Permanently removing player notes and group pages; resetting wiki names; cancelling group invitations | §25 |
| `OfflineCopy` | Making a personal offline copy | §18 |
| `EventHost` | Handing an event to the main laptop, restoring its backup onto another laptop, handing it back, and taking it back without the laptop. Setting up or restoring a laptop also needs the medical tag. **A top-tier tag** (R17) | §18 |

### Default Roles

**bunnyarchives ships with these Roles**, so a campaign doesn't have to build its own from single tags. Every one of them except Medical and Treasurer also includes `Staff`. Those two can be held by someone who isn't staff, who then doesn't see plots or the staff wiki.

| Role | For | Tags |
|---|---|---|
| **Staff member** | Everyone on staff | `StaffFreeReg`, `OfflineCopy` |
| **Check-in** | Running the door | `CheckIn`, `PaperFormEntry`, `PaymentRecorder`, `WaiverReader`, `DocumentIssuer`, `BanViewer` |
| **Plot** | Writing and approving content | `Committer`, `CharacterApprover`, `CustomSkillCreator`, `DocumentIssuer`, `LetterReader`, `WikiPublisher` |
| **Rules and props** | The skill list, items and inventory | `CatalogEditor`, `ItemCatalogEditor`, `InventoryEditor` |
| **Event lead** | Planning and running an event | `EventCreator`, `EventCloser`, `RegistrationManager`, `Committer`, `EventHost`, `MedicalReader`, `BanViewer` |
| **Medical** | The named medical holders (§5) | `MedicalReader`, `OfflineCopy` |
| **Treasurer** | Money | `PaymentRecorder`, `RefundRecorder`, `RegistrationManager`, `CommunityFundManager` |
| **Community** | New accounts, bans and the player wiki | `RegistrationApprover`, `BanViewer`, `BanManager`, `WikiModerator` |
| **Director** | Running the campaign | Every tag above except `CommunityFundManager`, plus `TagAdmin`, `PolicyAdmin`, `AuditReader`, `AccountManager`, `AccountDeleter`, `AccountRestorer`, `DeletedContentReader`, `DocumentDeleter`, `EmailReader` |

- **A campaign can change them freely**: rename, edit or delete any of them, add its own, or give a person single tags as well. Each default can be put back as it was.
- **They can be held in any combination.** No default Role may reduce what another one allows. If two Roles share a tag, losing one Role leaves the tag in place through the other.
- **A Director can do everything an Event lead can**, including seeing medical data. Donor details stay with fund managers (§3). A Director can add that tag for themselves, and it is logged.
- **Event leads see medical data by default, as Directors do.** The tag isn't tied to one event: a holder can see every player's medical data, all year. The audit log records changes, not views, so nobody can later tell who looked.
- **`KitchenReader` is in no default Role.** It is given to whoever cooks.
- **"Remove all staff access" is one action**, for when someone leaves. It needs `TagAdmin`, and takes away every Role and tag the person holds. Root is the exception: it must be removed from root mode.
- **Updating bunnyarchives never changes a campaign's Roles.** If an update adds a tag, `TagAdmin` holders are shown which Role it is suggested for.
- **Two tags are in no default Role**: `RootLogReader` and `OpsAdmin`. Someone with root can already do both in root mode. The tags are for giving either one to a person who doesn't have root.

### Default Access

Who can do what as shipped. "Staff" means any holder of `Staff`. A Draft can be seen only by its owner, except for Events (§23).

| Record | Reads | Creates | Edits |
|---|---|---|---|
| Plot | Staff | Staff | Staff |
| Activity | Staff | Staff | Staff |
| Character sheet | Its player; Staff | The player (PC); Staff (NPC) | The player (own PC, within the rules of §6); Staff. Retiring a player's character needs `CharacterApprover` |
| Staff notes on a character (§12) | Staff | Staff | Staff |
| Event | Anyone signed in, once published. Staff see Drafts and the capacity | `EventCreator` | `EventCreator` |
| Document | Staff (a Draft: its owner). Players, when it is issued to their character | Staff | Staff, until it is committed |
| Skill | Staff (a Draft: its owner). Players see committed ones, and custom ones only on their own sheet | `CatalogEditor`; `CustomSkillCreator` for custom ones | The same |
| Post-event letter | Its author; `LetterReader` | Someone who attended (§10) | Nobody, once submitted. The author can replace it (§10) |
| Profile | The person. Staff see name, email, phone, the minor mark and whether a valid waiver is on file. Medical data follows §5 | The person; `AccountManager`; `PaperFormEntry` | The person |
| Registration | The player; Staff | The player; `PaperFormEntry` | The player can cancel (§3); `RegistrationManager` |
| Inventory | Staff | `InventoryEditor` | `InventoryEditor` |

### Signing In

- **Holders of root, `TagAdmin` or the medical tag need a second step: a code from an authenticator app.** It needs no internet, so it works on the main event laptop too (§18). Directors hold two of these by default, so every Director uses it.
- **Someone who loses their authenticator app** asks a root holder to reset it, after confirming who they are.
- **Sign-in locks for a while after repeated failures.**

### Passwords

- **A password has at least 12 characters and at most 72.** Weak ones, and ones built from the person's own name or email address, are refused. Existing passwords keep working, longer ones included.
- **A forgotten password is replaced through an emailed link** that works once, for an hour. The code from the authenticator app is still asked for.

### The Email Queue

- **Every email waits in a queue until it is sent**, and staff can see what is waiting: who it is to, what kind it is, and for how long. **Nothing is sent until the sender's address is set** in the server settings.
- **Reading a whole email needs `EmailReader`.** Links for signing in, confirming an address and choosing a password are never shown to anyone.
- **Emails are deleted 30 days after they were sent.** Ones that could not be sent are deleted 30 days after the last try.

### Accounts Set Up by Staff

- **Creating an account for someone else, or setting a temporary password, needs `AccountManager`.** The person must choose a new password when they first sign in with it.
- **Only root can set a temporary password for someone who holds root or `TagAdmin`.** Otherwise this tag could be used to take over a more powerful account.

### Root Mode (resolved)

- **Root bypasses permission evaluation entirely** — it does not participate in the AND-intersection, so a DENY elsewhere cannot override it.
- **Root does not bypass filters.** Deleted-content visibility remains a toggle even in root mode (§5).
- **Explicit mode switch with visible UI change**, so the holder always knows which persona is active. **Switching asks for their password again.** They stay signed in as themselves, so the log shows who used root.
- **In root mode a person can see and do everything**, including reading the root log and changing server settings (§22). A Director who also holds root must switch to do either.
- **Idle timer: root mode reverts to the user's normal permission set after one hour.**
- **All root actions are logged. The root action log is append-only — root can neither modify nor delete it.**
- **People without root can be given a separate tag to read the root log** — e.g., an oversight committee that can review all root actions without being able to take them.
- **The root log holds no value of what only some may read, such as staff notes**: its lines are never deleted and its reading tag may be a player's, so of staff notes it holds neither the text nor a value naming the character, and of a character, its skills or its staff notes no value at all. Of a character it says only which record was made, changed, deleted or restored, never which part, so that an NPC's lines read like a PC's (handing over the NPC of a deleted account is the one exception: it writes a delete, a change and a restore together).
- **A root-mode user can strip another user's root tag.** Mutual demotion is a **known and accepted risk**.

### Audit Trail

- **All-actions logging is a system-wide binary setting, default ON.**
- **Some actions are always logged, whatever that setting says**: root actions; tag, Role and permission changes; policy changes; bans and un-bans; account deletions and restores; a password set for someone else; guardian consent for minors (§5); and who published, took down or removed each wiki page (§25).
- **Retention is configurable (P13): default 3 years, minimum 1 year.** Setting it to forever serves "who made this change" provenance tracing back to campaign start.
- **Volume is a real concern at long retention — compression is required thinking**, since access all the way back to campaign start is desirable.
- **An entry records: actor, timestamp, object, before/after values.** Two exceptions:
  - **Credentials are never logged**, not even as a hash. The entry says only that the password changed.
  - **A PII purge logs the names of the fields removed, not their contents.** Otherwise the purge would save a fresh copy of what it deletes.
- **Reading the audit trail needs `AuditReader`.**
- **Before/after values may contain medical data**, because restorability is worth more than the leak — **accepted**. **Only medical-tag holders see those values in the log**; other readers see that the field changed.
- **The audit trail retains PII past account deletion** (named carve-out, §5).
- **The root-action log never prunes** — it is exempt from the retention setting.
- **No kind of entry is kept for less than the 1-year minimum** (§22).
- **Why root actions are always logged**: protection against a malicious root actor in the moment is a minimal concern; the protection is that their actions are logged and reviewable.

### Root Tag Count & Bootstrap Lock

- **The number of root-tag holders is configurable — both minimum and maximum.**
- **The system enforces a floor of 2 on the minimum**, which **lives in code**, not configuration, and is not overridable. **A configured minimum below 2 is rejected with an explanation** — not silently coerced (§22 validation rule).
  - Example: `max 5, min 3` is honored as written. `max 5, min 1` is rejected: "minimum must be ≥ 2." The bootstrap wizard validates its file the same way.
- **The system refuses to remove the root tag from the second-to-last holder**, and **blocks a root holder from deleting their own account.** **Banning a root holder, or deleting their account, is refused in the same cases**, so neither can be used to get around the minimum.
- **At install there are zero root holders.** Until the configured minimum is reached, a **Bootstrap Lock** is in effect:
  - A large banner appears on **every** page.
  - **Player registration is disabled.**
  - **No player-facing pages are available.**
  - Bootstrap Lock lifts once the configured minimum is met (e.g., at 3 holders under a `min 3` config) **and at least one required waiver is defined (P5)**. The wizard also sets the current rulebook edition (P19).
- **Once Bootstrap Lock lifts, the bootstrap file is ignored**, except for the items listed in §22.

## 16. Reports (Staff)

- Pre-event: registered list; registered-and-unpaid list; door-payment-planned list; **registered players with no Active PC**; **skill-count report**: for each skill, how many Active PCs of registered players have it (e.g., of the 10 characters registered for the next event, how many have Deception?). All report visibility is policy/tag-gated.
- **Printable door list**: everyone registered, whether they have paid, and whether their waiver is on file. It is printed before every event, in case check-in has to run on paper (§20).
- Payments: **vouched card payments not yet confirmed** (§8).
- Encounter reports: all encounters for the event (one per page, **assume PDF output**, multi-page encounters supported); all summaries; summaries filtered by assigned staff member.
- Live-event dashboard: current time, what's running, what's on-deck, who's running what, who's on-deck for what. Plus the **staff-status dashboard** (§11).

### Scheduling, T=0, and On-Deck Alerts (resolved)

- **Prep time and on-deck are separate concepts.** *Prep* is about readying the activity itself — dressing the set, confirming props/treasure are present (item collections, §19). *On-deck* is the period after the activity is ready in which **staff should start getting themselves ready** — eat, makeup, walk over.
- **Every Run has an anchor, T=0** — its scheduled start. *(Terminology: "expected run time" in §14 means duration; T=0 is the start.)* Alerts are defined once on the Activity and worked out from each Run's T=0.
- **On-deck is a list of alerts, not a single window.** Each alert is **(offset relative to T=0, recipients, label)**. Offsets may be **negative or positive** — positive offsets model **multi-phase activities** without splitting them (the satyr who wanders in at T+30 is an alert chain on the same encounter, not a second encounter).
- **Recipients default to the staff assigned to the activity; an alert may target a subset** — the farmer NPC, the marauder NPCs, and the satyr each carry their own chain on one activity.
- **A global default alert list is a policy (P15); every activity may override it, and overriding must be easy.** Example defaults: *T-40 reminder; T-20 head to the module building.* A high-makeup module might instead carry *T-60 eat something; T-40 makeup; T-20 head over.*
- **Worked example** (one encounter, T=0 = farmer walks in): Farmer — T-40 eat, T-20 makeup, T=0 head out. Marauders arrive at the farm T+10 — T-35 eat, T-15 makeup, T+5 head out. Players head out T+20. Satyr appears T+30 — T-35 eat, T-15 makeup (long), T+20 head out.
- **Rescheduling is changing a Run's T=0, and it must be trivial**: "it's 1pm, Bob and Alice are busy — let's say 3pm"; later, "delays — make it 3:30." **All alerts recompute automatically** because they're relative.
- **Rescheduling flags conflicts, never blocks**: staff double-booking (John is in this *and* the next thing) and space over-booking (§14) surface as flags. Staff deal with it on the fly, typically by attaching a note via the activity's comments ("John will be late"). For an Activity shown several times, a comment can name the Run it is about. **Scheduling is advisory by design — exact detail is not needed because scheduling is too fluid.**
- **Alert delivery is the dashboard, period** (live-event and staff-status dashboards, offline-capable §18). An alert is a computed state staff look at, not a message sent. **A notification seam — most likely to a Discord server — is parked, and is among the highest-priority parked items** (deferred list).

### Cast Groups & Assignment

- **An Activity is staffed through Cast Groups**: each group has a **name, a size, and its own alert chain**. Important parts are 1-person groups (*Farmer*, *Satyr*, *Marauder Captain* — staff are picky about who plays these); interchangeable parts are N-person groups (*Marauders ×3* — probably anyone). Selectivity is a human judgment, not a mechanism.
- **Assignment is person → Cast Group within an Activity**, never person → activity directly. Re-casting a group carries its alert chain to the new person automatically. **An assignment covers every Run unless staff choose a different cast for one of them.**
- **Assignment changes generate notification events** (delivered via the dashboard for now; the parked seam later):
  - Unassigned: *"You are no longer assigned to the Marauders group in Encounter XYZ."*
  - Assigned: *"You are assigned to the Marauders group in Encounter XYZ, running in phase ⟨phase⟩; your on-deck time is [unknown | expected to start at 3:20pm]."* On-deck time = T=0 plus the group's earliest alert offset; **unknown when T=0 is not yet pinned.** Someone cast in several Runs gets one message that lists each Run's phase and time.
- **Phases as coarse scheduling**: **every Run is scheduled to at least a phase (P16); T=0 is optional until staff pin it** (alerts need T=0; the phase alone yields "unknown"). Because phases carry time ranges, **a pinned T=0 outside its planned phase is flagged, not blocked** — that's the *delayed* signal. A phase may hold several parallel encounters *and* a task — *post-breakfast* is breakfast cleanup plus three encounters launching in different spaces.

### Runtime States, Planned vs. Actual

- **The system captures both what was planned and when things actually happened.** Planned: phase, and optionally a planned T=0. Actual: the time of each status change below. **Rescheduling changes the current T=0 and keeps the original one**, so a delay stays visible. Looking back, "XYZ was planned for *morning* but was Called at 1:10pm" is visible — clearly very delayed.
- **Each Run has one status.** All are past-tense events, and each records when it happened:

  | Status | Shown on the dashboard as | Meaning |
  |---|---|---|
  | **Scheduled** | Scheduled | Planned, nothing has happened yet |
  | **Called** | On Deck | Staff have been told to get ready |
  | **Started** | Running | It is under way |
  | **Finished** | Finished | It is over |
  | **Deferred** | Deferred | Not run this event. Reached from Scheduled or Called |

  - **Only the status is stored.** "On Deck" and "Running" are display labels, so the two can never disagree.
  - **A status set by mistake can be put back**, and its time corrected.
- **"Delayed" is worked out** from planned and actual times, never set by hand.
- **An Activity's report category (§14) comes from its Runs**: *ran* if at least one Run Finished, *ran delayed* if any of those was delayed, and *deferred* if every Run was Deferred. **When the Event is closed, a Run still Scheduled or Called counts as Deferred.**
- **Dashboard emphasis**: **delayed activities must be very obvious; Deferred ones subtle.** Delay is a live problem staff need to see; deferral is a decision already made.
- **Pinning T=0 happens from the dashboard and must be trivial**: "Oh right, we need to run XYZ, and we're ready — shift it from Scheduled to Called." **Default: set T=0 such that the earliest alert in the activity's chains fires now** — shift at 2:50pm with earliest offset T-20 → T=0 = 3:10pm, entry updated. **Two overrides**, offered at the moment of the shift:
  - *No — set the earliest on-deck alert to start at ⟨time⟩* (T=0 derived from it).
  - *No — set T=0 to ⟨time⟩* directly.

  - **Schedule phases** are configurable by policy (P16). Corrected default list: **setup, pre-breakfast, breakfast, post-breakfast, morning, pre-lunch, lunch, post-lunch, afternoon, pre-dinner, dinner, post-dinner, evening, late night, game off, anytime, strike.** **Each phase carries a time range, set in global config (P16), and the phases tile the entire event** — all time is accounted for (e.g. *late night* 10pm–midnight, *game off* midnight–7am, *pre-breakfast* 7–9am, *breakfast* 9–10am, …). Gaps or overlaps in the configured ranges are rejected with an explanation (§22). *Anytime* is the one non-tiling phase — a wildcard meaning "fit it in somewhere today." In multi-day events every phase except *setup* and *strike* takes a Day prefix (*Sat morning* ≠ *Sun morning*). **One list serves every event**: a phase that an event doesn't need is left empty. **Runs are scheduled to phases** — the former "slot" concept is merged here.
- Live queries: "my assigned encounters," "current schedule," "my scheduled encounters," "all P#-remaining encounters," "my assigned encounters with no comments yet."
  - **These queries should also be available before the event** (not just live during it) — e.g., a staff member checking "what am I assigned to?" while still prepping.
- **Overscheduling / double-booking detection**: e.g., John is scheduled 10–11, Becky is scheduled 11–12, and John+Becky are scheduled together 10:30–11:30 — all three overlapping entries should be surfaced together as the conflicting set, not just the pair that directly overlaps.
  - **Space over-booking is flagged too** — not just people. The rule keys off the Space (§14): any overlap in an **exclusive** space, or more parallel runs than a **shared** space's capacity. Flag only, never block — parallel groups in the main hall are by design.
  - **Clashes are checked between Runs**, including two Runs of the same Activity that share a cast.
  - **Until T=0 is set, a clash is flagged only when it can't be avoided**: a person's Runs in one phase are too long to fit in it, or an exclusive space has more Runs than fit. It is labelled *possible*. Otherwise nearly every Run would carry a warning, and staff would stop reading them. A Run in the *anytime* phase isn't checked until it has a T=0.
- Post-event: PEL reading, gated per the configurable tier policy (§10).

## 17. Cross-Event Plot Continuity

- Staff working on **any** event of a plot should easily see **all prior events'** encounters for that plot + associated player/staff PEL responses, to inform planning.
- **Staff can move/route PEL info onto plots**; such moves carry applied-by metadata. (This is the manual mechanism the deferred LLM assistance would feed suggestions into.)

## 18. Offline Support

Events are expected to have internet; one with none is very unusual. The main event laptop is there for when the internet fails, or was never there. **Local wifi is assumed**, from the campaign's own router. There is no spare. If the router fails, the door uses the main laptop's own screen, and paper.

Offline work has two parts: one **main event laptop** that everyone on the wifi uses, and **personal offline copies** for staff who are out of range.

### Main Event Laptop

- **The main laptop runs its own copy of bunnyarchives.** Staff open it in a browser over the local wifi, from a laptop, tablet or phone. No internet is needed.
- **Staff sign in as themselves, with their normal permissions.** The laptop holds sign-in details only for staff and for anyone else who holds a tag, such as a medic who isn't staff. Other players can't sign in to it.
- **The connection is encrypted, and browsers show no security warning.** Staff are told never to continue past one, because a warning could mean a fake copy of the sign-in page.
- **It covers everything staff need on site**: check-in (§9); the live-event and staff-status dashboards (§11, §16); reading, printing and editing plots and activities; comments and closeouts (§24); medical lookup for tag holders (§5); and the **full historical plot archive**, since staff may be asked about anything at any time.
- **It carries a copy of the staff wiki as plain files**, exported every night (§25).
- **New registrations are the exception**: they need the online site, or paper (§11).
- **Emails wait until the next sync**, because the laptop may have no internet. Staff with `AccountManager` can set a temporary password in person (§15).
- **Setting up the main laptop needs the medical tag as well as `EventHost`**, because it holds medical data.
- **The main laptop is trusted (R17).** The online site believes what it sends.
- **In 1.0 the main laptop and its replacement are Macs** with the current version of Python.

### Handing an Event Over and Back

- **Handing over is the event lead's choice for each event.** An event that is not handed over runs from the online site, and on paper if the internet fails.
- **Hand-over is refused unless the laptop is saving backups to a USB stick.** It saves an encrypted copy of everything every few minutes.
- **From hand-over until hand-back, the main laptop owns the event.** That means check-in, staff status, and everything belonging to the event's Activities and Runs: schedule, statuses, text, cast, notes, comments, closeouts and where inventory was last seen. **Online these are read-only**, under a banner such as "Run from the main laptop since Friday 6pm".
- **Handing the event back** makes the online site live again. The hand-back screen lists the personal copies that have not synced yet. **The Event Closeout is committed online, after hand-back** (§24).

### If the Main Laptop Fails or Is Lost

- **The backup on the stick can be restored onto any other Mac that has Python**, which then takes over. The stick carries bunnyarchives itself, so this needs no internet. This needs the same tags as setting up the main laptop.
- **Someone with `EventHost` can take the event back online without the laptop.** A loud warning says that anything the laptop hasn't synced will be missing.
- **If the old laptop turns up later, it is no longer in charge.** Changes it still holds go on the list of refused changes below, so staff can approve them.

### Changing People's Access on Site

- **Staff can give or remove a person's Roles and tags on the main laptop, and create staff accounts there**, if they can do so online. The change takes effect on site at once, and online at the next sync. **A ban made on site doesn't work online until then either.**
- **What a Role contains, permission settings and policies are changed online only.**
- **A password set or changed on the laptop works only there**, and is dropped at hand-back. Online passwords come down at each sync. Nothing about passwords is ever sent up.
- **An account created on the laptop is provisional.** At sync, its tags and work move to the online account with the same email. If there is none, one is created, and the person is emailed to choose a password.

### Syncing

- **The laptop syncs by itself whenever it can reach the internet.** Each sync sends up everything staff have done and brings down new registrations and other online changes. Nobody else on the wifi has to sync. If a sync is interrupted, running it again is safe and records nothing twice.
- **Conflicts follow §12.** Every change stays in the name of the person who made it, so a refused edit goes to its author, not to whoever ran the sync.
- **Permissions are checked again at sync.** If someone's permission had already been removed when they made a change, the change is not applied. **It goes on a list of refused changes, and someone who may make that change can approve the list in one step.** Tag and Role changes sync first, so work done with a tag granted that day is kept.
- **If a person's Role or single tag was given in one place and removed in the other, the sync shows the conflict and asks which to keep. The default is removal.** It shows who made each change and when. Only someone who can grant that Role or tag may choose. Until they do, it stays removed and the rest of the sync carries on. This is an exception to "most recent wins" (§12), so a sync can never quietly give access back.
  - The rule compares whole Roles and single tags given directly. It never takes one tag out of a Role.
- **If two removals together would leave too few root holders (P14), neither is applied until a root holder chooses.**

### Personal Offline Copies

- **There are two kinds.** Holders of the medical tag get a **full copy**: bunnyarchives installed on their own Mac. Everyone else gets a **light copy**: one locked file that opens in a browser. The light copy has no medical details except the severe-allergy flags, and no email addresses or phone numbers.
- **"Download all info for upcoming event"** makes a copy on a laptop for use out of wifi range. It is read-only except for two things: **comments on activities** (§14) and **Activity Closeout writeups** (§24). Check-in, the schedule and statuses change only on the main laptop.
- **New comments and writeups go to the main laptop when the person is back on the wifi**, or straight to the online site if the event has been handed back.
- **Each copy belongs to one person** and opens with their own passphrase. Everything done in it is recorded as theirs.
- **The copy holds only what that person could see when it was made** (R12). Medical data follows the rule in §5. The staff wiki is not included; it is on the main laptop only.
- **A freshness indicator** shows when the copy was made (e.g. "data from Friday 6:00 PM") and marks the schedule and statuses as possibly out of date.
- **1.0 supports personal copies on laptops only.** Phones and tablets use the main laptop or the online site.

### Protecting Data on Laptops

- **Every copy is encrypted**: the main laptop, the backup stick and personal copies. The stick is wiped after hand-back.
- **Medical data and contact details (§5) are removed from the main laptop and every full copy a set time after the event (P24).** This needs no internet; if the laptop is off, it happens the next time the copy is opened. **Work that has not synced is never removed**, and the person is told it is waiting. Sign-in details stay until that work has synced, so nobody is locked out of it.
- **A light copy can't delete anything from itself.** After the same date it refuses to open, and the severe-allergy flags stay inside it, locked, until its owner deletes the file (R19).
- **The dashboard can be locked.** A Lock button, or a period with no activity (P25), returns the screen to the dashboard, which keeps updating. Doing anything else needs a personal sign-in.
- **The lock protects only bunnyarchives, not the rest of the computer.** The main laptop should therefore show the dashboard from a restricted computer account, not a Director's own.

### Test Before Building

None of this has been proven. How it will be built and tested is in the [site and laptop design](../superpowers/specs/2026-12-27-site-and-laptop-design.md).

1. **Before any laptop code is written:** iPhones reach the main laptop over the wifi with no security warning, and stay connected although the wifi has no internet.
2. **As the first pieces of build step 2, before the rest of it:** one full cycle works (hand over, a few check-ins, a sync, and hand back), and an event is restored from the backup stick onto another Mac.
3. **When Windows and Android are added:** the same tests again on those.

Later phase: syncing personal copies directly with each other, with no main laptop.

## 19. Items Catalog, Collections & Inventory

**Two distinct things live here.** An **Item** is an *in-game* thing — a printable tag/card (*Rogue2HotTip*), a definition you print as many of as you need; nothing is stocked or decremented. **Inventory** is *out-of-game* physical stuff — lanterns, wigs, tote bins — with real quantities in real places.

### Items

- A catalog of items (props/game items) exists as a first-class concept. **Items are definitions, not stock.**
- **Items follow the catalog pattern wholesale (§6, §23)**: identity-bearing (rename propagates; collisions rejected), soft-delete-as-filter (a deleted item vanishes from every collection and restores on undelete), the §23 lifecycle with **Committed as terminal** (items never reach Issued — physical handover is the check-in flag, §9), and a dedicated **`ItemCatalogEditor`** tag.
- **Item print format is a policy vocabulary (P22)** — physical shape, eight formats seeded from card to page; print layout defaults per format and is overridable per item (three-layer pattern, §15).
- **Class and tier are first-class attributes on items — and always optional.** Every item may sit in one giant untyped bucket; class/tier exist for those who want them, and are distinct from print format.
- **Every Item has a unique, player-friendly code** — human-readable, e.g. a Tier 2 Rogue item called "Hot Tip" → `Rogue2HotTip`. This is what gets printed. Its ID is a GUID, like everything else's.
- **Printing support**:
  - One-off printing of a single item.
  - Batch printing driven by a **spreadsheet**: one row per item, with its code and how many to print. Other file formats are a later phase.
  - **Layout varies by item**: items may print at different sizes/densities per sheet — e.g., some items 2-across × 5-up on 8.5x11, others 1-across × 6-up. Layout is a per-item (or per-item-type) property, not a single fixed template.
- **Metadata**: each item has an associated **metadata dict field**, starting **empty** by default (no required/predefined keys) — open-ended, to be populated as needs emerge.

### Collections

- **A Collection is an identity-bearing object whose entries are (Item, count), (Inventory entry, count), or (Collection, multiplier).** Nesting is allowed; **cycles are rejected** (§22 validation). An item may appear in any number of collections.
- **Attaching a named collection is a live reference** (the Roles ruling): edit *Standard Bandit Kit* and every attachment follows. Local extras are simply additional entries on the attaching collection — *Bandit Kit ×1 plus 2 extra torches*.
- **Attachment surface**: **Person** (player-level check-in items), **Character** (see below), **Activity** (what's needed — items *and* inventory — feeding prep, §14/§16), and **Cast Group** with a **per-member multiplier** (*each of 3 Marauders needs sword + tabard* → collection × group size, computed).
- **Skills grant items**: a collection attached to a catalog skill (§6) — *having Tier 2 Rogue means you receive these each event* — is **derived onto the character sheet**; a character-level collection holds one-off extras. The check-in gather list is therefore computable from skills plus extras.

### Inventory

- **An Inventory entry is a kind of physical thing with a quantity**, e.g. *small red lantern ×12*. It carries **two location fields**:
  - **Lives at** — the storage designation where it belongs between events (below).
  - **Last seen at / most likely at** — where the units actually are, **tracked as a distribution over locations**: *3 at Garage, 6 in main hall, 3 at staff center*. Twelve lanterns may have up to twelve last-seen designations. **Use updates it automatically**: when an activity that needs 8 lanterns runs in the Garage, 8 units' last-seen becomes *Garage*. **Units already there are counted first, then units at the storage location, then units from wherever has the most.** Manual correction is always available.
- **Every Inventory entry has an Owner** — a person, or a **communal designation** (*Staff*). **Communal designations are a policy-managed list (P23)**, seeded with *Staff*. Seams toward first-class communal owners (teams with their own permissions) are welcome **only if they add no complexity**; if they don't survive, that's fine.
- **Storage designations are label-like** (§23): a picklist that is **easy to add to and modify**; identity-bearing; **soft-deleted**, never hard-deleted. **Moving an entry between designations must be trivial** — add *small blue tote bins*, then move a lantern from *blue tote bins* to it.
- **Storage designations are scoped under their Owner.** *Blue tote bin* under Owner=Steve and *blue tote bin* under Owner=Staff are **distinct UUIDs** that happen to share a string.
- **Activities list both Items needed and Inventory needed** (via collections). **Inventory contention across overlapping activities is flagged, never blocked** (§16 advisory principle): *encounter XYZ, delayed until now, needs 8 lanterns; PQR starts in 30 minutes and also needs 8; only 12 exist* → flag.
  - **Contention window**: each Run holds the activity's inventory from **the start of prep (T=0 − prep time) through T=0 + expected duration.** Overlapping windows whose summed needs exceed the total quantity are flagged. Runs of the same Activity one after another reuse the same units, so the second Run's prep time doesn't count against the first.
- **Quantity adjustments carry a reason — Broken, Consumed, or Other/Correction.** During an event they are **proposed through Closeouts (§24) and applied only on the Event Closeout's commit** — nothing decrements from staff answers directly. Outside closeouts they are ordinary audited edits (*12 → 11*, before/after logged, §15).
- **Post-event report: broken and consumed**, per event, produced from the committed Event Closeout (§24): *"1 small red lantern was broken"*, *"12 white 6" taper candles were used"*, with any reconciliation flags.
- **In-game Items are not tracked at closeout** — definitions only, never stock.
- **Inventory editing is gated by a dedicated `InventoryEditor`** tag.

## 20. Uptime, Backups & Cost

Bunnyarchives must run on what a small volunteer team can afford and look after.

### Who Runs It

- **One technical volunteer and a stand-in.** Anything that needs more skill than that is a reason to simplify.
- **Both can reach everything needed to run or rebuild the site**: the hosting account, the backups, the written instructions, and the keys and passwords.
- **Both are told automatically** when the site goes down or a backup fails.
- **Every account that runs the site needs a second sign-in step.** This covers hosting, the web address, email sending and the payment company. It applies to everyone who can sign in to one, Director or not.

### Opening the Site

- **The site opens to real players only when the main event laptop works (§18) and a restore from backup has been tested.** Until then it holds made-up data only.
- **It opens at least four weeks before the first event that uses it.** The weeks before an event are the busiest, with staff writing and players reading.

### Uptime

- **The site is up all year**, except for planned maintenance. Maintenance is announced, and never falls in the three days before an event or during one.
- **After an unexpected failure, it is back by the end of the next day.** Nobody has to be on call for most of the year.
- **In the three days before an event, the volunteer or the stand-in is reachable**, because hand-over (§18) and printing happen then. One of them checks that the site is healthy before the hand-over.
- **An event that has been handed over carries on without the site** (§18). Walk-ons use the paper form (§11).
- **An event that has not been handed over runs on paper** if the site or the internet fails. The door list (§16) and the medical sheet (§5) are therefore printed before every event.
- **If the hosting company itself has a major outage, wait first.** Move the site to the backup region only if the outage looks likely to last past the end of the next day, or if an event is within three days. Moving can lose up to an hour of work.

### Backups & Restoring

- **At most one hour of work can be lost.** Backups run every hour and store only what changed, with a full copy once a day.
- **They cover everything needed to rebuild the site**: the database, uploaded files such as signed waivers, the server's settings, and both wikis (§25).
- **Backups are kept for 30 days, then deleted.** Nobody can change or delete one before then, so a mistake or a break-in can't destroy them.
- **There is an exception: a copy of the backups as they were at an earlier time**, made on purpose to go back past damage. It can't be removed for 30 days after it is made, so what it holds, erased personal data included, can stay for about 60 days (§5).
- **They are encrypted and stored in a different region from the server.** The same hosting account may hold both (R16).
- **Keys and passwords are kept apart from the backups and from the server.** Without them a backup can't be opened.
- **Rebuilding the site follows written steps and a setup script.** Anything that needs approval in advance, such as sending email from the backup region, is arranged beforehand.
- **The stand-in practises a full restore once a year**, in the backup region, using only the written steps. The first practice happens before the site opens.
- **After any restore, removals are repeated before the site reopens** (§5). The main event laptop also sends its changes again, in case some were lost. Syncing twice is safe (§18).

### Size & Cost

- **The target is about $50 a month, and the limit is $100.** Staying near the target is a priority. Card fees are separate, because they come out of each payment.
- **The campaign pays**, not a volunteer's own card. **At least two people have access to the hosting account.**
- **One small server, always on, runs everything.** The database is on it too.
- **Before the site opens, it is tested with 100 people reading and saving at once.** That number is an estimate of the busiest moment. If the server is too slow, use a bigger one, within the limit. Adding extra servers at busy times is not needed.

### When Payments or Email Are Down

- **Payments:** people can still register. They are marked unpaid, and pay when the payment company is back. At the door, staff take another kind of payment or check the person in as unpaid.
- **Email:** nothing else stops working. Messages wait and are sent later, and staff can see which ones are waiting. Someone who has forgotten their password can be given a temporary one in person (§15).

### Not Tracked: Who Is on Site

- **Who is physically present right now is deliberately out of scope**, as are departures and presence on each day. Attendance is recorded for the event only (§9). This is the emergency-roster question (fire marshal, missing person); revisit it only if a safety review asks for it.

## 21. Meals

- **Feature flag: meals are optionally off**; the feature starts disabled.
- **Offered to both players and staff.** Options: **omnivore, vegetarian, vegan**.
- **Dietary needs** (field name: *dietary needs*, not *food allergies*): common ones (e.g. dairy, gluten) are easy to note; **custom entries via free text** (e.g. kosher). A severe food allergy carries the severe-allergy flag (§5), and meal lists show it.
- **§21 reads dietary data from the §5 profile and asks the person to confirm or update it**, as registration does (§5) — it does not collect an independent copy.
- **Prices may vary across options.**
- **Multi-day events**: there may be **one price covering all meals of the event, with individual days broken out** (i.e., per-day purchase is possible).
- **Payment is collected before the event**, like registration (§3). **Usually bundled with registration into a single charge**, but **adding a meal plan later, as a separate charge, is allowed.**

## 22. Policy

### Model

- A **Policy** is a named campaign setting with: **name, type, default (the default lives in code), scope, current value**.
- **Policies are values. Permissions (§15) are who-can-do-what.** They are separate concepts and **permanently separate machinery** — Permissions do not reuse the policy model (resolved).
- **Feature flags are boolean policies** in the same registry (e.g. meals §21) — no second mechanism.
- Post-bootstrap, policy values live **in the DB only** (§15 bootstrap transition).

### Authority

- **A single `PolicyAdmin` tag changes all policy values.** No per-policy authority exceptions. The earlier "balance visibility settable only by Directors" is superseded — Directors are simply expected holders of `PolicyAdmin`.

### Scope

- Legal scopes (complete for now; may be revisited): **global**; **per-role default**; **global with per-object override**.

### Timing & Retroactivity

- **Changes take effect immediately and govern future evaluations only.** Millisecond-level race conditions are explicitly not a concern.
- **General rule: current state is always evaluated against current policy; completed historical facts are never re-processed.** Skill caps and season passes are *not* exceptions under this formulation — a pass's remaining validity is current state, evaluated at each future registration; past attendance is never clawed back.
- **Declared exception: the speculative PC cap gates creation only** — existing over-cap state is never flagged (§6).
- **No grandfathering, anywhere.** This avoids memory-of-purchase-time-terms and exception handling. Consequence accepted as **R10**.

### Validation

- **Invalid values are rejected with an explanation — never silently coerced.** (This supersedes the earlier root min/max coercion behavior; see §15.)

### Policy vs. Ops vs. Secrets

- **`OpsParameters` (DB table)**: non-secret infrastructure settings — the name and address emails come from, payment-processor webhook URLs, merchant IDs, and the like. **Edited via a separate ops tag, not `PolicyAdmin`** (one-tag-one-thing, §15).
- **Secret layer** (AWS Secrets Manager or equivalent — security-first posture for all credential info): payment API keys, every credential. (Email needs none: the server sends it as itself.) Never in the DB, never in policy.
- **Must live in file/env forever** — permanent, enumerated exceptions to "the bootstrap file is ignored once Bootstrap Lock lifts" (§15):
  1. The **DB connection string** (cannot live in the DB it points to).
  2. **Bootstrap credentials for the secret layer itself.**
  3. **Two credentials in each wiki's settings files** (§25): one for signing in through bunnyarchives and one for looking up email addresses. DokuWiki can't read them from the secret layer.
  - Additions to this list must be enumerated here as discovered.

### Audit

- Policy changes are always recorded in the audit trail, even when general logging is off, and are kept as long as other entries (§15).

### Policy Registry

One row per policy. Every future "configurable" or "policy-driven" statement in this document must add a row.

| # | Policy | Type | Default | Scope | Notes |
|---|---|---|---|---|---|
| P1 | Event frequency | number/year | 4 | Global | §2 |
| P2 | Season pass duration | event count *or* end date | 4 events | Global | No grandfathering (R10). §3 |
| P3 | Community Fund approval mode | enum: managers-approve / self-select | managers-approve | Global | §3 |
| P4 | Fund balance visibility | enum: everyone / staff only / managers only | managers only | Global | §3 |
| P5 | Required waivers | list | empty; **bootstrap wizard requires ≥1 waiver before Bootstrap Lock lifts** | Global | Checked at each registration (current-state rule). §5, §15 |
| P6 | Skill cap | number | 2 | Global | Current-state evaluation (§6) |
| P7 | Character-print extra fields | list | name, character, event date, skills | Global | §6 |
| P8 | Speculative PC cap | number | 3 | Global (kind = PC only) | NPCs uncapped. Declared exception: creation-gating only. §6 |
| P9 | Registration approval required | boolean | off | Global | §7a |
| P10 | Staff status value set | list | 8 named states | Global | §11 |
| P11 | Working-knowledge section headings | list | as listed | Global | §12 |
| P12 | Audit logging enabled | boolean | on | Global | Some actions are always logged. §15 |
| P13 | Audit retention | duration | 3 years | Global | Minimum 1 year. Root log exempt. §15 |
| P14 | Root tag count min/max | numbers | min 2 / max 4 | Global | Floor of 2 in code; invalid values rejected loudly. §15 |
| P15 | Default on-deck alert list | list of (offset, label) | T-40 "reminder — eat something"; T-20 "head to the module building" | Global + per-activity override | Offsets relative to T=0; recipients default to all assigned. §16 |
| P16 | Schedule phases | list of (name, time range) | setup, pre-breakfast, breakfast, post-breakfast, morning, pre-lunch, lunch, post-lunch, afternoon, pre-dinner, dinner, post-dinner, evening, late night, game off, anytime, strike | Global | Ranges tile the event (anytime excepted); day-prefixed except setup/strike in multi-day events. §16 |
| P17 | Meals feature enabled | boolean | off | Global | §21 |
| P18 | Label aspect vocabulary | list | suggested list: Brainstorm, Doc, Writeup, Run Notes | Global | §23 |
| P19 | Current rulebook edition | identifier | none — **set in the bootstrap wizard** | Global | §1, §15 |
| P20 | Skill category vocabulary | list | empty | Global | Staff fill it in from the rulebook. §6 |
| P21 | ~~Slot vocabulary~~ **MERGED into P16** | — | — | — | Slots were a subset of schedule phases. §16 |
| P22 | Item print format | list of (name, dimensions) | small card 4.25×2.5; wide small card 6×2.5; short slip 8.5×2.5; tall card 4.25×5; wide tall card 6×5; tall slip 8.5×5; page 8.5×11; half-page 8.5×5.5 (inches) | Global | Print layout defaults per format, per-item override. §19 |
| P23 | Communal inventory owner designations | list | Staff | Global | §19 |
| P24 | Offline personal-data removal | duration after event end | 7 days | Global | Never removes unsynced work. §18 |
| P25 | Dashboard auto-lock | duration without activity | 5 minutes | Global | §18 |
| P26 | Staff wiki enabled | boolean | off | Global | §25 |
| P27 | Player wiki enabled | boolean | off | Global | Needs P29 filled in first. §25 |
| P28 | How unmarked staff wiki text is treated | enum: secret / public | secret | Global | Changing it to *public* is risk R13. §25 |
| P29 | Player wiki contact people | list of at least 2 | empty | Global | Shown on every player wiki page. §25 |
| P30 | New player registration enabled | boolean | off | Global | §7a |
| P31 | Charge for transferring a registration | amount | none | Global + per-event override | §3 |
| P32 | How often the wikis re-check access | duration | 15 minutes | Global | §25 |
| P33 | Players can change skills once picked | boolean | off | Global | §6 |
| P34 | Custom skills count toward the skill cap | boolean | on | Global | §6 |

## 23. Content Lifecycle & Labels

### Status

- **Every authored object carries a Status**: **Draft → Working → Committed → Issued.** One consistent chain across all content types — consistency is a virtue here.
  - **Draft** — unfinished; **scoped to the owner only** by default. A type may set its own visibility: Events do (§24).
  - **Working** (a.k.a. uncommitted) — shared; up for review.
  - **Committed** — final; staff-visible.
  - **Issued** — made public to players. **Only Documents (§4) reach Issued**; plot notes and the like stop at Committed. Wiki pages are outside this chain altogether (§25).
- **Statuses drive behavior; labels never do.** Status is a first-class field with a small fixed value set — not implemented as labels.
- **Not all content is collaborative** — PEL submissions are single-author (their *templates* are collaborative). The chain is universal; which transitions a type uses may vary.
- **Mutability per state**: **Draft and Working are freely editable. Committed is immutable — fixing it means demoting to Working**, itself an audited status transition. **Issued is immutable forever**; supersession only (§4).
  - **Catalog entries (skills §6, Items §19) stay in use while they are revised.** Revising one makes a separate working copy, with its own Status. Committing the copy replaces the original, which keeps its ID. Players and sheets see the committed version throughout.
  - **Live event data is never locked, whatever the Activity's Status.** This covers scheduling, casting, runtime status, comments and working notes.
- **Working → Committed is gated by its own dedicated tag** (`Committer`, one-tag-one-thing, §15); likely rolled into a Role.
- **Issued is entered automatically on first issuance** of a Committed document — not a precondition staff set by hand.
- Status transitions are state changes under the §12 content-vs-state rule: last-in-wins, idempotent where possible.

### Labels

- **Labels are inert organizational metadata**: searchable, filterable, and they gate nothing — visibility control is exclusively the tag system's job (§15).
- **Compound model: Base × Aspect.**
  - The **Aspect vocabulary is a policy-managed list** (P18) — e.g. *Brainstorm, Doc, Writeup, Run Notes* — covering the roles a piece of content plays from conception to end. **A default suggested list ships with the system.**
  - **Bases are proper nouns** (plot/arc names: *Foo*, *Icarus*), created by staff as needed.
  - **Adding a new base yields all its compound labels for free**: create *Foo* and *Foo Brainstorm*, *Foo Doc*, *Foo Writeup*, *Foo Run Notes* are immediately available.
- **An object may carry multiple labels.**
- **Labels are identity-bearing**: content references a label's identity (e.g. a UUID); the display string is an attribute looked up from it. **Renaming a label is therefore a single metadata edit and every labeled object follows automatically** — the correction mechanism for typo'd bases (*Ikarus* → *Icarus*).
- **Rename collisions are rejected** (§22 validation rule) — renaming a base to a string another base already owns fails loudly. Cleanup is manual: relabel the smaller set, delete the emptied base. No merge operation.
- **Rationale — free-form labels fragment**: Amy's "Icarus doc" and Bob's "Icarus writeup" should group together and won't. A controlled vocabulary with automatic compounding keeps grouping intact while staying one-click cheap.

## 24. Closeouts (Activity & Event)

### Activity Closeout

- **Closeout is per Activity, not per Run** (a module run three times gets one closeout). It opens when the first Run finishes. **If there were several Runs, the inventory questions are asked for each one**, and people answer only for the Runs they worked on. **Closing an activity produces Closeout Writeups — one per contributing staff member.** Each writeup is **owned by its author** (feeds their staff PEL, §10) and carries **required notes**.
- **The writeup prompts inventory questions from the activity's inventory needs**: *"6 white candles were marked to be used — were they all?"* Answers are **proposed** quantity changes with a reason (Consumed / Broken / Other).
- **Any contributor may skip all inventory questions** — someone else is tasked with answering; skipping must be one action.
- **Reconciliation across contributors, no double-counting**: three staff from the same Run each say 6 candles used → one proposed decrement of 6. **Counts from different Runs are added up**: 6 used in each of two Runs → 12. **Disagreement** (6, 6, 5) → **all answers are kept and the entry is flagged** for the Event Closeout audit; nothing is applied yet.
- **Writeups can be written offline**, on the main event laptop or in a personal copy (§18). **A writeup that arrives after the Event is committed is kept and flagged to the auditor**; it changes no quantities by itself.

### Event Closeout

- **A close-the-event form that multiple staff members contribute to**, with **required notes**. It accepts direct inventory entries not tied to any activity (*"1 small red lantern, broken when stepped on"*) and **aggregates every Activity Closeout's proposed inventory changes** for the event.
- **The Event itself is a §23 lifecycle object** — Draft (planning) → Working (published/live) → **Committed (closed out)**; **no Issued state for events.** **All staff can see a Draft event**, not only its owner; players see it once it is Working. **An Event has** a name, start and end times, a place, a short description for players, and a capacity, which only staff see. Creating, editing and publishing an Event, and deleting one that is still a Draft, are gated by **`EventCreator`**. The Event Closeout is the Event's Working → Committed transition: contributions accumulate in Working; an **auditor commits**, which needs **`EventCloser`**. Reopening a closed Event needs it too, and `Committer` covers neither.
- **The commit audit walks Inventory entry by entry** — *white 6" candles*: here is every proposed change and who proposed it. The auditor **soft-deletes duplicates** (*"6 candles, broken when stepped on"* and *"6 candles, stepped on"* are one event, not two), **resolves flagged disagreements**, and commits. **Commit applies the adjustments** (§19) and produces the post-event broken/consumed report.
- **Until commit, quantities do not change.** Last-seen locations (§19) update on run regardless — that is a fact about where things went, not a count.
- **Each adjustment is applied only once.** If a closeout is reopened and committed again, only the difference is applied. Reopening a closeout doesn't make the event live again.
- **Adjustments are stored as differences** ("minus 6"), not as new totals, so a stock edit made meanwhile isn't overwritten.
- **If the event ran from the main laptop, the Event Closeout is committed online after hand-back** (§18).

---

## 25. Wikis

What the wikis must do. How they do it, including the DokuWiki settings and what to test first, is in the [wikis design](../superpowers/specs/2026-12-27-wikis-design.md).

- **bunnyarchives 1.0 ships with two separate DokuWiki installs**: a **staff wiki** and a **player wiki**. Each has its own admin and root login. They are clearly different to look at, and the staff wiki always says that players can't see it.
- **Both are optional and off by default** (P26, P27). bunnyarchives must work fully with no wiki, or when a wiki is down. All wiki access goes through one seam.
- **Wiki admins never need to work with a database.**
- **The wikis hold free-form pages**, such as setting information and player notes. Documents (§4), plots and Activities (§14) stay in bunnyarchives.
- **Wiki pages are outside the content lifecycle** (§23). They have no Draft, Committed or Issued state, and published pages can be updated.

### Who Can Do What

| | Staff wiki | Published pages | Player notes | Group pages |
|---|---|---|---|---|
| Players who have attended an event (§7) | No access | Read | Read all; write | Members only: read and write |
| Players who haven't attended yet | No access | Read | No access | No access |
| Staff | Read and write | Read | Read | Read |
| Not signed in | No access | No access | No access | No access |

- **Staff who also play can write notes and join groups as players.** Attending as staff counts as attending (§9).
- **A minor needs a guardian's recorded consent (§5)** before choosing a wiki name, writing notes, or creating or joining a group.

### Signing In

- **One sign-in covers bunnyarchives and both wikis.** People have no separate wiki password. The only logins local to a wiki are its root login, held by two named people, and the one bunnyarchives uses.
- **Someone who loses access in bunnyarchives loses it on the wikis at the next re-check**, every 15 minutes by default (P32). This covers bans, deleted accounts, leaving the staff and leaving a group. A new sign-in is refused at once. The exception is a change made on the main event laptop, which reaches the wikis only after the laptop syncs (§18).
- **The wikis never hold real email addresses.** They ask bunnyarchives for the address each time they send a page-change email, and get one only if that person may still use that wiki.

### Publishing

- **Staff with `WikiPublisher` publish pages from the staff wiki to the player wiki**, one or many at a time, as new pages or updates.
- **Staff mark blocks of a page as public or secret**, and the two look clearly different. P28 decides how unmarked text is treated.
- **The publisher must view the preview of every page before sending it.** The preview shows exactly what players will see.
- **A page is blocked** if its markers are broken or misspelt, if it links to a page players don't have, or if it pulls in content from another page. These checks don't look inside PDFs.
- **Images and PDFs can be published.** Hidden details are removed from images. PDFs go out as they are (R15). Other files can't be published.
- **Old versions of a published page are deleted, not just hidden**, each time it is updated. A publish counts as done only when they are gone.
- **Any staff member can take down a published page.** If public text is removed on the staff wiki, bunnyarchives warns that players can still see it until the page is published again or taken down.
- **A page is published under the publisher's real name or an NPC's** (§6). The real publisher is recorded only in the audit trail (§15).
- **A published page's address is a chosen phrase plus a random ID.** It stays the same when the page is updated.

### Players' Notes and Groups

- **Players pick a wiki name and can change it.** Signatures keep the name used at the time, but page history shows the current one, so changing a name doesn't hide who wrote earlier notes. A used name is never given to someone else.
- **Any player who has attended an event can create a private group.** People join only by accepting an invitation, through a link or a search by wiki name.
- **The search shows wiki names only.** It gives the same answer for someone who is hidden, someone who hasn't attended yet, and someone who doesn't exist.
- **If a group's creator leaves, the longest-standing member takes over.** When the last member leaves, the group closes, and staff can still read its pages.
- **Group pages say that staff can read them, including staff who also play.**
- **Staff with `WikiModerator` can permanently remove notes and group pages**, or single old versions of them. They can also reset someone's wiki name and cancel an invitation. Open invitations are limited per person. bunnyarchives records who did it and why, but not the text.
- **Every player wiki page shows how to contact at least two named people** (P29).

### Restoring

- **After a wiki is restored from a backup, it refuses sign-ins until bunnyarchives confirms that it is up to date**: groups, published pages, take-downs and moderator removals.

---

## Known & Accepted Risks

Consolidated register of risks that have been surfaced and **deliberately accepted** rather than mitigated. Anything added here should be an explicit decision, not an oversight.

**Explicitly accepted**

| # | Risk | Context | Note |
|---|---|---|---|
| R1 | **Mutual root demotion.** A root-mode user can strip another user's root tag; two disagreeing holders can each demote the other. | §15 | Accepted. Partially bounded by the min-2 floor and second-to-last-holder refusal, which prevent total lockout but not a power struggle. |
| R2 | **Ban evasion is trivial.** The ban record matches on name and email; both are easily changed. The system flags a probable match but does not block. | §5 | Accepted. Enforcement is ultimately social — staff recognizing the person. |
| R3 | **Ban PII has no separate gating.** Anyone who can see bans sees the retained name and email, including for accounts otherwise deleted. | §5 | Accepted. |
| R4 | **Document deletion is revocation in practice.** Hiding a document from the player is the intended effect, despite the general "documents cannot be revoked" principle. | §4 | Accepted deliberately; §4 wording amended to name the exception. |
| R5 | **Root bypasses permission evaluation entirely.** No tag configuration can constrain a root-mode user. | §15 | Accepted. Mitigated by the append-only log, the separate log-reading tag, the visible mode indicator, and the 1-hour idle revert. |
| R6 | **Epi-pen-level allergy severity is self-reported.** Staff act on player-supplied data for potentially life-threatening conditions. | §5 | **Accepted — confirmed.** Self-report is the only viable mechanism; no alternative exists. Highest-consequence accepted risk in the document. |
| R10 | **No policy grandfathering.** A policy change (e.g. shortening season pass duration) can retroactively alter goods people already paid for. | §3, §22 | Accepted. Remediation is the existing manual refund/credit path; no new system machinery. |
| R7 | **At-the-door registration has no offline path** — the flow most exposed to an outage at the worst moment. | §11, §18, §20 | **Accepted.** Fallback: paper at the door, entered after reconnect (§11). Attendance still marks offline for everyone the main event laptop knows. Seam kept for an offline door-reg queue (deferred). |
| R12 | **Offline copies freeze permissions when they are made.** A tag revoked online on Saturday doesn't reach a personal copy made on Friday, or the main event laptop until it next syncs. **Plots stay readable in a personal copy for good**, even after its owner leaves the staff; only medical and contact details are removed. | §15, §18 | Accepted for reading. Changes are different: permissions are checked again at sync (§18). |
| R17 | **The main event laptop is trusted.** Whoever controls it can write changes in anyone's name, and the online site believes them. Root mode works on it, and root can be granted there. A lost or stolen laptop stays trusted and can still sync, and nobody is made to change a password. | §15, §18 | Accepted. `EventHost` is therefore a top-tier tag, close to root in what it makes possible. |
| R19 | **A light offline copy can't delete its own data.** It holds severe-allergy flags, and refuses to open after the P24 date, but they stay inside the locked file until its owner deletes it. | §5, §18 | Accepted. Missing a severe allergy out of wifi range is the greater harm. |
| R13 | **Changing P28 from *secret* to *public* makes every unmarked secret on the staff wiki publishable at once.** Nothing forces pages to be reviewed again. | §25 | Accepted. The preview still shows what each publish would send. |
| R18 | **Every DokuWiki security update waits for a volunteer to re-check our plugin.** Until then the wikis run the older version. | §25 | Accepted. |
| R14 | **A card payment recorded at the door may not have gone through.** The record rests on what the staff member saw. | §8 | Accepted. It is marked *vouched*, and staff follow up. |
| R15 | **Published PDFs can hold hidden details**, such as the author's name. bunnyarchives doesn't check or remove them. | §25 | Accepted. Checking a PDF is the publisher's responsibility, and the preview says so. |
| R16 | **Losing the whole hosting account would lose the site and its backups together**, because one account may hold both. | §20 | Accepted. Backups can't be deleted early, the account needs a second sign-in step, and at least two people have access. |

**Nominated — not yet confirmed as accepted**

| # | Risk | Context |
|---|---|---|
| R8 | ~~Backup retention may resurrect hard-deleted PII~~ **RESOLVED**: removals are recorded separately and repeated after any restore (§5). Backups expire after 30 days (§20); a copy made to go back to an earlier time can keep erased data for about 60 (§5). | §5, §20 |
| R11 | ~~Refusal emails carry edit content outside the permission system~~ **RESOLVED**: notice-plus-link only; diff viewed in-app (§12). | §12, §18 |
| R9 | ~~Undelete after PII purge restores an identity-less stub~~ **RESOLVED**: post-purge undelete re-attaches an email and runs Forgot Password (§5). | §5 |

---

## Build Order for 1.0

Everything not listed as deferred below is in 1.0. This is the order to build it in, so that one event can run as early as possible.

1. **One event, online**: accounts, registration, payment, waivers, characters, check-in, documents and PELs. Permissions are the tags and the default Roles, used as simple gates.
2. **The main event laptop, with everything in §18.** That includes plots, activities, the schedule, both dashboards, closeouts, the items and inventory that activities need, and personal offline copies.
3. **Everything else**, wikis included. Season passes, the community fund, transfers and paying for someone else (§3) are here, not in step 1.

**How steps 1 and 2 are built** is in the [site and laptop design](../superpowers/specs/2026-12-27-site-and-laptop-design.md). **1.0 needs all three steps, on Macs and iPhones.**

**The first real event needs steps 1 and 2 both finished.** Until then the site holds made-up data only (§20).

**If time runs short, these can slip:**
- Automatic updates to where inventory was last seen (§19). Staff can still update it by hand.
- Comparing several people's closeout counts (§24).
- The more complex skill prerequisites (§6).

---

## Open Items

Questions that still need a decision. None at the moment. New questions are added here.

---

## Explicitly Deferred to Later Phases

Deliberately not being built yet.

- Automated missed-event credit logic.
- The "very helpful" wizard tier, which quotes the rulebook (§1). It needs someone to annotate the rulebook by hand first, once for each edition.
- A chart of the whole schedule, filtered by priority or staff member (§16).
- Printed labels for storage containers (§19).
- Batch printing from `.md` and `.txt` files (§19).
- PEL section → staff-member routing implementation (seam exists now, feature later).
- Windows laptops and Android phones: support and testing (§18).
- Syncing personal offline copies directly with each other, with no main event laptop (§18).
- Correcting for a wrong clock on the main event laptop when comparing times (§12).
- **⬆ HIGH PRIORITY — Notification seam beyond email**, most likely a Discord server: delivery channel for on-deck alerts and assignment-change events (§16). Dashboard-only until then.
- **Offline door-registration queue** (parked mitigation for R7): identity creation, ban-flag matching, and payment recording folded into the offline sync model (§11, §18). Accepted fallback for now is paper at the door; keep the seam.
- Per-tag granter lists (v1: single `TagAdmin`; §15).
- Permissions set on a single record or a single field, and the screens to edit them (§15). 1.0 ships defaults for each kind of record, plus the named rules for medical fields and post-event letter sections.
- Side-by-side in-app merge/resolution UI for refused edits (§12).
- Full per-object edit-history viewing (current state + audit trail only, for now; audit prunes per §15 retention).
- A News page on the player wiki that gathers several items, newest first (§25).
- Showing the wiki name that was in use at the time of each past wiki edit (§25).
- **LLM assistance (staff-facing)** — deferred wholesale; this set of ideas needs refinement before it's actionable. As sketched: an optional LLM tool reads PELs and suggests which sections should route to which plots; it **never auto-applies** (each individual suggestion requires explicit staff approval); approved suggestions are tagged in metadata as applied "via AI agent" (mirroring the metadata convention for staff-moved PEL info, §17).
