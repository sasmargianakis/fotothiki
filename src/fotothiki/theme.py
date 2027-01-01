"""Colors and sizes for the dark theme. Every widget reads these; no literals elsewhere."""

from __future__ import annotations

# Surfaces, darkest to lightest
BG_APP = "#1a1a1a"        # window chrome, rails, top and bottom bars
BG_PANEL = "#222222"      # folder panel, edit panel
BG_CONTENT = "#1e1e1e"    # area behind the grid / photo
BG_CELL = "#212121"       # a grid cell
BG_CELL_SELECTED = "#2c2c2c"  # a selected grid cell
BG_HOVER = "#2e2e2e"
BG_SELECTED = "#3a3a3a"   # selected tree row
BG_PHOTO = "#141414"      # behind the big photo
BG_FIELD = "#161616"      # search field, segmented control track
BG_FLOAT = "#262626"      # a bar floating over the grid
BG_FULL_VIEW = "#000000"  # behind the photo in full view

LINE = "#333333"          # hairlines between regions
LINE_STRONG = "#4a4a4a"   # control outlines

TEXT = "#e6e6e6"
TEXT_DIM = "#a0a0a0"
TEXT_FAINT = "#6e6e6e"
STATUS_OK = "#7fc98a"     # included in backup: a soft green that reads on the dark panel
STATUS_WARN = "#e8a45c"   # excluded from backup: a soft orange
BG_PLACEHOLDER = "#2c2c2c"  # faint rounded rect while a thumbnail loads
ACCENT = "#ffffff"        # selection outline, active segment border
ICON_ACTIVE_BG = "#e6e6e6"  # the light rounded square behind an active rail icon
ICON_ACTIVE_FG = "#1a1a1a"

# Sizes in logical pixels
TOP_BAR_H = 56
BOTTOM_BAR_H = 48
RAIL_W = 52
FOLDER_PANEL_W = 300
FOLDER_PANEL_W_MIN = 240  # the folder panel can be dragged wider or narrower by its right edge
FOLDER_PANEL_W_MAX = 720
PANEL_GRIP_W = 7  # how wide the strip is that takes the drag
EDIT_PANEL_W = 300
ROW_H = 30
RADIUS = 6
FONT_PX = 13
FONT_SMALL_PX = 11
BADGE_PX = 14             # the backup mark at the right of a folder row
FONT_TITLE_PX = 17
FONT_MONO_PX = 11          # key fingerprints and commands
ICON_PX = 20
RAIL_BTN = 38
CONTROL_H = 34            # buttons and pills in the bars
TOGGLE_W = 32
TOGGLE_H = 18
SLIDER_W = 130
SLIDER_H = 20
SLIDER_HANDLE_D = 12
TREE_INDENT = 18
FOLDER_SIZE_GAP = 8  # space between a folder's size and the badge or star to its right
THUMB_MIN = 120           # thumbnail cell width range, set by the bottom-bar slider
THUMB_MAX = 360
THUMB_DEFAULT = 220
CELL_GAP = 2              # dark gap between grid cells
CELL_ASPECT = 1.11        # cell height / width
CELL_PAD = 8              # inner margin of a cell
CELL_LABEL_H = 20         # file name / format row at the top of a cell
PHOTO_OUTLINE_W = 2
FONT_CELL_PX = 10         # file name and format in a grid cell
BROKEN_ICON_PX = 28
PHOTO_MARGIN = 18         # space around a fitted photo
FILMSTRIP_H = 104         # the strip under the big photo, scroll bar included
FILMSTRIP_CELL_W = 118
SCROLLBAR_H = 10
BEFORE_LABEL_MARGIN = 14  # the "Before" tag's distance from the photo area's corner
EDIT_PAD = 22             # left/right margin inside the edit panel
EDIT_ROW_H = 52           # one slider row: label line plus slider
FONT_EDIT_PX = 12
EDIT_SECTION_GAP = 14     # between the parts of the Edit panel's sections
EDIT_BODY_GAP = 8         # between the rows inside a section
EDIT_SCROLL_RIGHT = 6     # what the Edit panel's scroll bar takes from the right margin
WB_TEMP_TRACK = ("#5b8bd6", "#8a8a8a", "#e0b04a")  # the Temperature slider's line: cooler, as shot, warmer
WB_TINT_TRACK = ("#5fae62", "#8a8a8a", "#c565b4")  # the Tint slider's line: green, as shot, magenta
CHECK_PX = 15             # a checkbox square
CHECK_GAP = 8             # between a checkbox square and its text
CHECK_RADIUS = 3
CHECK_TICK_W = 1.8        # stroke of the tick
DETAILS_STRIP_H = 34      # the exposure summary strip in Image details
DETAILS_STRIP_RADIUS = 8
DETAILS_RULE_H = 16       # the thin upright lines between the strip's columns
DETAILS_ROW_GAP = 6       # between Image details rows
DETAILS_LABEL_W = 84      # the label column of an Image details row
PILL_H = 30               # Copy edit settings / Paste pills in the bottom bar
THUMB_CACHE_ENTRIES = 600  # decoded thumbnails kept in memory
BACKUP_MAX_W = 760        # readable width of the Backup page's content
PAGE_PAD = 24             # margin around the Backup page's content
CARD_PAD = 16             # left/right padding inside a card
CARD_ROW_H = 44           # one row of a card (folders, history)
CARD_GAP = 10             # space between cards
SECTION_GAP = 22          # space above a section label
PROGRESS_H = 6            # the thin progress bar of the Backup page
SMALL_BTN_H = 28          # flat buttons inside a card row
BACKUP_DIALOG_W = 520     # destination dialog
RESTORE_DIALOG_W = 580    # restore dialog
LIST_MAX_H = 200          # the snapshot list of the restore dialog

