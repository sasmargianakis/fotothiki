"""Shared labels for sync progress, questions and outcomes. No engine or connector imports."""

# why a sync stops before changing anything
NOT_SET_UP, MISSING, EMPTY, NO_LIBRARY, OTHER_LIBRARY, COPIED, OUTDATED, NEWER, RUNNING, NOT_EMPTY = (
    "not_set_up", "missing", "empty", "no_library", "other_library", "copied", "outdated", "newer", "running",
    "not_empty",
)  # fmt: skip

# questions
CONFLICT, SETTINGS, BIG_DELETE, LOST_SETTINGS, WENT_BACK, DELETED_ELSEWHERE, TWO_PLACES = (
    "conflict", "settings", "big_delete", "lost_settings", "went_back", "deleted_elsewhere", "two_places",
)  # fmt: skip
PLACE_MINE, PLACE_THEIRS = "place_mine", "place_theirs"
HERE, THERE = "here", "there"
MINE, THEIRS, YES, NO = "mine", "theirs", "yes", "no"

# what a sync is doing, for the progress the owner sees
LOOKING, READING, COMPARING, MOVING = "looking", "reading", "comparing", "moving"
PREVIEWING = "previewing"  # making and bringing the previews (#23), after the library itself is in sync
# Desktop stages with no known transfer total.
CHECKING_PREVIEWS = "checking_previews"
CHECKING_THUMBS = "checking_thumbs"
CHECKING_DISPLAYS = "checking_displays"
FINALIZING = "finalizing"
UP, DOWN = "up", "down"

# what the folder on the storage holds before this device joins
STORAGE_EMPTY, STORAGE_LIBRARY, STORAGE_OTHER = "empty", "library", "other"
