"""The edit session: the settings of the photo being edited, their saving, and copy/paste.

Shared like ``AppState``; widgets talk to it instead of to each other. Settings are saved to the
photo's sidecar about 400 ms after the last change, and at once when the photo changes or the app
shuts down. Nothing here modifies a photo.

The settings have these parts: the six tone sliders, the Effects sliders, the lens correction (a
checkbox, an amount and a trim box on the Edit panel), the crop (crop rectangle, straighten angle,
quarter turns, flip) and the spots (things removed with Remove, Heal or Clone). The Edit panel's Reset
puts the tone, the white balance and the lens correction back. Copy and paste carry the tone, the effects and the lens
correction (it belongs to the camera), because a crop or a spot made for one photo rarely suits another. Of a lens
profile they carry the ticks only: each photo gets the numbers in its own file.

White balance
    ``grade.temp`` and ``grade.tint``, the same two values a preset may set. "Pick a neutral" (``picking``)
    is switched on by the Edit panel; the photo view then hands over the pixels under the click.

Lens correction
    The corrected picture (``core.lens``) stands in for the decoded photo, so the spots, the tone and the
    crop all work on it. The session keeps the raw source the view hands over and derives a corrected one
    for its own uses of the pixels (Auto, Auto straighten, the spots' fills and sources), cached per
    (lens settings, 35 mm focal length).

Spots
    The session also holds what the Remove tool is set to: the brush (tool, size, feather) and
    which spot is selected. The controls show the selected spot and change it; with nothing
    selected they set the brush for the next stroke. Choosing a source for Heal and Clone, and
    working out a Remove spot's fill, need the photo's pixels and are done here, from the decoded
    source the photo view hands over.
"""

from __future__ import annotations

from dataclasses import fields, replace
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

import numpy as np

from .core import crop as cropmod
from .core import develop, grade as grademod, lens as lensmod, lensfun, lensprofile, lrpresets, retouch
from .core import sidecar, straighten
from .core.crop import CropSettings
from .core.decode import Source
from .core.develop import EditSettings
from .core.lens import LensSettings
from .core.lensprofile import LensProfile
from .core.retouch import Spot

SAVE_DELAY_MS = 400
READ_ONLY_MESSAGE = "Can't save edits in this folder (read-only)"
CHOICE_MESSAGE = "Can't remember this lens: the settings folder can't be written"
UNREADABLE_MESSAGE = "Can't save edits: this photo's saved settings can't be read, so they are left as they are"
_MEASURE_PX = 1800  # Auto and Auto straighten look at a picture decimated to about this long side