# Crop frame (drawn over the photo while the crop tool is open)
CROP_SHADE = "#000000"    # laid over the part of the photo that is cut away
CROP_LINE = "#ffffff"     # frame outline and thirds
CROP_SHADE_ALPHA = 165
CROP_GRID_ALPHA = 80
CROP_FRAME_ALPHA = 230
CROP_HANDLE_W = 4         # thickness of the corner brackets and edge bars
CROP_HANDLE_ARM = 20      # length of one arm of a corner bracket
CROP_EDGE_ARM = 14        # half the length of an edge bar
CROP_HANDLE_OFFSET = 2.5  # how far the handles sit outside the frame line
CROP_GRAB_PX = 12         # how near the pointer must be to grab a corner or an edge
CROP_MARGIN = 28          # space around the photo while cropping (room for the handles)

# Remove tool (spot outlines and the brush, drawn over the photo)
SPOT_LINE = "#ffffff"
SPOT_HALO = "#000000"     # a dark band under every line, so it reads on bright parts too
SPOT_LINE_W = 1.4         # the selected spot and its source
SPOT_IDLE_LINE_W = 1.1    # the other spots
SPOT_IDLE_ALPHA = 150
SPOT_HALO_EXTRA = 1.6     # how much wider than the line the band is
SPOT_HALO_ALPHA = 128
SPOT_HALO_EXTRA_SOLID = 5.0  # on the black-and-white Visualize view the band is solid and wide
SPOT_DASH = 4.0           # dash and gap of a source outline, in line widths
SPOT_DASH_GAP = 3.0
SPOT_ARROW = 9.0          # length of the arrow head from source to spot
SPOT_ARROW_HALF = 4.5     # half its width
SPOT_ARROW_GAP = 3.0      # between an outline and the arrow's ends
SPOT_PAINT_ALPHA = 90     # the stroke while it is being painted

# Pick a neutral (the circle that follows the pointer over the photo)
PICK_LINE = "#ffffff"
PICK_RADIUS = 46
PICK_LINE_W = 2.0
PICK_ZOOM = 4.0           # how much larger the circle shows the photo than the view does
PICK_SQUARE = 10          # the square around the pixels that are measured is never smaller than this
PICK_SQUARE_MAX = 40
PICK_BAR_GAP = 12         # the bar with Cancel, from the bottom of the photo area

