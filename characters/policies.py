"""The policies that character sheets go by (§22), which core.policies shows with its own."""

from core import policies

SKILL_CAP = policies.whole_number(
    "P6", "Skill cap", 2, least=0, most=100,
    says="How many skills each player’s character may hold. Lowering it takes no skill from "
    "anyone: staff see which characters are over it. NPCs have no cap.",
)
SPECULATIVE_CAP = policies.whole_number(
    "P8", "Speculative PC cap", 3, least=1, most=100,
    says="How many speculative characters a player may have. It is checked only when one is "
    "made, and NPCs don’t count.",
)
PLAYERS_CHANGE_SKILLS = policies.switch(
    "P33", "Players can change skills once picked", False,
    says="With this off, approval locks the skills a character has, and one picked later "
    "locks when its player is checked in at an event. Check-in isn’t built yet, so for now "
    "one picked later doesn’t lock. A custom skill is always locked for players.",
)
CUSTOM_SKILLS_COUNT = policies.switch(
    "P34", "Custom skills count toward the skill cap", True,
    says="With this on, a custom skill takes one of a character’s places, and staff can’t "
    "give one to a character that is at the cap.",
)
PRINT_FIELDS = policies.choices(
    "P7", "Character-print extra fields",
    [
        ("pronouns", "Pronouns"),
        ("background", "Background"),
        ("long_term_goals", "Long-term goals"),
        ("short_term_goals", "Short-term goals"),
        ("notes", "Open notes"),
    ],
    says="What a printed character sheet has besides the player’s name, the character’s name, "
    "the event’s date and the skills, which are always on it. Staff notes are never printed.",
)


def add():
    """As the program starts."""
    for key, policy in (
        ("skill-cap", SKILL_CAP),
        ("speculative-cap", SPECULATIVE_CAP),
        ("players-change-skills", PLAYERS_CHANGE_SKILLS),
        ("custom-skills-count", CUSTOM_SKILLS_COUNT),
        ("character-print-fields", PRINT_FIELDS),
    ):
        policies.add(key, policy)
