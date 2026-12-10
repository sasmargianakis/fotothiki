"""People: the faces in the photos, the names the user gave them, and the look through the library.

``PeopleManager`` is what the widgets talk to. It owns this computer's record of found faces
(``core.faceindex``), looks at photos on worker threads, guesses who the unnamed faces are
(``core.facematch``) and writes every name, refusal and hidden frame to the photo's sidecar
(``core.facetags``), so they travel with the photo. It never moves or deletes a photo.

The look through the library starts when the user presses Start and is remembered: once started it
goes on by itself after the app is opened again, until every photo was looked at, and later picks up new
photos. A photo opened with the People tool is looked at straight away, whatever the state of that.
"""

from __future__ import annotations

import io
import os
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage

from .core import faceindex, facematch, faces, facetags, library, otherscan
from .core.faceindex import FaceIndex
from .core.faces import Box
from .core.facematch import Guess, PersonPhotos
from .core.facetags import FaceTag
from .core.library import PhotoInfo
from .core.paths import cache_dir
from .relay_guard import RelayGuard
from .state import AppState

INDEX_FILE = "faces.sqlite"
PASS_DEBOUNCE_MS = 4000
GUESS_WHILE_LOOKING_MS = 15000  # how often the guesses are worked out again while the look goes on
PROGRESS_MS = 500
SYNC_FACES_MAX = 20000  # up to this many faces the guesses are worked out at once, on the spot
AVATAR_PX = 96
SHUTDOWN_WAIT = 15.0
OTHER_SCAN_DIR = "other-scan"  # next to the record: where the other computer's record is fetched to
OTHER_PROGRESS_S = 0.1  # the progress of the fetch is told at most this often


@dataclass(frozen=True)
class PersonSummary:
    name: str
    photos: int  # with a face named as this person
    to_check: int  # more, with a face guessed to be this person


@dataclass(frozen=True)
class FaceView:
    """A face of a photo as the People tool shows it."""

    id: int
    box: Box  # fractions of the upright, uncropped photo
    name: str  # "" when nobody named it
    guess: str  # for an unnamed face: who it looks like, or ""
    guess_score: float
    manual: bool  # drawn by the user


class _Relay(QObject):
    looked = Signal(str, bool)  # path, it was asked for (not part of the look through the library)
    planned = Signal(int, object, int, object)  # pass number, [PhotoInfo] to look at, photos seen, folders
    guessed = Signal(int, object, object)  # generation, {face id: Guess}, {name: PersonPhotos}
    avatar = Signal(str)
    pictures = Signal(str, object)  # path, {face id: JPEG bytes}
    added = Signal(str)  # a drawn face was recorded for this path
    other_progress = Signal(int, int, int)  # run, bytes so far, bytes in all
    other_comparing = Signal(int)  # run
    other_compared = Signal(int, object)  # run, Comparison
    other_taken = Signal(int, int)  # run, photos taken over
    other_error = Signal(int, str, str)  # run, code, sentence


def _photo_info(path: Path) -> PhotoInfo | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return PhotoInfo(path, path.stem, library.format_label(path), st.st_mtime_ns, st.st_size)