# Crop panel
CROP_PAD_TOP = 20         # above the header and below the last control
CROP_PAD_BOTTOM = 16
CROP_AFTER_HEADER = 18
CROP_AFTER_LABEL = 4      # between a title line and what follows it
CROP_GROUP_GAP = 12       # above a platform's small-caps label
CROP_SECTION_GAP = 16     # around the hairline and before the straighten slider
CROP_SLIDER_GAP = 2
CROP_ROTATE_GAP = 14
CROP_NOTE_GAP = 10        # Rotate & Flip row to the note under it
CROP_NOTE_H = 16          # room for its one line, so nothing below jumps
CROP_BTN = 30             # the small icon buttons
CROP_BTN_ICON = 18
CROP_BTN_GAP = 2
CROP_FLIP_GAP = 4         # between the four rotate and flip buttons
CROP_ROW_H = 28           # one shape row
CROP_ROW_PAD_L = 8
CROP_ROW_PAD_R = 10
CROP_ROW_GAP = 10         # glyph to label
CROP_ROW_RADIUS = 5
CROP_GLYPH_BOX = 18       # the square a shape glyph is centred in
CROP_GLYPH_LONG = 14      # its long side
CROP_GLYPH_MIN = 6        # shortest side
CROP_GLYPH_PEN = 1.3
CROP_GLYPH_RADIUS = 1.5
CROP_GLYPH_DASH = 2.0
CROP_GROUP_LABEL_SPACING = 1  # letter spacing of the platform labels, px
CROP_FLIP_HALF_W = 7.0    # flip glyph: width of one triangle
CROP_FLIP_HALF_H = 7.0    # its height (half of the axis' length minus the overhang)
CROP_FLIP_GAP_AXIS = 2.5  # triangle to the axis
CROP_FLIP_AXIS_OVER = 2.1  # how far the axis sticks out (makes both its ends a dash, not a gap)

# Remove panel
REMOVE_AFTER_CONTROL = 10   # tool selector to its description
REMOVE_ABOUT_H = 48         # room for three lines of the description, so nothing below jumps
REMOVE_AFTER_ABOUT = 16
REMOVE_SLIDER_GAP = 12      # between slider rows
REMOVE_AFTER_SLIDERS = 4    # extra, before the hairline
REMOVE_SWITCH_GAP = 14      # between the two switch rows
REMOVE_SPOT_GAP = 12        # hairline to the "Selected spot" row
REMOVE_COUNT_GAP = 2


# Auto straighten
GUIDE_LINE = "#f5d76e"      # the line the tilt was measured from, shown over the photo for a moment
GUIDE_LINE_W = 2.0
GUIDE_DASH = 4.0            # dash and gap, in line widths
GUIDE_SHOW_MS = 2000        # how long it stays
GUIDE_FADE_MS = 400         # and how long it takes to fade at the end
FLOAT_BAR_H = 44            # the progress / done bar at the bottom of the grid
FLOAT_BAR_RADIUS = 8
FLOAT_BAR_GAP = 28          # from the bottom of the grid
FLOAT_BAR_BTN_H = 24
FLOAT_BAR_PROGRESS_W = 140
FLOAT_BAR_UNDONE_MS = 2000  # "Undone." stays this long, then the bar closes

# Shared galleries
GALLERIES_MAX_W = 1000      # readable width of the Shared galleries page
GALLERY_THUMB_W = 64        # a gallery's cover picture in the list
GALLERY_THUMB_H = 48
GALLERY_ROW_H = 68
GALLERY_EXPIRY_W = 168      # the "Deletes on ..." column
GALLERY_PICKER_W = 110      # the Delete after / Photo size pickers on the server card
GALLERY_DIALOG_W = 640
GALLERY_CONNECT_W = 560
FOLDER_NAME_W = 460        # the Rename folder / New folder dialog
GALLERY_DIM_OPACITY = 0.5   # rows of a list that is only the local copy
COPIED_MS = 1500            # "Copied ✓" stays this long on a Copy link button
CONNECT_CLOSE_MS = 700      # the Connect dialog shows its "Connected" line this long, then closes

# Find duplicates
DUP_PAD = 22                # left and right margin of the page
DUP_PICTURE_W = 200         # one photo of a pair in the list
DUP_PICTURE_H = 134
DUP_PAIR_GAP = 12           # between the two photos of a pair
DUP_COLUMN_GAP = 22         # pair to the kind / look text
DUP_ROW_PAD = 12            # above and below a row
DUP_ROW_H = DUP_ROW_PAD * 2 + DUP_PICTURE_H + 5 + 36   # picture, then the name line and the size line
DUP_OUTLINE_W = 2           # the orange outline of a photo that goes
DUP_TRASH_OPACITY = 0.45    # a photo that goes is drawn this faint
DUP_PILL_H = 20             # the Keep / Trash tag on a picture
DUP_PILL_PX = 11
DUP_CHIP_PAD = (12, 7)      # the kind buttons: left/right, top/bottom
DUP_SEG_W = 270             # the Originals / Copies / Both control
DUP_PROGRESS_H = 4          # the thin bar under the header while looking
DUP_CACHE_ENTRIES = 80      # big thumbnails kept in memory
DUP_COMPARE_PAD = 16        # around the two big photos
DUP_COMPARE_GAP = 14        # between them
DUP_COMPARE_TEXT_H = 48     # name and size lines under each