class EditSession(QObject):
    settingsChanged = Signal(object)  # EditSettings
    editsSaved = Signal(object)       # Path: a sidecar was written or removed
    saveFailed = Signal(str)          # human message, once per photo
    sourceChanged = Signal()          # the decoded source for the current photo arrived or went
    clipboardChanged = Signal()
    cropLockChanged = Signal(bool)    # whether dragging the crop frame keeps its shape
    straightenMeasured = Signal(object)  # straighten.Measurement: Auto in the Crop panel was pressed
    retouchChanged = Signal()         # the brush or the selected spot changed (spots: settingsChanged)
    pickingChanged = Signal(bool)     # Pick a neutral was switched on or off
    pickRefused = Signal(str)         # the clicked spot cannot be measured: a message; picking goes on
    previewChanged = Signal()         # a preview was set or taken back (see ``set_preview``)

    def __init__(self, parent: QObject | None = None, persist: bool = True):
        super().__init__(parent)
        self.persist = persist  # False: keep edits in memory only (screenshot runs)
        self._photo: Path | None = None
        self._settings = EditSettings()
        self._base: EditSettings | None = None  # the current photo's settings as last read from or written to disk
        self._dirty = False
        self._preview: EditSettings | None = None  # shown on the photo for a moment, never saved
        self._source: Source | None = None
        self._corrected: tuple | None = None  # (source, lens, focal35, corrected Source): see corrected_source()
        self._own_profile: tuple = ()  # (the photo's LensProfile or None,) once looked for
        self._shot: lensfun.Shot | None = None
        self._match: lensfun.Match | None = None  # what Lensfun says of the photo, once asked (``find_lens``)
        self._clipboard: EditSettings | None = None
        self._free_locked = False  # the lock is on while the shape is Free (not saved)
        self._picking = False
        self._brush_tool = retouch.HEAL
        self._brush_size = retouch.DEFAULT_SIZE
        self._brush_feather = round(retouch.DEFAULT_FEATHER * 100)
        self._selected_spot: int | None = None
        self._unsaved: dict[Path, EditSettings] = {}  # edits whose save failed
        self._notified: set[Path] = set()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SAVE_DELAY_MS)
        self._timer.timeout.connect(self.flush)

    # ---- the photo being edited ---------------------------------------------
    @property
    def photo(self) -> Path | None:
        return self._photo

    @property
    def settings(self) -> EditSettings:
        return self._settings

    @property
    def preview(self) -> EditSettings | None:
        """Settings the photo view shows instead of the real ones while the pointer rests on something (a preset in
        the list); None when there is none. They are not the photo's edits: not saved, not counted as unsaved."""
        return self._preview

    def set_preview(self, settings: EditSettings | None) -> None:
        """Show ``settings`` on the open photo without changing it, or (None) put the photo back. Any real change to
        the photo's settings, or another photo, also takes the preview away."""
        if settings is not None:
            settings = EditSettings.from_dict(settings.to_dict())
            if self._photo is None or settings == self._settings:
                settings = None
        if settings == self._preview:
            return
        self._preview = settings
        self.previewChanged.emit()

    def _drop_preview(self) -> None:
        if self._preview is not None:
            self._preview = None
            self.previewChanged.emit()

    def set_photo(self, path: Path | None) -> None:
        """Switch to ``path`` (or to nothing): save pending edits of the old photo, load the new one's."""
        path = Path(path) if path is not None else None
        if path == self._photo:
            return
        self.flush()
        self._drop_preview()
        self.set_picking(False)
        self._photo = path
        self._source = None
        self._corrected = None
        self._own_profile = ()
        self._shot = self._match = None
        locked_before = self.crop_locked
        self._free_locked = False
        self._selected_spot = None
        self._settings = self._saved_settings(path) if path is not None else EditSettings()
        self._base = _on_disk(path) if path is not None else None
        self.sourceChanged.emit()
        self.settingsChanged.emit(self._settings)
        if self.crop_locked != locked_before:
            self.cropLockChanged.emit(self.crop_locked)
        self.retouchChanged.emit()

    def _saved_settings(self, path: Path) -> EditSettings:
        return self._unsaved.get(path) or sidecar.load_edits(path)

    # ---- the decoded source (for Auto) ----------------------------------------
    @property
    def source(self) -> Source | None:
        return self._source

    def set_source(self, path: Path | None, source: Source | None) -> None:
        """Called by the photo view when the current photo has been decoded. This is the raw decode: the
        lens correction is applied here, for the session's own uses (see ``corrected_source``)."""
        if path != self._photo and source is not None:
            return
        self._source = source
        self._corrected = None
        if self._own_profile == (None,):
            self._own_profile = ()  # the original may have been brought from the storage meanwhile
            self._shot = self._match = None
        self.sourceChanged.emit()

    @property
    def focal35(self) -> float | None:
        """The current photo's 35 mm equivalent focal length, for the lens correction."""
        return lensmod.focal35_of(self._photo)

    def corrected_source(self, source: Source | None = None) -> Source | None:
        """The decoded source (or ``source``) with the lens correction applied when it is active; the same
        object when it is not. Cached for the present lens settings."""
        source = source or self._source
        lens = self._settings.lens
        if source is None or not lens.active():
            return source
        focal = self.focal35
        held = self._corrected
        if held is not None and held[0] is source and held[1] == lens and held[2] == focal:
            return held[3]
        corrected = lensmod.correct_source(source, lens, focal)
        self._corrected = (source, lens, focal, corrected)
        return corrected

    def _lens_small(self, source: Source) -> np.ndarray:
        """Linear pixels of ``source``, decimated to about ``_MEASURE_PX`` and lens-corrected when that is active:
        what Auto and Auto straighten look at (correcting the small picture is the same, and much cheaper). With
        no correction active, the pixels as they are."""
        lens = self._settings.lens
        if not lens.active():
            return source.linear
        step = max(1, max(source.linear.shape[:2]) // _MEASURE_PX)
        return lensmod.correct(source.linear[::step, ::step], lens, self.focal35)

    # ---- changing settings ------------------------------------------------------
    def update(self, **fields) -> None:
        self.set_settings(replace(self._settings, **fields))

    def reset(self) -> None:
        """Put the six Light sliders, the white balance and the lens correction back (they are on the Edit panel),
        and take a preset's colour grade and name off; the effects, the crop and the spots stay."""
        self.set_settings(lrpresets.without_preset(self._settings.with_tone(EditSettings()).with_lens(EditSettings())))

    # ---- white balance ------------------------------------------------------------
    def set_white_balance(self, **shift: int) -> None:
        """Set ``temp`` and / or ``tint`` (up to ``grade.WB_LIMIT`` either way); the rest of the colour grade stays."""
        if not shift.keys() <= {"temp", "tint"}:
            raise TypeError(f"not a white balance setting: {sorted(shift)}")
        self.update(grade=replace(self._settings.grade, **shift))

    @property
    def picking(self) -> bool:
        """True while the next click on the photo picks a neutral."""
        return self._picking

    def set_picking(self, on: bool) -> None:
        on = bool(on) and self._source is not None
        if on != self._picking:
            self._picking = on
            self.pickingChanged.emit(on)

    def pick_neutral(self, linear: np.ndarray) -> bool:
        """Set the white balance that makes these linear pixels grey, and end picking. A spot that cannot be
        measured changes nothing: ``pickRefused`` says why and picking goes on."""
        try:
            temp, tint = grademod.neutral_shift(linear)
        except grademod.UnusableSpot as exc:
            self.pickRefused.emit(str(exc))
            return False
        self.set_white_balance(temp=temp, tint=tint)
        self.set_picking(False)
        return True

    def set_lens(self, lens: LensSettings) -> None:
        """Set the lens correction (undo, saving and the signals work as for the sliders)."""
        self.update(lens=lens)

    @property
    def lens_profile(self) -> LensProfile | None:
        """The current photo's lens profile: the one in use, else what its file holds, else what ``find_lens`` or
        ``choose_lens`` found; None without one."""
        if self._settings.lens.profile is not None:
            return self._settings.lens.profile
        if not self._own_profile:
            self._own_profile = (lensprofile.read(self._photo),)
        return self._own_profile[0]

    def find_lens(self) -> lensfun.Match | None:
        """What Lensfun says of the current photo's lens; None when it is not asked: the photo's own file has a profile,
        or it is no RAW photo, or only its preview is here. The first call opens the index, so ask only when
        the answer is shown or used."""
        profile = self.lens_profile
        if profile is not None and profile.source != lensprofile.LENSFUN:
            return None
        if self._match is None:
            self._shot = lensfun.shot_of(self._photo)
            if self._shot is None:
                return None
            self._match = lensfun.find(self._shot)
        if profile is None:
            self._own_profile = (self._match.profile,)
        return self._match

    @property
    def shot(self) -> lensfun.Shot | None:
        """How the photo ``find_lens`` answered for was taken."""
        return self._shot

    def choose_lens(self, lens: lensfun.Lens, profile: LensProfile, remember: bool) -> None:
        """Take ``lens`` for the current photo, and with ``remember`` for every photo with this camera and lens. It
        changes the picture only when Use lens profile is on already."""
        if self._shot is None:
            return
        if remember:
            try:
                lensfun.remember(self._shot, lens)
            except OSError:
                self.saveFailed.emit(CHOICE_MESSAGE)
        self._match = lensfun.Match(lensfun.FOUND, lens, profile, (lens,), True)
        self._own_profile = (profile,)
        if self._settings.lens.profile is not None:
            self.set_lens(self._settings.lens.with_profile(profile))
        else:
            self.settingsChanged.emit(self._settings)  # nothing changed but what the tick would use

    def set_lens_profile(self, on: bool) -> None:
        """Switch Use lens profile on (nothing happens for a photo without one) or off."""
        if on:
            self.find_lens()
        profile = self.lens_profile
        self._own_profile = (profile,)  # kept, so it can come back where the file itself is not at hand
        if profile is not None:
            self.set_lens(self._settings.lens.with_profile(profile if on else None))

    def reset_effects(self) -> None:
        """Put the Effects sliders back to 0; everything else stays."""
        self.set_settings(self._settings.with_effects(EditSettings()))

    def set_settings(self, settings: EditSettings) -> None:
        settings = EditSettings.from_dict(settings.to_dict())  # clamp and round like a loaded file
        if self._photo is None or settings == self._settings:
            return
        self._preview = None  # the real settings changed: the view follows them (settingsChanged)
        self._settings = settings
        self._dirty = True
        self._timer.start()
        self.settingsChanged.emit(settings)

    def auto(self, source: Source | None = None) -> None:
        source = source or self._source
        if source is None:
            return
        small = self._lens_small(source)  # decimated: auto_settings only samples ~400 px anyway
        self.set_settings(self._settings.with_tone(develop.auto_settings(small, source.scene_referred)))

    # ---- crop, straighten, rotate, flip ------------------------------------------
    @property
    def crop(self) -> CropSettings:
        return self._settings.crop

    def image_size(self) -> tuple[int, int] | None:
        """(width, height) of the decoded photo at full resolution; None until it has been decoded."""
        return self._source.full_size if self._source is not None else None

    def set_crop(self, crop: CropSettings) -> None:
        locked_before = self.crop_locked
        self.update(crop=crop)
        if self.crop_locked != locked_before:
            self.cropLockChanged.emit(self.crop_locked)

    def _change_crop(self, change) -> None:
        size = self.image_size()
        if size is not None and self._photo is not None:
            self.set_crop(change(cropmod.constrain(self.crop, size), size))

    def set_crop_aspect(self, aspect_id: str) -> None:
        """Choose a shape from ``core.crop.ASPECTS``. Free also takes the lock off."""
        if self.image_size() is None:
            return
        locked_before = self.crop_locked
        self._free_locked = False
        self._change_crop(lambda crop, size: cropmod.with_aspect(crop, aspect_id, size))
        if self.crop_locked != locked_before:
            self.cropLockChanged.emit(self.crop_locked)

    def set_crop_angle(self, degrees: float) -> None:
        self._change_crop(lambda crop, size: cropmod.with_angle(crop, degrees, size))

    def rotate(self, quarter_turns: int) -> None:
        """Quarter turns clockwise; negative turns anticlockwise."""
        self._change_crop(lambda crop, size: cropmod.turned(crop, quarter_turns, size))

    def flip(self, vertical: bool = False) -> None:
        self._change_crop(lambda crop, size: cropmod.mirrored(crop, vertical))

    def swap_crop_orientation(self) -> None:
        """Portrait <-> landscape. The shape becomes Free with the lock on, so it keeps the new shape."""
        if self.image_size() is None:
            return
        self._free_locked = True
        self._change_crop(cropmod.swapped)
        self.cropLockChanged.emit(self.crop_locked)

    def reset_crop(self) -> None:
        """Back to the whole photo, unturned; the six sliders stay."""
        locked_before = self.crop_locked
        self._free_locked = False
        self.set_crop(CropSettings())
        if self.crop_locked != locked_before:
            self.cropLockChanged.emit(self.crop_locked)

    @property
    def crop_locked(self) -> bool:
        """True when dragging the frame keeps its shape: any shape but Free, or Free with the lock on."""
        return self.crop.aspect != cropmod.FREE or self._free_locked

    def set_crop_locked(self, on: bool) -> None:
        """Lock the frame's present shape, or unlock it (which makes the shape Free)."""
        if on == self.crop_locked:
            return
        self._free_locked = on
        if not on:
            self.update(crop=replace(self.crop, aspect=cropmod.FREE))
        self.cropLockChanged.emit(self.crop_locked)

    def crop_drag_ratio(self) -> float | None:
        """Width / height the frame must keep while it is dragged; None when it is free."""
        size = self.image_size()
        if size is None or not self.crop_locked:
            return None
        ratio = cropmod.ratio_of(self.crop.aspect, size, self.crop.turns)
        if ratio is None:
            _, _, w_px, h_px = cropmod.rect_px(self.crop, size)
            ratio = w_px / h_px
        return ratio

    def auto_straighten(self) -> straighten.Measurement | None:
        """Measure the current photo from the decoded source the view handed over and set the straighten
        angle when the measurement is sure; otherwise the photo is left as it is. Emits
        ``straightenMeasured`` either way. None when there is nothing to measure yet."""
        if self._photo is None or self._source is None:
            return None
        measurement = straighten.measure(_small_srgb(cropmod.orient(self._lens_small(self._source), self.crop)))
        if measurement.found:
            self.set_crop_angle(measurement.angle)
        self.straightenMeasured.emit(measurement)
        return measurement

    # ---- spots: Remove, Heal, Clone -------------------------------------------------
    @property
    def spots(self) -> tuple[Spot, ...]:
        return self._settings.spots

    @property
    def brush_tool(self) -> str:
        """``core.retouch.REMOVE``, ``HEAL`` or ``CLONE``."""
        return self._brush_tool

    @property
    def brush_size(self) -> int:
        """1..100, as on the Size slider."""
        return self._brush_size

    @property
    def brush_feather(self) -> int:
        """0..100, as on the Feather slider (Heal and Clone)."""
        return self._brush_feather

    @property
    def selected_spot(self) -> int | None:
        """Index into ``spots`` of the selected spot."""
        if self._selected_spot is not None and self._selected_spot >= len(self.spots):
            self._selected_spot = None  # the spots were replaced from outside (a reset, another photo)
        return self._selected_spot

    def brush_radius(self) -> float:
        """The brush radius as a fraction of the photo's longer side."""
        return retouch.radius_for(self._brush_size)

    def _set_spots(self, spots: tuple[Spot, ...]) -> None:
        self.update(spots=spots)

    def _replace_spot(self, index: int, spot: Spot) -> None:
        self._set_spots(self.spots[:index] + (spot,) + self.spots[index + 1:])

    def _computed(self, spot: Spot, seed: int = 0) -> Spot:
        """``spot`` with what its tool needs from the pixels: a source, or a fill."""
        source = self.corrected_source()
        if source is None:
            return spot
        if spot.tool == retouch.REMOVE:
            return replace(spot, source=None, fill=retouch.make_fill(source.linear, spot, seed))
        if spot.source is None:
            return replace(spot, fill=None, source=retouch.auto_source(source.linear, spot))
        return replace(spot, fill=None)

    def set_brush_tool(self, tool: str) -> None:
        """Choose the tool for the next strokes. A selected spot of another tool is let go."""
        if tool not in retouch.TOOLS or tool == self._brush_tool:
            return
        self._brush_tool = tool
        if self.selected_spot is not None and self.spots[self._selected_spot].tool != tool:
            self._selected_spot = None
        self.retouchChanged.emit()

    def set_brush_size(self, size: int) -> None:
        """Set the brush size, and the selected spot's with it."""
        size = int(min(retouch.SIZE_MAX, max(retouch.SIZE_MIN, size)))
        if size == self._brush_size:
            return
        self._brush_size = size
        index = self.selected_spot
        if index is not None:
            spot = replace(self.spots[index], radius=retouch.radius_for(size))
            if spot.tool == retouch.REMOVE:
                spot = self._computed(spot, spot.fill.seed if spot.fill is not None else 0)
            self._replace_spot(index, spot)
        self.retouchChanged.emit()

    def set_brush_feather(self, feather: int) -> None:
        """Set the feather (0..100), and the selected spot's with it. Remove has none."""
        feather = int(min(100, max(0, feather)))
        if feather == self._brush_feather:
            return
        self._brush_feather = feather
        index = self.selected_spot
        if index is not None and self.spots[index].tool != retouch.REMOVE:
            self._replace_spot(index, replace(self.spots[index], feather=feather / 100))
        self.retouchChanged.emit()

    def select_spot(self, index: int | None) -> None:
        """Select a spot (the controls then show it) or, with None, none."""
        if index is not None and not 0 <= index < len(self.spots):
            index = None
        if index == self.selected_spot:
            return
        self._selected_spot = index
        if index is not None:
            spot = self.spots[index]
            self._brush_tool, self._brush_size = spot.tool, spot.size
            if spot.tool != retouch.REMOVE:
                self._brush_feather = round(spot.feather * 100)
        self.retouchChanged.emit()

    def add_spot(self, points: list[tuple[float, float]]) -> int | None:
        """A new spot with the present brush along ``points`` (fractions of the photo's width and
        height); it becomes the selected one. Returns its index, or None when it could not be made."""
        if self._photo is None or self._source is None or not points or len(self.spots) >= retouch.MAX_SPOTS:
            return None
        spot = Spot.from_dict({"tool": self._brush_tool, "points": [list(p) for p in points],
                               "radius": self.brush_radius(), "feather": self._brush_feather / 100})
        if spot is None:
            return None
        self._set_spots(self.spots + (self._computed(spot),))
        self._selected_spot = len(self.spots) - 1
        self.retouchChanged.emit()
        return self._selected_spot

    def move_spot(self, index: int, spot: Spot, dx: float, dy: float, final: bool = True) -> None:
        """Put spot ``index`` where ``spot`` (its state when the drag began) lands after moving by
        (dx, dy) fractions of the photo. A Remove spot's fill is worked out again once the move is
        ``final``; until then the old fill travels along."""
        if not 0 <= index < len(self.spots):
            return
        moved = retouch.moved(spot, dx, dy)
        if final and moved.tool == retouch.REMOVE and moved.points != spot.points:
            moved = self._computed(moved, moved.fill.seed if moved.fill is not None else 0)
        self._replace_spot(index, moved)

    def set_spot_source(self, index: int, source: tuple[float, float]) -> None:
        """Where a Heal or Clone spot copies from, as an offset in fractions of the photo."""
        if 0 <= index < len(self.spots) and self.spots[index].tool != retouch.REMOVE:
            self._replace_spot(index, replace(self.spots[index], source=source))

    def refill_spot(self, index: int | None = None) -> None:
        """Try again: fill a Remove spot another way."""
        index = self.selected_spot if index is None else index
        if index is None or not 0 <= index < len(self.spots) or self.spots[index].tool != retouch.REMOVE:
            return
        spot = self.spots[index]
        self._replace_spot(index, self._computed(spot, (spot.fill.seed if spot.fill is not None else 0) + 1))

    def delete_spot(self, index: int | None = None) -> None:
        """Delete a spot (the selected one by default)."""
        index = self.selected_spot if index is None else index
        if index is None or not 0 <= index < len(self.spots):
            return
        self._selected_spot = None
        self._set_spots(self.spots[:index] + self.spots[index + 1:])
        self.retouchChanged.emit()

    def reset_spots(self) -> None:
        """Delete every spot of this photo; the sliders and the crop stay."""
        self._selected_spot = None
        self._set_spots(())
        self.retouchChanged.emit()

    # ---- saving -------------------------------------------------------------------
    def flush(self) -> None:
        """Write pending edits now, on top of whatever a sync brought meanwhile (``reload``)."""
        self._timer.stop()
        if not self._dirty or self._photo is None:
            return
        self.reload()
        self._dirty = False
        if self._write(self._photo, self._settings):
            self._base = self._settings

    def reload(self) -> None:
        """The current photo's settings file may have changed underneath (a sync brought another device's edit).
        With nothing unsaved the session simply takes what is on disk; with unsaved changes, each setting the
        owner changed here keeps the owner's value and every other one takes the new one from disk, so neither
        edit is lost. A file that cannot be read is left out of this (nothing is taken from it)."""
        path = self._photo
        if path is None or path in self._unsaved or self._base is None:
            return
        disk = _on_disk(path)
        if disk is None or disk == self._base:
            return
        mine, base = self._settings, self._base
        if self._dirty:
            merged = _changes_onto(disk, mine, base)
            # the white balance is set apart from the rest of the grade, so neither takes the other with it
            merged = replace(merged, grade=_changes_onto(disk.grade, mine.grade, base.grade))
        else:
            merged = disk
        self._base = disk
        if merged != mine:
            self._settings = merged
            self._selected_spot = None if merged.spots != mine.spots else self._selected_spot
            self.settingsChanged.emit(merged)
            self.retouchChanged.emit()

    def _write(self, path: Path, settings: EditSettings) -> bool:
        if not self.persist:
            return False
        try:
            sidecar.save_edits(path, settings)
        except OSError as exc:
            self._unsaved[path] = settings
            if path not in self._notified:
                self._notified.add(path)
                # a settings file that cannot be read is left as it is, whatever the folder allows
                self.saveFailed.emit(UNREADABLE_MESSAGE if isinstance(exc, sidecar.SidecarError) else READ_ONLY_MESSAGE)
            return False
        self._unsaved.pop(path, None)
        self.editsSaved.emit(path)
        return True

    def shutdown(self) -> None:
        self.flush()

    # ---- other photos (batches) ------------------------------------------------------------
    def settings_of(self, path: Path) -> EditSettings:
        """The edits of any photo: the live ones for the current photo, the saved ones for the rest."""
        path = Path(path)
        return self._settings if path == self._photo else self._saved_settings(path)

    def apply_to(self, path: Path, settings: EditSettings) -> None:
        """Give the photo at ``path`` these settings and save them at once. The photo being edited goes
        through the session, so the view and the unsaved state stay in step; the others are written to
        their sidecars (``editsSaved`` then tells the grid to refresh the thumbnail)."""
        path = Path(path)
        if path == self._photo:
            self.set_settings(settings)
            self.flush()
        else:
            self._write(path, EditSettings.from_dict(settings.to_dict()))

    # ---- copy and paste ---------------------------------------------------------------
    def copy(self, path: Path | None = None) -> None:
        """Remember the edits of the current photo, or of the photo at ``path`` (read from its sidecar).
        Only the sliders and the lens correction are pasted later; the crop and the spots are not."""
        if path is None or Path(path) == self._photo:
            self._clipboard = self._settings
        else:
            self._clipboard = self._saved_settings(Path(path))
        self.clipboardChanged.emit()

    def can_paste(self) -> bool:
        return self._clipboard is not None

    def paste(self, paths: list[Path]) -> None:
        """Apply the copied Light and Effects sliders and the lens correction to every photo in ``paths``; each
        photo keeps its own crop and spots."""
        if self._clipboard is None:
            return
        for path in map(Path, paths):
            settings, profile = self.settings_of(path), None
            if self._clipboard.lens.profile is not None:
                profile = settings.lens.profile or lensprofile.read(path) or lensfun.for_photo(path)
            settings = settings.with_look(self._clipboard, profile)
            if path == self._photo:
                self.set_settings(settings)
                self.flush()
            else:
                self._write(path, settings)


def _changes_onto(disk, mine, base):
    """``disk`` with every field in which ``mine`` differs from ``base``."""
    return replace(disk, **{f.name: getattr(mine, f.name) for f in fields(mine)
                            if getattr(mine, f.name) != getattr(base, f.name)})


def _on_disk(photo: Path) -> EditSettings | None:
    """The edits in the photo's settings file as they are now; default settings when there is no file; None when
    it is there but cannot be read (then nothing is taken from it)."""
    try:
        data = sidecar._read_strict(photo)
    except OSError:
        return None
    edits = data.get("edits")
    return EditSettings.from_dict(edits) if isinstance(edits, dict) else EditSettings()


def _small_srgb(linear: np.ndarray, long_side: int = 1800) -> np.ndarray:
    """A decimated 8-bit sRGB copy of a linear 16-bit picture, small enough to measure quickly."""
    step = max(1, max(linear.shape[:2]) // long_side)
    small = linear[::step, ::step].astype(np.float32) / 65535.0
    srgb = np.where(small <= 0.0031308, small * 12.92, 1.055 * np.power(small, 1 / 2.4) - 0.055)
    return np.ascontiguousarray((np.clip(srgb, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8))