class PeopleManager(QObject):
    changed = Signal()  # the people, their counts or the guesses changed
    scanChanged = Signal()  # the look through the library started, stopped or moved on
    facesChanged = Signal(object)  # Path: this photo's faces were found, or one of them changed
    avatarChanged = Signal(str)  # the small picture of this person is ready
    facePicturesChanged = Signal(object)  # Path: the small pictures of this photo's faces are ready
    failed = Signal(str)  # a name could not be written next to its photo: why
    otherScanChanged = Signal()  # the offer to use the other computer's scan, its state or its progress changed
    otherScanReady = Signal(object)  # Comparison: ask the user
    otherScanFailed = Signal(str, str)  # code, sentence for the user

    def __init__(self, state: AppState, parent: QObject | None = None, index_file: Path | None = None,
                 look: Callable[[FaceIndex, object, PhotoInfo], bool] | None = None,
                 engine: Callable[[], object] | None = None, problem: Callable[[], str] | None = None,
                 workers: int | None = None, auto_start: bool = True, other=otherscan):
        super().__init__(parent)
        self._state = state
        self._other = other
        self._source_provider: Callable[[], otherscan.Source | None] = lambda: None
        self._other_state = ""  # "", "fetching", "comparing", "ready" or "taking"
        self._other_progress = (0, 0)
        self._other_note = ""
        self._other_run = 0  # goes up with every fetch and every cancel; results of older runs are dropped
        self._other_cancel = threading.Event()
        self._other_source: otherscan.Source | None = None
        self._other_file: Path | None = None
        self._other_comparison: otherscan.Comparison | None = None
        self._index_file = Path(index_file) if index_file is not None else cache_dir() / INDEX_FILE
        self.index = FaceIndex(self._index_file)
        self._look = look or faceindex.look
        self._engine = engine or faces.engine
        self._problem = (problem or faces.problem)()
        self._worker_count = workers or min(4, max(1, (os.cpu_count() or 2) // 4))

        self._guesses: dict[int, Guess] = {}
        self._by_person: dict[str, PersonPhotos] = {}
        self._guess_generation = 0
        self._avatars: dict[str, QImage] = {}
        self._avatar_pending: set[str] = set()
        self._pictures: dict[int, QImage] = {}  # small pictures of faces, for the People panel
        self._pictures_pending: set[str] = set()

        # the queues, shared with the workers under one condition
        self._cond = threading.Condition()
        self._urgent: deque[PhotoInfo] = deque()
        self._background: deque[PhotoInfo] = deque()
        self._queued: set[str] = set()  # paths in either queue or being looked at
        self._paused = True
        self._stop = False
        self._threads: list[threading.Thread] = []
        self._side_threads: list[threading.Thread] = []

        self._pass = 0  # goes up with every pass that is planned; older plans are dropped
        self._outstanding = 0  # photos handed to the workers whose result has not come back yet
        self._guessing = False  # the guesses are being worked out on a thread
        self._planning = False
        self._planned_once = False
        # a pass asked for while one is being planned, and one waiting for the debounce: (wanted, folders),
        # where folders None means everywhere
        self._again: tuple[bool, list[Path] | None] = (False, None)
        self._wanted: tuple[bool, list[Path] | None] = (False, None)
        self._total = 0
        self._done = 0
        self._last_folder = ""
        self._rate_start: tuple[float, int] | None = None
        self._closed = False

        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.looked.connect(self._on_looked)
        self._relay.planned.connect(self._on_planned)
        self._relay.guessed.connect(self._on_guessed)
        self._relay.avatar.connect(self._on_avatar)
        self._relay.added.connect(self._on_added)
        self._relay.pictures.connect(self._on_pictures)
        self._relay.other_progress.connect(self._on_other_progress)
        self._relay.other_comparing.connect(self._on_other_comparing)
        self._relay.other_compared.connect(self._on_other_compared)
        self._relay.other_taken.connect(self._on_other_taken)
        self._relay.other_error.connect(self._on_other_error)

        self._pass_timer = QTimer(self)
        self._pass_timer.setSingleShot(True)
        self._pass_timer.setInterval(PASS_DEBOUNCE_MS)
        self._pass_timer.timeout.connect(self._start_wanted_pass)
        self._guess_timer = QTimer(self)
        self._guess_timer.setSingleShot(True)
        self._guess_timer.timeout.connect(lambda: self._recompute(sync=False))
        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.setInterval(PROGRESS_MS)
        self._progress_timer.timeout.connect(self.scanChanged)

        state.folderMoved.connect(self._on_folder_moved)
        state.foldersChanged.connect(lambda: self._want_pass(None))
        state.folderRefreshed.connect(lambda: self._want_pass(None))
        state.rootsChanged.connect(lambda: self._want_pass(None))
        state.folderChanged.connect(lambda folder: self._want_pass([folder]) if folder is not None else None)

        self._recompute(sync=True)
        if auto_start and state.people_scan_pref() == "on" and not self._problem:
            self._paused = False
            self._want_pass(None)

    # ---- can it work here -------------------------------------------------------------------
    def problem(self) -> str:
        """Why faces cannot be looked for on this computer; "" when they can."""
        return self._problem

    # ---- people ------------------------------------------------------------------------------
    def people(self) -> list[PersonSummary]:
        return [PersonSummary(name, len(p.confirmed), len(p.guesses))
                for name, p in sorted(self._by_person.items(), key=lambda item: item[0].casefold())
                if p.confirmed]

    def names(self) -> list[str]:
        return [p.name for p in self.people()]

    def person_photos(self, name: str) -> PersonPhotos:
        return self._by_person.get(name) or PersonPhotos()

    def canonical(self, name: str) -> str:
        """``name`` tidied; the spelling of the person already known by it, if there is one."""
        name = facetags.clean_name(name)
        return next((known for known in self._by_person if facetags.same_name(known, name)), name)

    def avatar(self, name: str) -> QImage | None:
        """A small picture of the person's face; None until it is made (``avatarChanged`` says when)."""
        image = self._avatars.get(name)
        if image is not None:
            return image
        data = self.index.avatar(name)
        if data:
            image = QImage.fromData(data)
            if not image.isNull():
                self._avatars[name] = image
                return image
        if name not in self._avatar_pending and not self._closed:
            self._avatar_pending.add(name)
            self._side(lambda: self._make_avatar(name))
        return None

    def _make_avatar(self, name: str) -> None:
        row = self.index.best_face(name)
        if row is None:
            return
        try:
            picture = faces.face_crop(faces.load_image(row.photo), row.box, AVATAR_PX)
        except Exception:
            return
        buffer = io.BytesIO()
        picture.save(buffer, "JPEG", quality=88)
        self.index.set_avatar(name, row.id, buffer.getvalue())
        self._guard.emit("avatar", name)

    def face_picture(self, face_id: int) -> QImage | None:
        """A small square picture of one face; None until it is made (``facePicturesChanged`` says when,
        with the photo's path)."""
        image = self._pictures.get(face_id)
        if image is not None:
            return image
        row = self.index.face(face_id)
        if row is None or self._closed or str(row.photo) in self._pictures_pending:
            return None
        self._pictures_pending.add(str(row.photo))
        path = row.photo

        def work() -> None:
            made: dict[int, bytes] = {}
            try:
                image = faces.load_image(path)
                for face in self.index.faces(path):
                    buffer = io.BytesIO()
                    faces.face_crop(image, face.box, AVATAR_PX).save(buffer, "JPEG", quality=88)
                    made[face.id] = buffer.getvalue()
            finally:
                self._guard.emit("pictures", str(path), made)

        self._side(work)
        return None

    def _on_pictures(self, path: str, made: dict) -> None:
        self._pictures_pending.discard(path)
        if len(self._pictures) > 400:
            self._pictures.clear()
        for face_id, data in made.items():
            image = QImage.fromData(data)
            if not image.isNull():
                self._pictures[face_id] = image
        if made:
            self.facePicturesChanged.emit(Path(path))

    def _on_avatar(self, name: str) -> None:
        self._avatar_pending.discard(name)
        self.avatarChanged.emit(name)

    # ---- the faces of one photo ---------------------------------------------------------------
    def photo_state(self, path: Path) -> str:
        """"ready" (looked at), "looking" (being looked at now) or "unknown"."""
        with self._cond:
            if str(path) in self._queued:
                return "looking"
        return "unknown" if self.index.tags_stamp(path) is None else "ready"

    def request(self, path: Path) -> None:
        """Look at this photo now, ahead of everything else (the People tool opened on it)."""
        path = Path(path)
        if self._problem or self._closed or self.index.tags_stamp(path) is not None:
            return
        photo = _photo_info(path)
        if photo is None:
            return
        with self._cond:
            if str(path) in self._queued:
                try:  # already waiting in the look through the library: move it to the front
                    self._background.remove(next(p for p in self._background if p.path == path))
                except StopIteration:
                    return  # being looked at
            else:
                self._outstanding += 1
            self._queued.add(str(path))
            self._urgent.append(photo)
            self._cond.notify()
        self._ensure_workers()

    def faces(self, path: Path) -> list[FaceView]:
        """The faces of a photo that have a frame (the hidden ones are left out), biggest first."""
        views = []
        for row in self.index.faces(path):
            guess = self._guesses.get(row.id) if not row.name else None
            views.append(FaceView(row.id, row.box, row.name, guess.name if guess else "",
                                  guess.score if guess else 0.0, row.manual))
        return views

    # ---- what the user says about a face (each is written to the photo's sidecar) -------------
    def name_face(self, face_id: int, name: str) -> None:
        row = self.index.face(face_id)
        name = self.canonical(name)
        if row is None or not name:
            return
        rejected = tuple(n for n in row.rejected if not facetags.same_name(n, name))
        self.index.set_face(face_id, name, rejected, False)
        self._after_edit([row.photo])

    def clear_face(self, face_id: int) -> None:
        """Take the name off a face. A frame the user drew goes with it."""
        row = self.index.face(face_id)
        if row is None:
            return
        if row.manual:
            self.index.remove_face(face_id)
        else:
            self.index.set_face(face_id, "", row.rejected, row.hidden)
        self._after_edit([row.photo])

    def hide_face(self, face_id: int) -> None:
        """Not a face, or nobody to name: no frame from now on."""
        row = self.index.face(face_id)
        if row is None:
            return
        if row.manual:
            self.index.remove_face(face_id)
        else:
            self.index.set_face(face_id, "", row.rejected, True)
        self._after_edit([row.photo])

    def reject_face(self, face_id: int, name: str) -> None:
        """This face is not ``name``: never guessed as them again (and no longer named as them)."""
        row = self.index.face(face_id)
        if row is None or not name:
            return
        self._reject(row, name)
        self._after_edit([row.photo])

    def _reject(self, row: faceindex.FaceRow, name: str) -> None:
        rejected = tuple(dict.fromkeys((*row.rejected, name)))
        self.index.set_face(row.id, "" if facetags.same_name(row.name, name) else row.name, rejected, row.hidden)

    def confirm_photos(self, paths: list[Path], name: str) -> None:
        """Yes: in these photos, the faces guessed to be ``name`` are ``name``."""
        touched = []
        for path in paths:
            for row in self.index.faces(path):
                guess = self._guesses.get(row.id)
                if not row.name and guess is not None and guess.name == name:
                    self.index.set_face(row.id, name, row.rejected, False)
                    touched.append(row.photo)
        self._after_edit(touched)

    def reject_photos(self, paths: list[Path], name: str) -> None:
        """No: in these photos, the faces guessed or named as ``name`` are not ``name``."""
        touched = []
        for path in paths:
            for row in self.index.faces(path):
                guess = self._guesses.get(row.id)
                if facetags.same_name(row.name, name) or (not row.name and guess is not None
                                                          and guess.name == name):
                    self._reject(row, name)
                    touched.append(row.photo)
        self._after_edit(touched)

    def add_face(self, path: Path, box: Box, name: str = "") -> None:
        """A frame the user drew around a face that was not found. The work is done off the UI thread;
        ``facesChanged`` tells when it is there."""
        path = Path(path)
        if self._problem or self._closed:
            return
        name = self.canonical(name) if name else ""
        box = tuple(float(min(1.0, max(0.0, v))) for v in box)

        def work() -> None:
            try:
                if self.index.tags_stamp(path) is None:
                    photo = _photo_info(path)
                    if photo is None or not self._look(self.index, self._engine(), photo):
                        return
                face = self._engine().face_at(faces.load_image(path), box)
                self.index.add_face(path, face, FaceTag(box, name, manual=True))
            except Exception:
                return
            self._guard.emit("added", str(path))

        self._side(work)

    def _on_added(self, path: str) -> None:
        self._after_edit([Path(path)])

    def rename_person(self, old: str, new: str) -> None:
        """Call ``old`` ``new`` from now on. When ``new`` is someone else's name, the two become one person."""
        new = self.canonical(new)
        if not new or new == old:
            return
        touched = self.index.rename_person(old, new)
        self._avatars.pop(old, None)
        self._state.person_renamed(old, new)
        self._after_edit(touched)

    def forget_person(self, name: str) -> None:
        """Take this name off every face. The photos are not touched."""
        touched = self.index.photos_named(name)
        for path in touched:
            for row in self.index.faces(path, hidden=True):
                if row.name == name:
                    if row.manual:
                        self.index.remove_face(row.id)
                    else:
                        self.index.set_face(row.id, "", row.rejected, row.hidden)
        self._avatars.pop(name, None)
        if self._state.person == name:
            self._state.close_person()
        self._after_edit(touched)

    def _after_edit(self, paths: list[Path]) -> None:
        paths = list(dict.fromkeys(paths))
        problem = ""
        for path in paths:
            try:
                facetags.save(path, self.index.tags(path))
            except OSError as exc:
                problem = exc.strerror or str(exc)
            self.index.set_tags_stamp(path, facetags.tags_mtime_ns(path))
        self._recompute(sync=True)
        for path in paths:
            self.facesChanged.emit(path)
        if problem:
            self.failed.emit(problem)

    # ---- files that moved or went ---------------------------------------------------------------
    def photos_moved(self, pairs: list[tuple[Path, Path]]) -> None:
        """The app moved or renamed photos: their faces follow, nothing is looked at again."""
        if pairs:
            self.index.relink([(Path(a), Path(b)) for a, b in pairs])
            self._recompute(sync=True)

    def photos_gone(self, paths) -> None:
        paths = list(paths)
        if paths:
            self.index.forget(paths)
            self._recompute(sync=True)

    def _on_folder_moved(self, old: Path, new: Path) -> None:
        self.index.relink_folder(Path(old), Path(new))
        self._recompute(sync=True)

    # ---- guesses ----------------------------------------------------------------------------------
    def _recompute(self, sync: bool) -> None:
        """Work out again who the unnamed faces are. On the spot for a small library when ``sync``;
        otherwise on a thread (``changed`` follows)."""
        if self._closed:
            return
        self._guess_timer.stop()
        self._guess_generation += 1
        generation = self._guess_generation
        snapshot = self.index.snapshot()
        if sync and len(snapshot.ids) <= SYNC_FACES_MAX:
            found = facematch.guesses(snapshot)
            self._on_guessed(generation, found, facematch.photos_by_person(snapshot, found))
            return

        def work() -> None:
            found = facematch.guesses(snapshot)
            self._guard.emit("guessed", generation, found, facematch.photos_by_person(snapshot, found))

        self._guessing = True
        self._side(work)

    def _on_guessed(self, generation: int, found: dict, by_person: dict) -> None:
        if generation != self._guess_generation:
            return
        self._guessing = False
        self._guesses, self._by_person = found, by_person
        self.changed.emit()

    def _side(self, work: Callable[[], None]) -> None:
        def run() -> None:
            try:
                work()
            except Exception:  # the record was closed under it (the app is quitting), or a photo went
                pass

        self._side_threads = [t for t in self._side_threads if t.is_alive()]
        thread = threading.Thread(target=run, name="fotothiki-people", daemon=True)
        self._side_threads.append(thread)
        thread.start()

    # ---- the look through the library ---------------------------------------------------------------
    @property
    def scan_state(self) -> str:
        """"unavailable" (see :meth:`problem`), "off" (never started), "running", "paused" or "done"."""
        if self._problem:
            return "unavailable"
        pref = self._state.people_scan_pref()
        if pref == "":
            return "off"
        if pref == "paused":
            return "paused"
        if self._planning or not self._planned_once or self._outstanding:
            return "running"
        return "done"

    @property
    def scan_progress(self) -> tuple[int, int]:
        """(photos looked at, photos in the library as last counted)."""
        return self._done, self._total

    @property
    def scan_folder(self) -> str:
        """The folder of the photo looked at last, for the progress line."""
        return self._last_folder

    @property
    def seconds_left(self) -> float | None:
        if self._rate_start is None or self._done >= self._total:
            return None
        elapsed = time.monotonic() - self._rate_start[0]
        looked = self._done - self._rate_start[1]
        if elapsed < 5 or looked < 8:
            return None
        return (self._total - self._done) * elapsed / looked

    def start_scan(self) -> None:
        """Start (or go on with) looking at every photo of the mapped folders."""
        if self._problem or self._closed:
            return
        self._state.set_people_scan_pref("on")
        with self._cond:
            self._paused = False
            self._cond.notify_all()
        self._rate_start = None
        self._start_pass(None)
        self.scanChanged.emit()

    def pause_scan(self) -> None:
        if self._state.people_scan_pref() != "on":
            return
        self._state.set_people_scan_pref("paused")
        with self._cond:
            self._paused = True
        self._rate_start = None
        self.scanChanged.emit()

    def _want_pass(self, folders: list[Path] | None) -> None:
        """Ask for a quiet look at what is new: everywhere (None) or below ``folders``. Asks close together
        are merged."""
        if self._closed or self._problem or self._state.people_scan_pref() != "on":
            return
        self._wanted = (True, self._merged(self._wanted, folders))
        self._pass_timer.start()

    @staticmethod
    def _merged(waiting: tuple[bool, list[Path] | None], folders: list[Path] | None) -> list[Path] | None:
        """The folders of two asks as one; None (everywhere) wins."""
        wanted, before = waiting
        if not wanted:
            return None if folders is None else list(folders)
        if folders is None or before is None:
            return None
        return [*before, *folders]

    def _start_wanted_pass(self) -> None:
        folders = self._wanted[1]
        self._wanted = (False, None)
        self._start_pass(folders)

    def _start_pass(self, folders: list[Path] | None) -> None:
        """Find out, off the UI thread, which photos still have to be looked at."""
        if self._closed or self._problem:
            return
        state = self._state
        if folders is None:
            folders = [root for root in state.roots if state.root_available(root)]
            everything = True
        else:
            folders = [f for f in dict.fromkeys(folders) if state.folder_available(f)]
            everything = False
        if self._planning:
            self._again = (True, self._merged(self._again, None if everything else folders))
            return
        self._planning = True
        self._pass += 1
        number = self._pass
        index = self.index
        stop = lambda: self._stop  # noqa: E731

        def work() -> None:
            todo: list[PhotoInfo] = []
            seen = 0
            try:
                photos: list[PhotoInfo] = []
                listed: list[tuple[Path, set[str]]] = []
                for folder in folders:
                    if stop():
                        return
                    below = library.scan_photos(folder, recursive=True)
                    if below:  # an empty answer may be a drive that just went: forget nothing then
                        listed.append((folder, {str(p.path) for p in below}))
                    photos.extend(below)
                seen = len(photos)
                files = index.files()
                for photo in photos:
                    if stop():
                        return
                    record = files.get(str(photo.path))
                    if record is not None and record[0] == photo.size and record[1] == photo.mtime_ns:
                        tags_ns = facetags.tags_mtime_ns(photo.path)
                        if tags_ns != record[2]:  # names changed on another computer and were synced here
                            tags = facetags.load(photo.path) if tags_ns else []
                            if not index.retag(photo.path, tags, tags_ns):
                                todo.append(photo)
                    elif not index.adopt(photo.path, photo.size, photo.mtime_ns):
                        todo.append(photo)
                for folder, present in listed:  # last, so a photo that moved kept its record above
                    index.prune(present, [folder])
            finally:
                self._guard.emit("planned", number, todo, seen, folders if not everything else None)

        self._side(work)
        self.scanChanged.emit()

    def _on_planned(self, number: int, todo: list, seen: int, folders) -> None:
        self._planning = False
        self._planned_once = True
        if number == self._pass and not self._closed:
            with self._cond:
                waiting = {str(p.path) for p in self._background}
                fresh = [p for p in todo if str(p.path) not in self._queued]
                for photo in fresh:
                    self._queued.add(str(photo.path))
                    self._background.append(photo)
                self._outstanding += len(fresh)
                self._cond.notify_all()
                left = len(waiting) + len(fresh)
            if folders is None:  # a look at everything: the counts are the library's
                self._total = seen
                self._done = max(0, seen - left)
            else:
                self._total += len(fresh)
            if self._rate_start is None:
                self._rate_start = (time.monotonic(), self._done)
            if fresh:
                self._ensure_workers()
            self._recompute(sync=False)  # names that came in with a sync, photos that went
        if self._again[0]:
            again, self._again = self._again[1], (False, None)
            self._start_pass(again)
        self.scanChanged.emit()

    def _ensure_workers(self) -> None:
        if self._threads or self._closed:
            return
        for i in range(self._worker_count):
            thread = threading.Thread(target=self._worker, name=f"fotothiki-faces-{i}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._stop and not self._urgent and (self._paused or not self._background):
                    self._cond.wait()
                if self._stop:
                    return
                urgent = bool(self._urgent)
                photo = self._urgent.popleft() if urgent else self._background.popleft()
            try:
                # a plan made while another was still being worked through may name a photo twice
                if not self.index.known(photo.path, photo.size, photo.mtime_ns):
                    self._look(self.index, self._engine(), photo)
            except Exception:  # one photo that breaks the finder must not stop the rest
                try:
                    self.index.put(photo, [], facetags.tags_mtime_ns(photo.path), readable=False)
                except Exception:
                    pass
            with self._cond:
                self._queued.discard(str(photo.path))
            if not self._guard.emit("looked", str(photo.path), urgent):
                return

    def _on_looked(self, path: str, urgent: bool) -> None:
        self._outstanding = max(0, self._outstanding - 1)
        if self._closed:
            return
        if not urgent:
            self._done = min(self._total, self._done + 1)
            self._last_folder = Path(path).parent.name
        finished = not self._outstanding and not self._planning
        if finished:
            self._done = self._total
        self.facesChanged.emit(Path(path))
        if urgent or finished:
            self._recompute(sync=urgent)
        elif not self._guess_timer.isActive():
            self._guess_timer.start(GUESS_WHILE_LOOKING_MS)
        if finished:
            self.scanChanged.emit()
        elif not self._progress_timer.isActive():
            self._progress_timer.start()

    # ---- the other computer's scan -------------------------------------------------------------------
    def set_scan_source(self, provider: Callable[[], otherscan.Source | None]) -> None:
        """``provider`` says which computer Sync is set up with (None when none): asked each time it matters."""
        self._source_provider = provider
        self.otherScanChanged.emit()

    def _source(self) -> otherscan.Source | None:
        try:
            return self._source_provider()
        except Exception:
            return None

    @property
    def other_scan_name(self) -> str:
        """The other computer's name; "" when Sync has none."""
        if self._other_state and self._other_source is not None:
            return self._other_source.name
        source = self._source()
        return source.name if source is not None else ""

    @property
    def other_scan_state(self) -> str:
        """"" (nothing going on), "fetching", "comparing", "ready" (waiting for the user's yes) or "taking"."""
        return self._other_state

    @property
    def other_scan_progress(self) -> tuple[int, int]:
        """(bytes fetched, bytes in all) while fetching; (0, 0) before the size is known."""
        return self._other_progress

    @property
    def other_scan_note(self) -> str:
        """What the last take-over did, for the status block; "" when there was none (or a new try began)."""
        return self._other_note

    @property
    def other_scan_offered(self) -> bool:
        """Show the button: there is another computer, nothing else of this is going on and this computer's own
        look is not running, not done and not paused with nothing left."""
        if self._closed or self._problem or self._other_state or self._source() is None:
            return False
        mode = self.scan_state
        if mode == "off":
            return True
        return mode == "paused" and not (self._planned_once and self._done >= self._total)

    def _set_other(self, state: str | None = None, progress: tuple[int, int] | None = None) -> None:
        if state is not None:
            self._other_state = state
        if progress is not None:
            self._other_progress = progress
        self.otherScanChanged.emit()

    def _other_folder(self) -> Path:
        return self._index_file.parent / OTHER_SCAN_DIR

    def _drop_other_files(self) -> None:
        shutil.rmtree(self._other_folder(), ignore_errors=True)
        self._other_file = None
        self._other_comparison = None

    def fetch_other_scan(self) -> None:
        """Get the other computer's record and compare it with the photos here. ``otherScanReady`` follows (or
        ``otherScanFailed``)."""
        if not self.other_scan_offered:
            return
        source = self._source()
        state = self._state
        roots = [root for root in state.roots if state.root_available(root)]
        self._other_source = source
        self._other_note = ""
        self._other_run += 1
        run = self._other_run
        cancel = self._other_cancel = threading.Event()
        self._drop_other_files()
        # a folder of this run's own: a cancelled run that is still ending cannot remove this one's files
        folder = self._other_folder() / str(run)
        self._set_other("fetching", (0, 0))
        index, other = self.index, self._other
        guard = self._guard

        def work() -> None:
            last = [0.0]

            def on_progress(done: int, total: int) -> None:
                now = time.monotonic()
                if now - last[0] >= OTHER_PROGRESS_S or (total and done >= total):
                    last[0] = now
                    guard.emit("other_progress", run, int(done), int(total))

            try:
                folder.mkdir(parents=True, exist_ok=True)
                file, remote_library = other.download(source, folder, on_progress=on_progress, cancel=cancel)
                if cancel.is_set():
                    return
                guard.emit("other_comparing", run)
                photos: list[PhotoInfo] = []
                for root in roots:
                    photos.extend(library.scan_photos(root, recursive=True))
                if cancel.is_set():
                    return
                comparison = other.compare(file, photos, index.files(), source.local_library, remote_library)
                guard.emit("other_compared", run, (file, comparison))
            except otherscan.OtherScanError as exc:
                guard.emit("other_error", run, exc.code, exc.message)
            except Exception:
                guard.emit("other_error", run, "damaged", other.sentence("damaged", source.name))

        self._side(work)

    def _current(self, run: int) -> bool:
        return run == self._other_run and not self._closed

    def _on_other_progress(self, run: int, done: int, total: int) -> None:
        if self._current(run) and self._other_state == "fetching":
            self._set_other(progress=(done, total))

    def _on_other_comparing(self, run: int) -> None:
        if self._current(run) and self._other_state == "fetching":
            self._set_other("comparing")

    def _on_other_compared(self, run: int, result: tuple) -> None:
        if not self._current(run):
            return
        file, comparison = result
        name = self.other_scan_name
        if comparison.same == 0:
            if comparison.already > 0:
                text = f"This computer has already looked at every photo {name} has."
            else:
                text = f"None of the photos {name} has looked at are on this computer. Sync the two first."
            self._fail_other("nothing", text)
            return
        self._other_file, self._other_comparison = file, comparison
        self._set_other("ready")
        self.otherScanReady.emit(comparison)

    def _on_other_error(self, run: int, code: str, message: str) -> None:
        if not self._current(run):
            return
        if code == otherscan.CANCELLED:
            self._drop_other_files()
            self._set_other("")
            return
        self._fail_other(code, message)

    def _fail_other(self, code: str, message: str) -> None:
        self._drop_other_files()
        self._set_other("", (0, 0))
        self.otherScanFailed.emit(code, message)

    def cancel_other_scan(self) -> None:
        """Stop fetching or comparing, or say no to what was found: back to nothing going on."""
        if not self._other_state or self._other_state == "taking":
            return
        self._other_cancel.set()
        self._other_run += 1  # whatever the thread still reports is dropped
        self._drop_other_files()
        self._set_other("", (0, 0))

    def use_other_scan(self) -> None:
        """Yes: take over what was found. This computer's own look then goes on with whatever is left."""
        if self._other_state != "ready" or self._other_file is None or self._other_comparison is None:
            return
        file, comparison, other, index = self._other_file, self._other_comparison, self._other, self.index
        name = self.other_scan_name
        run = self._other_run
        self._set_other("taking")

        def work() -> None:
            try:
                count = other.take_over(index, file, comparison)
                self._guard.emit("other_taken", run, int(count))
            except Exception:
                self._guard.emit("other_error", run, "damaged", other.sentence("damaged", name))

        self._side(work)

    def _on_other_taken(self, run: int, count: int) -> None:
        if not self._current(run) or self._other_state != "taking":
            return
        noun = "photo" if count == 1 else "photos"
        self._other_note = f"{count:,} {noun} taken over from {self.other_scan_name}'s scan"
        self._drop_other_files()
        self._other_state = ""
        self._other_progress = (0, 0)
        self._recompute(sync=False)
        self.changed.emit()
        self.start_scan()  # the own look carries on with what is left (and is remembered as started)
        self.otherScanChanged.emit()

    def busy(self) -> bool:
        """True while something is being looked at or worked out (tests wait for this to end)."""
        return bool(self._outstanding or self._guessing or self._planning or self._pass_timer.isActive()
                    or self._avatar_pending or self._pictures_pending
                    or self._other_state in ("fetching", "comparing", "taking")
                    or any(t.is_alive() for t in self._side_threads))

    # ---- shutdown -----------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Stop looking (the photo in hand is finished) and wait for the workers."""
        if self._closed:
            return
        self._closed = True
        for timer in (self._pass_timer, self._guess_timer, self._progress_timer):
            timer.stop()
        self._other_cancel.set()
        self._drop_other_files()
        with self._cond:
            self._stop = True
            self._urgent.clear()
            self._background.clear()
            self._cond.notify_all()
        self._guard.close()
        deadline = time.monotonic() + SHUTDOWN_WAIT
        for thread in [*self._threads, *self._side_threads]:
            thread.join(max(0.1, deadline - time.monotonic()))
        self.index.close()