# Sync
SYNC_MAX_W = 760            # readable width of the Sync page's content
SYNC_ROW_H = 64             # a location row or a pair row
SYNC_LIST_ROW_H = 24        # one line of a file list in the preview
SYNC_LIST_MAX_H = 190       # a file list scrolls after this much
SYNC_LIST_SIZE_W = 90       # the size column of a file list
SYNC_CARD_COUNT_W = 90      # the "412 files" column of a preview line
SYNC_CARD_SIZE_W = 70
SYNC_FIRST_W = 540          # First sync dialog
SYNC_CONFLICT_W = 760       # Files changed on both sides
SYNC_CONFLICT_LIST_H = 330
SYNC_CONFLICT_SEG_W = 300   # the three-way choice of a conflict row
SYNC_HELD_W = 780           # the holding folder dialog
SYNC_HELD_LIST_H = 320
SYNC_EMPTY_W = 480          # Empty the holding folder?
SYNC_SETTINGS_W = 460
SYNC_REMOTE_W = 500
SYNC_DAYS_W = 72            # the "30" field of the settings
STORAGE_TITLE_PX = FONT_PX + 2   # the top card's title on the Storage view
STORAGE_DOT_PX = 9                # the dot on the Sync button
STORAGE_DOT_RING = 2              # its ring in the rail's colour
STORAGE_DOT_INSET = 3             # from the button's top right corner
STORAGE_SWITCH_PAD = 3            # around the segments of the Computers / Storage switch
STORAGE_SWITCH_SEG_PAD = 14       # left and right inside a segment
STORAGE_QUIT_W = 580              # the quit question
SYNC_SOON_DAYS = 7          # a held file that goes within this many days shows its date in the warning colour

# Help dialog
HELP_W = 880                # dialog width
HELP_RADIUS = 10            # dialog corners
HELP_SHADE = "#000000"     # laid over the window behind the dialog
HELP_SHADE_ALPHA = 120      # black shade over the window while the dialog is open (0-255)
HELP_KEY_H = 22             # key cap height
HELP_KEY_MIN_W = 22         # narrowest key cap
HELP_KEY_PAD = 6            # left and right padding inside a key cap
HELP_KEY_RADIUS = 4
HELP_KEY_GAP = 4            # between key caps and the "+" / "or" texts
HELP_KEYS_W = 150           # width of the key column
HELP_COL_GAP = 14           # key column to description
HELP_ROW_GAP = 9            # between rows
HELP_GROUP_GAP = 14         # extra, between groups
HELP_COLUMNS_GAP = 36       # between the two columns
HELP_DESC_PAD_TOP = 3       # lines the description text up with the key caps
HELP_HEAD_MARGINS = (22, 14, 12, 12)   # title row: left, top, right, bottom
HELP_BODY_MARGINS = (22, 18, 22, 22)
HELP_TITLE_EXTRA_PX = 2     # title font, over FONT_PX
HELP_CLOSE_ICON_PX = ICON_PX - 4


def base_stylesheet() -> str:
    """Application-wide QSS. Widget-specific rules live next to their widget."""
    return f"""
    QWidget {{
        background: {BG_APP};
        color: {TEXT};
        font-size: {FONT_PX}px;
    }}
    QLabel, QToolButton, QWidget[transparent="true"] {{ background: transparent; }}
    QToolTip {{
        background: {BG_SELECTED};
        color: {TEXT};
        border: 1px solid {LINE_STRONG};
        padding: 4px 6px;
    }}
    QMenu {{
        background: {BG_PANEL};
        border: 1px solid {LINE_STRONG};
        padding: 4px;
    }}
    QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
    QMenu::item:selected {{ background: {BG_SELECTED}; }}
    QMenu::item:disabled {{ color: {TEXT_FAINT}; }}
    QMenu::item:disabled:selected {{ background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar::handle:vertical {{
        background: {LINE_STRONG}; border-radius: 4px; min-height: 28px; margin: 1px;
    }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
    QScrollBar::handle:horizontal {{
        background: {LINE_STRONG}; border-radius: 4px; min-width: 28px; margin: 1px;
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    """

# Zoom controls (bottom bar and the full-view bar)
ZOOM_GAP = 4                # between the zoom controls
ZOOM_RULE_H = 22            # the upright line between groups
ZOOM_SLIDER_W = 120
ZOOM_STEP_W = 30            # the zoom out / in magnifier buttons
ZOOM_STEP_ICON_PX = 18
ZOOM_LEVEL_W = 72           # the "120%" field that opens the list of levels
ZOOM_LEVEL_H = 26
ZOOM_CARET_PX = 10

# Full view (F): the bar and hint floating over the photo
FULL_VIEW_BAR_ALPHA = 235   # background opacity of the bar and the hint (0-255)
FULL_VIEW_BAR_PAD = (8, 6)  # bar padding: left/right, top/bottom
FULL_VIEW_BAR_BTN_H = 28
FULL_VIEW_BAR_GAP = 32      # from the bottom of the window
FULL_VIEW_HINT_TOP = 18     # from the top of the window
FULL_VIEW_HINT_RADIUS = 18
FULL_VIEW_IDLE_MS = 2000    # the bar fades out after this long without mouse movement
FULL_VIEW_HINT_MS = 2000    # the hint stays this long
FULL_VIEW_FADE_MS = 300

CUT_OPACITY = 0.4           # a photo that was cut (waiting to be pasted) is drawn this faint
DROP_OUTLINE_W = 1.5        # the folder row under a dragged photo
DROP_FILL_ALPHA = 28
DROP_EXPAND_MS = 800        # hovering a closed folder this long while dragging opens it
DRAG_THUMB_PX = 64          # the stack that follows the pointer while photos are dragged
DRAG_STACK_OFFSET = 8

# People tool (frames over the photo, the name field, the People panel)
FACE_LINE_W = 2.0           # a frame around a face
FACE_HALO = "#000000"       # thin dark line under the frame of the face under the pointer
FACE_HALO_W = 1.0
FACE_TAG_GAP = 4            # frame to its tag
FACE_TAG_PAD = (8, 1)       # tag padding: left/right, top/bottom
FACE_TAG_RADIUS = 5
FACE_TAG_ALPHA = 245
FACE_STATUS_TOP = 14        # "Looking for faces…" from the top of the photo area
FACE_MARK_W = 1.5           # the rubber band while marking a face
FACE_MARK_MIN = 12          # a marked frame must be this big (px) each way
FACE_CLICK_SLOP = 4         # a press that moves less than this is a click
NAME_POP_W = 210
NAME_POP_PAD = 8
NAME_POP_RADIUS = 8
NAME_FIELD_H = 30
NAME_ROW_H = 30
NAME_ROW_GAP = 3
NAME_AVATAR_PX = 22
PEOPLE_PICTURE_PX = 40      # a face's picture in the People panel
PEOPLE_PICTURE_RADIUS = 6
PEOPLE_ROW_PAD = 8
PEOPLE_ROW_GAP = 10
PEOPLE_X_PX = 22            # the small × button of a row

# People list and a person's photos in the grid
PERSON_ROW_H = 40           # a row of the People list
PERSON_ROW_PAD = 8
PERSON_ROW_GAP = 10         # between the picture, the name and the counts
PERSON_AVATAR_PX = 28       # the round picture of a person
PERSON_STATUS_GAP = 6       # between the lines of the look-through-the-library block
PERSON_STATUS_PAD = 8
PERSON_GUESS_BTN = 22       # the check / x buttons on a guessed photo
PERSON_GUESS_ICON_PX = 12
PERSON_GUESS_GAP = 3
PERSON_GUESS_MARGIN = 4     # from the photo's top right corner
PERSON_GUESS_RADIUS = 4
PERSON_HEADER_GAP = 14      # between the title and the switches in the grid's header
PERSON_LOCATION_GAP = 10    # the "In  <folder>  Change…" row of the Move to new folder dialog
PERSON_SCOPE_MAX_W = 300    # the "In <folder> / Whole library" switch
PERSON_SCOPE_PAD = 10       # text to segment edge, in the scope switch

# Tag box, tag mark and tag bar
TAG_BOX_W = 300
TAG_BOX_PAD = 10
TAG_BOX_RADIUS = 8
TAG_BOX_EDGE = 8            # the box keeps this far from the window's edge
TAG_BOX_GAP = 8             # a box opened beside a cell: distance from the cell
TAG_FIELD_H = 30
TAG_ROW_H = 28
TAG_ROW_GAP = 3
TAG_ROW_ICON_PX = 15
TAG_SUGGEST_MAX = 6         # tags listed while typing
TAG_CHIP_H = 24
TAG_CHIP_GAP = 6
TAG_CHIP_PAD = 9
TAG_CHIP_X_PX = 14          # the × area of a chip
TAG_FOOT_GAP = 8            # from the last row to the line over the footer
TAG_MARK_H = 18             # the mark on a tagged photo's cell
TAG_MARK_ICON_PX = 11
TAG_MARK_PAD = (4, 5)       # left (before the glyph), right (after the number)
TAG_MARK_GAP = 3
TAG_MARK_MARGIN = 4         # from the photo's top right corner
TAG_MARK_RADIUS = 4
TAG_MARK_ALPHA = 235
TAG_BOX_LIFT = 30           # single view: a box opened at the bottom left clears the size note above the corner

# Tags tab, header chips and search suggestions
TAGTAB_ROW_H = 30           # a row of the Tags list
TAGTAB_ROW_PAD = 8
TAGTAB_ROW_GAP = 9          # between the tag sign, the name and the count
TAGTAB_ICON_PX = 16
TAGTAB_ALSO_BG = "#343434"  # the rows of the further tags shown with the first: between hover and selected
TAGTAB_FIELD_H = 30         # the "Find a tag" field
TAGTAB_INFO_PAD = 8         # the "23 tags / A to Z · Most used" line, from the list's edges
TAGTAB_HINT_PAD = 8
HEADER_CHIP_MIN_W = 70      # a chip next to the title shortens its name down to this width
SUGGEST_W = 380             # the tag suggestions under the search field
SUGGEST_PAD = 10
SUGGEST_RADIUS = 8
SUGGEST_ROW_H = 28
SUGGEST_ROW_GAP = 3
SUGGEST_GAP = 4             # from the search field down to the popup

# ---- storage sync dialogs (ui/storage_setup.py) ------------------------------------------------
STATUS_BAD = "#e0705f"      # a line of the storage test that stops the set-up: a soft red
STORAGE_JOIN_W = 720        # "Joining the library on the storage" dialog

# Storage sync dialogs (ui/storage_dialogs.py)
STORAGE_QUESTION_W = 760    # the question window
STORAGE_PREVIEW_H = 230     # a photo preview in a question
STORAGE_FACE_PX = 150       # the face in a "one face, two names" question
STORAGE_BIG_LIST_H = 132    # the scrolling list of a big deletion
STORAGE_CHECK_W = 520       # Check the storage
STORAGE_CHECK_PATHS_H = 150  # the list "Show" unfolds
STORAGE_CONFIRM_W = 460     # turn off / empty the storage's holding folder
STORAGE_KEEP_W = 520        # What this computer keeps
STORAGE_KEEP_TREE_H = 250   # its list of folders
STORAGE_NAV_PX = 20         # the ‹ › of the question counter

# Presets: the panel, the list in it and in the Apply dialogs
PRESET_ROW_H = 28
PRESET_NOTE_PAD = 4            # above and below the "Not carried over" note under an applied preset
PRESET_FIELD_H = 30            # the search field
PRESET_PREVIEW_MS = 300        # a preset is shown on the photo after the pointer has rested on it this long
PRESET_UNDO_MS = 8000          # "Deleted … Undo" stays this long
PRESET_APPLY_W = 860           # the Apply a preset dialog
PRESET_APPLY_LIST_W = 300
PRESET_APPLY_LIST_H = 380
PRESET_PICTURE_PX = 220        # the Before / After pictures in the Apply dialog (long side of the box)
PRESET_RENDER_PX = 520         # the long side they are rendered at (twice, for sharpness on HiDPI)
PRESET_DIALOG_W = 480          # Import progress / result, Export and the confirmation

# Choose lens
LENS_DIALOG_W = 562
LENS_ROW_H = 33
LENS_LIST_H = 231              # seven lenses; the rest scroll
