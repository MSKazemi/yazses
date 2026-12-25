"""The camera on/off switch: one runtime state for every camera feature (#922, #924).

A webcam is a single exclusive device on most systems. A feature that holds it
blocks every other application, so the user needs one switch that releases the
device *now*, without editing config and without restarting, and that leaves
voice dictation untouched. This module is that switch, and nothing else.

It is a runtime state, not a config key: nothing here is persisted, and the daemon
always starts with the camera ON (the existing behaviour for anyone who enabled a
camera feature). A camera feature that is not enabled never registers, so
switching a camera "on" never starts something the user did not opt into.

A **covered** camera (a privacy shutter, #923) is a second, separate reason to hold
nothing: :meth:`CameraSwitch.cover` releases the owners of one camera index and
:meth:`CameraSwitch.uncover` gives it back, without touching the user's ON/OFF
state. Only ``perception/coverwatch.py`` calls them, and every user transition
(on, off, use) forgets the covered verdict, so ``camera on`` is also "look again". A
camera can also be released only to *check* it (``cover(..., confirmed=False)``), which
is not reported as covered until :meth:`CameraSwitch.confirm`; and a covered camera that
can no longer be read is marked with :meth:`CameraSwitch.set_unreadable`.

A cover is a verdict about a camera, while owners open an index, and a replug moves cameras
between indexes. Given :meth:`CameraSwitch.set_identity`, each cover remembers who was listed
at the owners' indexes, and while :meth:`CameraSwitch.same_camera` says that changed,
:meth:`CameraSwitch.uncover`, :meth:`CameraSwitch.prepare_probe` and
:meth:`CameraSwitch.restore` do not open it (#924). The camera
is not followed to another index: that is left to ``camera on``. An index nobody could be
named at when the cover began is judged by the index alone.

A **withheld** owner (#1017) is a third reason: :meth:`CameraSwitch.withhold` releases named
owners for ``handsfree pause`` with the global stop off, and :meth:`CameraSwitch.restore` ends
that. The three reasons are independent: an owner holds its camera only while the switch is ON,
its camera is not covered and it is not withheld, so ``camera on`` does not undo a hands-free
pause and ``handsfree resume`` does not undo ``camera off``.

Pure: no OpenCV, no threads, no I/O. Each camera owner registers a
:class:`CameraConsumer` -- how to let go of the device, how to take it back, and
who holds it right now -- and the switch drives them. A consumer that raises is
contained and reported; one failing never stops the others, and nothing here can
reach the dictation path.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

__all__ = ["BeforeOpen", "CameraConsumer", "CameraStatus", "CameraSwitch", "Identify"]

log = logging.getLogger(__name__)

#: ``hook(index, may_move)`` -> None, or ``(index, active)`` to point the owners at.
#: See :meth:`CameraSwitch.set_before_open`.
BeforeOpen = Callable[[int | None, bool], "tuple[int, dict[str, object] | None] | None"]

#: Camera index -> who is listed there now, or None where that cannot be told.
Identify = Callable[[int], "str | None"]

#: Shown, and logged once, while an index no longer holds the camera a cover knew there.
_ELSEWHERE_NOTE = (
    "Camera index {index} no longer holds the camera listed there when a cover was detected "
    "(it is another one, or none can be identified). YazSes does not open it until that camera "
    "is back; `yazses camera on` opens the cameras as they are now."
)

#: Longest failure reason kept; a camera error is a sentence, not a payload.
_MAX_REASON = 200

#: Longest :meth:`CameraSwitch.end_probes` waits for a probe's check in progress.
_END_PROBES_WAIT_S = 5.0


def _no_holders() -> tuple[str, ...]:
    return ()


def _no_failure() -> str:
    return ""


@dataclass(frozen=True)
class CameraConsumer:
    """One owner of the camera device, as the switch drives it.

    ``pause`` must release the device (or ask the owner's loop to, then return).
    ``resume`` may reopen lazily; a reopen that fails is reported through
    ``failure``. ``holders`` names the features that hold the device *right now*
    (empty when it is closed) and ``failure`` is the reason the last reopen
    failed, or ``""``.
    """

    name: str
    pause: Callable[[], None]
    resume: Callable[[], None]
    holders: Callable[[], tuple[str, ...]] = _no_holders
    failure: Callable[[], str] = _no_failure
    #: Point this owner at another camera index; takes effect at the next open (#924).
    set_index: Callable[[int], None] | None = None
    #: Which camera this owner opens, or None when it opens none of its own. Without
    #: it a covered camera cannot release this owner.
    camera_index: Callable[[], int | None] | None = None


def _index_of(consumer: CameraConsumer) -> int | None:
    if consumer.camera_index is None:
        return None
    try:
        return consumer.camera_index()
    except Exception:
        log.debug("camera_index() raised for %s", consumer.name, exc_info=True)
        return None


@dataclass(frozen=True)
class CameraStatus:
    """What `yazses camera status` reports."""

    on: bool
    holders: tuple[str, ...]
    failures: dict[str, str] = field(default_factory=dict)
    consumers: tuple[str, ...] = ()
    #: The camera chosen at runtime with ``yazses camera use``, or None.
    active: dict[str, object] | None = None
    #: Camera indexes released because they look covered (#923).
    covered: tuple[int, ...] = ()
    #: Those of :attr:`covered` that can no longer be read, so cannot be checked.
    unreadable: tuple[int, ...] = ()
    #: The camera indexes the owners are set to open (usually one).
    indexes: tuple[int, ...] = ()
    #: Sentences a user should see: a saved camera that was not found, gaze paused
    #: on another camera than the calibrated one (#924).
    notes: tuple[str, ...] = ()

    def as_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "active": dict(self.active) if self.active else None,
            "state": "on" if self.on else "off",
            "holders": list(self.holders),
            "failures": dict(self.failures),
            "consumers": list(self.consumers),
            "covered": list(self.covered),
        }
        if self.unreadable:
            payload["unreadable"] = list(self.unreadable)
        if self.indexes:
            payload["indexes"] = list(self.indexes)
        if self.notes:
            payload["notes"] = list(self.notes)
        return payload


class CameraSwitch:
    """Thread-safe ON/OFF state plus the camera owners it drives."""

    def __init__(self, *, on: bool = True) -> None:
        self._lock = threading.RLock()
        #: Held for a whole on/off/use transition, never while observers run.
        self._transition = threading.RLock()
        self._on = bool(on)
        self._consumers: list[CameraConsumer] = []
        self._observers: list[Callable[[bool], None]] = []
        self._held_logged: tuple[str, ...] = ()
        self._active: dict[str, object] | None = None
        #: Released for a cover: the covered ones plus those still being checked.
        self._covered: set[int] = set()
        self._checking: set[int] = set()
        self._unreadable: set[int] = set()
        self._identify: Identify | None = None
        #: Who was listed at an owner's index when a cover began; empty without covers.
        self._seen: dict[int, str] = {}
        #: Indexes of :attr:`_seen` where the last look found something else.
        self._elsewhere: set[int] = set()
        self._generation = 0
        self._guards: list[Callable[[], None]] = []
        self._start_note = ""
        self._notes: list[Callable[[], str]] = []
        self._before_open: BeforeOpen | None = None
        self._before_probe: BeforeOpen | None = None
        self._probes_ended = False
        #: Owners released for a reason of their own, by name: a ``handsfree pause`` with
        #: the global stop off (#1017). A third reason beside OFF and a cover.
        self._withheld: set[str] = set()
        #: Owners :meth:`restore` left closed because their index changed camera.
        self._parked: set[str] = set()

    @property
    def is_on(self) -> bool:
        return self._on

    @property
    def covered(self) -> tuple[int, ...]:
        """Camera indexes released because they look covered (sorted)."""
        with self._lock:
            return tuple(sorted(self._covered - self._checking))

    @property
    def released(self) -> tuple[int, ...]:
        """:attr:`covered` plus the cameras released only to be checked (sorted)."""
        with self._lock:
            return tuple(sorted(self._covered))

    @property
    def unreadable(self) -> tuple[int, ...]:
        """Covered cameras that can no longer be read (sorted)."""
        with self._lock:
            return tuple(sorted(self._unreadable))

    @property
    def withheld(self) -> tuple[str, ...]:
        """Names of the owners :meth:`withhold` released and :meth:`restore` has not (sorted)."""
        with self._lock:
            return tuple(sorted(self._withheld))

    @property
    def parked(self) -> tuple[str, ...]:
        """Owners :meth:`restore` left closed: their index changed camera (sorted)."""
        with self._lock:
            return tuple(sorted(self._parked))

    @property
    def generation(self) -> int:
        """Counts user transitions; a verdict reached before the last one is stale."""
        return self._generation

    def add_guard(self, guard: Callable[[], None]) -> None:
        """Call *guard* at the start of every user transition, before any owner moves.

        For whoever opens the camera outside the owners (the cover probe): it returns
        once the device is free.
        """
        with self._lock:
            self._guards.append(guard)

    def _user_transition(self) -> None:
        """The caller holds ``_transition``."""
        with self._lock:
            self._generation += 1
            guards = list(self._guards)
        for guard in guards:
            try:
                guard()
            except Exception:
                log.debug("camera switch guard raised", exc_info=True)

    def describe_start(self, active: dict[str, object] | None, note: str = "") -> None:
        """Say which camera the daemon started on, without moving any owner (#924).

        *note* explains a saved camera that was not found. Both are replaced by the
        next :meth:`use_camera`.
        """
        with self._lock:
            self._active = dict(active) if active else None
            self._start_note = str(note)

    def set_before_open(
        self, hook: BeforeOpen | None, *, probe: BeforeOpen | None = None
    ) -> None:
        """Run *hook* inside every transition that (re)opens a camera, before any owner does.

        ``on``, ``toggle`` to on, the retry that ``on`` is while already on, the reopen at
        the end of :meth:`use_camera` and :meth:`uncover` all call it. It is told the index
        the owners are set to and whether owners may be moved (not while a covered camera
        is given back), and returns None or ``(index, active)``: the owners are then
        pointed at *index* -- released first and reopened after when the switch is ON --
        and *active* replaces what :attr:`active` says. For a camera that may have moved
        since it was chosen (#924). A hook that raises is logged and changes nothing.

        :meth:`prepare_probe` runs *probe* instead when given: the same check for a reopen
        nobody asked for, which repeats every few seconds.
        """
        with self._lock:
            self._before_open = hook
            self._before_probe = probe or hook

    def set_identity(self, identify: Identify | None) -> None:
        """Tell cameras apart with *identify*, so a cover stays with its camera (#924).

        It is asked when a cover begins and again before anything is reopened on it. It
        must open no camera. One that raises counts as "cannot be told".
        """
        with self._lock:
            self._identify = identify

    def _who(self, index: int) -> str | None:
        identify = self._identify
        if identify is None:
            return None
        try:
            return identify(index) or None
        except Exception:
            log.debug("camera identity lookup raised", exc_info=True)
            return None

    def _look_at_owners(self, index: int) -> dict[int, str | None]:
        """Who is listed at *index* and at every owner's index. Call with no lock held."""
        if self._identify is None:
            return {}
        with self._lock:
            consumers = list(self._consumers)
        indexes = {i for i in (_index_of(c) for c in consumers) if i is not None}
        return {i: self._who(i) for i in sorted(indexes | {index})}

    def _remember(self, covered: int, seen: dict[int, str | None]) -> None:
        """Keep what :meth:`_look_at_owners` saw as *covered* was covered. ``_lock`` held.

        The covered index takes the new answer. Any other keeps the one from the first
        cover still standing.
        """
        self._seen.pop(covered, None)
        self._elsewhere.discard(covered)
        for index, who in seen.items():
            if who is not None:
                self._seen.setdefault(index, who)

    def _forget_seen(self) -> None:
        """Drop every remembered camera. ``_lock`` held."""
        self._seen.clear()
        self._elsewhere.clear()

    def same_camera(self, index: int) -> bool:
        """Whether *index* may be opened: it holds the camera a standing cover knew there.

        True, without looking, when nothing is remembered about *index* (no cover, no
        lookup, or nobody could be named then). Otherwise looks again; no answer is not
        that camera. Moves no owner. Call without ``_lock``.
        """
        with self._lock:
            known = self._seen.get(index)
        if known is None:
            return True
        same = self._who(index) == known
        with self._lock:
            if self._seen.get(index) != known or same != (index in self._elsewhere):
                return same  # forgotten during the look, or nothing new to say
            self._elsewhere ^= {index}
        if same:
            log.info("Camera index %d holds the same camera again.", index)
        else:
            log.warning("%s", _ELSEWHERE_NOTE.format(index=index))
        return same

    def prepare_probe(self, prober: CameraConsumer) -> bool:
        """The before-open check for an owner about to reopen by itself, on its own thread.

        *prober* is a registered owner that holds nothing right now: the face switch about
        to probe while idle-released (#922). The check and the moving of the other owners
        are those of ``on``, except that no owner is moved while any camera is released for
        a cover. *prober* is only pointed: pausing and resuming it would wait on the calling
        thread itself.

        False means do not open: the switch is OFF, the prober is withheld
        (:meth:`withhold`), the prober's camera is released for a cover, another camera is released for a cover and the prober's index no longer
        holds the camera it did (:meth:`same_camera`), :meth:`end_probes` was called
        (before or during the check), or a transition is in progress. It never waits for
        one, because that transition may be waiting for the calling thread.
        """
        if not self._transition.acquire(blocking=False):
            return False
        try:
            with self._lock:
                if (self._probes_ended or not self._on or prober.name in self._withheld
                        or _index_of(prober) in self._covered):
                    return False
                may_move = not self._covered
            self._reestablish(may_move=may_move, prober=prober)
            if not may_move:  # nothing is moved beside a cover, so the index must still do
                index = _index_of(prober)
                if index is not None and not self.same_camera(index):
                    return False
            return not self._probes_ended
        finally:
            self._transition.release()

    def end_probes(self) -> None:
        """Refuse every later :meth:`prepare_probe` and wait for one in progress.

        For shutdown: a probe must not move an owner while the owners are being closed.
        The wait is bounded. A check that outlives it starts no further move of an owner;
        an owner call already running when it expires still finishes.
        """
        with self._lock:
            self._probes_ended = True
        if self._transition.acquire(timeout=_END_PROBES_WAIT_S):
            self._transition.release()
        else:
            log.warning("A camera transition is still running; shutting down without it.")

    def _owner_index(self) -> int | None:
        with self._lock:
            consumers = list(self._consumers)
        indexes = sorted({i for i in (_index_of(c) for c in consumers) if i is not None})
        return indexes[0] if indexes else None

    def _reestablish(
        self, *, may_move: bool = True, prober: CameraConsumer | None = None
    ) -> None:
        """Run the before-open hook. The caller holds ``_transition``."""
        with self._lock:
            hook = self._before_open if prober is None else self._before_probe
        if hook is None:
            return

        def abandoned() -> bool:
            # A probe's check that end_probes stopped waiting for: the owners are being
            # closed. A user's transition (no prober) is never abandoned.
            return prober is not None and self._probes_ended

        try:
            moved = hook(self._owner_index(), may_move)
        except Exception:
            log.warning("Camera check before reopening failed.", exc_info=True)
            return
        if moved is None or abandoned():
            return
        index, active = moved
        with self._lock:
            consumers = [c for c in self._consumers if c.set_index is not None]
            on = self._on
            withheld = set(self._withheld)
            if active is not None:
                self._active = dict(active)
                self._start_note = ""  # superseded by what the hook found now
        if not may_move or {_index_of(c) for c in consumers} <= {int(index)}:
            return
        movers = [c for c in consumers if _index_of(c) != int(index)]
        # A withheld owner is released already and must stay so: it is only pointed.
        cycled = [c for c in movers if c is not prober and c.name not in withheld] if on else []
        for consumer in reversed(cycled):
            if abandoned():
                return
            self._pause_one(consumer)
        if abandoned():
            return
        self._point(movers, int(index))
        for consumer in cycled:
            if abandoned():
                return
            self._resume_one(consumer)

    @staticmethod
    def _point(consumers: list[CameraConsumer], index: int) -> None:
        for consumer in consumers:
            if consumer.set_index is None:
                continue
            try:
                consumer.set_index(int(index))
            except Exception:
                log.warning("Camera feature %s could not switch to camera %d.",
                            consumer.name, index, exc_info=True)

    def add_note(self, provider: Callable[[], str]) -> None:
        """Show ``provider()`` in :meth:`status` whenever it is not empty."""
        with self._lock:
            self._notes.append(provider)

    def _current_notes(self) -> tuple[str, ...]:
        with self._lock:
            start, providers = self._start_note, list(self._notes)
            elsewhere = sorted(self._elsewhere)
        notes = [start] if start else []
        notes.extend(_ELSEWHERE_NOTE.format(index=i) for i in elsewhere)
        for provider in providers:
            try:
                text = str(provider() or "")
            except Exception:
                log.debug("camera note provider raised", exc_info=True)
                continue
            if text:
                notes.append(text)
        return tuple(notes)

    def register(self, consumer: CameraConsumer) -> None:
        """Add a camera owner. If the switch is already OFF it is paused at once."""
        with self._transition:
            with self._lock:
                self._consumers.append(consumer)
                off = (not self._on or consumer.name in self._withheld
                       or _index_of(consumer) in self._covered)
            if off:
                self._pause_one(consumer)

    def subscribe(self, observer: Callable[[bool], None]) -> Callable[[], None]:
        """Call ``observer(is_on)`` after every change. Returns an unsubscribe function."""
        with self._lock:
            self._observers.append(observer)

        def _unsubscribe() -> None:
            with self._lock:
                if observer in self._observers:
                    self._observers.remove(observer)

        return _unsubscribe

    def set(self, on: bool) -> bool:
        """Switch ON or OFF. Returns True when the state changed.

        The whole transition holds one lock, so concurrent on/off/use calls run one
        after another and the owners always end in the state :attr:`is_on` reports.
        Observers run after it is released. Never raises: a consumer that cannot
        release or reopen is logged and shows up in :meth:`status` as a failure.
        """
        on = bool(on)
        with self._transition:
            self._user_transition()
            if on:
                self._reestablish()
            changed = self._apply(on)
        if changed:
            self._announce([on])
        return changed

    def _apply(self, on: bool) -> bool:
        """One transition; the caller holds ``_transition``. No observers here."""
        with self._lock:
            covered, self._covered = self._covered, set()
            self._checking.clear()
            self._unreadable.clear()
            self._forget_seen()
            withheld = set(self._withheld)
            parked, self._parked = self._parked, set()
            if on == self._on:
                retry = [
                    c for c in self._consumers
                    if c.name not in withheld
                    and (self._failed(c) or c.name in parked or _index_of(c) in covered)
                ] if on else []
                changed = False
            else:
                self._on = on
                retry = []
                changed = True
            consumers = list(self._consumers)
        if not changed:
            # Already ON: "camera on" is also the retry for an owner whose last
            # reopen failed (a camera another app held), and takes a covered camera
            # back for another look. Healthy owners are untouched.
            for consumer in retry:
                self._resume_one(consumer)
            return False
        if on:
            log.info("Camera switched ON: resuming camera features.")
        else:
            log.info("Camera switched OFF: releasing the camera for other applications.")
        # Let go in reverse registration order, take back in registration order. A withheld
        # owner is not taken back: ON does not undo a `handsfree pause` (#1017).
        for consumer in consumers if on else reversed(consumers):
            if on:
                if consumer.name not in withheld:
                    self._resume_one(consumer)
            else:
                self._pause_one(consumer)
        return True

    @staticmethod
    def _failed(consumer: CameraConsumer) -> bool:
        try:
            return bool(consumer.failure())
        except Exception:
            return False

    def _announce(self, states: list[bool]) -> None:
        """Tell observers about each state, outside the transition lock."""
        with self._lock:
            observers = list(self._observers)
        for on in states:
            for observer in observers:
                try:
                    observer(on)
                except Exception:
                    log.debug("camera switch observer raised", exc_info=True)
        self.note_holders()

    def use_camera(
        self, index: int, name: str = "", on_swap: Callable[[], object] | None = None
    ) -> bool:
        """Point every camera owner at *index*, reopening if the switch is ON (#924).

        *on_swap* runs inside the transition, after every owner has the new index and
        before any of them reopens: for state that belongs to a particular camera.

        OFF -> swap the index -> ON, so the device is never held on the old camera
        while the new one opens. If the switch was already OFF, the new index is
        stored and used at the next ``on``. The whole sequence is one transition: a
        concurrent ``on``/``off`` waits for it. Never raises; a failed reopen shows up
        in :meth:`status`. Returns True when the switch ended ON.
        """
        states: list[bool] = []
        with self._transition:
            self._user_transition()
            with self._lock:
                was_on = self._on
                consumers = list(self._consumers)
            if was_on and self._apply(False):
                states.append(False)
            self._point(consumers, int(index))
            if on_swap is not None:
                try:
                    on_swap()
                except Exception:
                    log.warning("Camera selection follow-up failed.", exc_info=True)
            with self._lock:
                self._active = {"index": int(index), "name": str(name)}
                self._start_note = ""
            log.info("Camera selected: %s (index %d).", name or "unnamed", index)
            if was_on:
                self._reestablish()
            if was_on and self._apply(True):
                states.append(True)
            ended_on = self._on
        if states:
            self._announce(states)
        return ended_on

    @property
    def active(self) -> dict[str, object] | None:
        with self._lock:
            return dict(self._active) if self._active else None

    def toggle(self) -> bool:
        """Flip the state; returns the new state (True = ON)."""
        with self._transition:
            self._user_transition()
            target = not self._on
            if target:
                self._reestablish()
            changed = self._apply(target)
            ended_on = self._on
        if changed:
            self._announce([target])
        return ended_on

    def cover(
        self, index: int, generation: int | None = None, *, confirmed: bool = True
    ) -> bool:
        """Release camera *index* because it looks covered. True when newly released.

        Refused while the switch is OFF, when no owner uses that camera, and when the
        user has switched since *generation* was read. With ``confirmed=False`` the camera
        is released to be checked and is not in :attr:`covered` until :meth:`confirm`.
        """
        # Looked up before the transition, so a slow lookup cannot hold up `camera off`.
        seen = self._look_at_owners(index) if self._on and index not in self._covered else {}
        with self._transition:
            with self._lock:
                if not self._on or index in self._covered:
                    return False
                if generation is not None and generation != self._generation:
                    return False
                owners = [c for c in self._consumers if _index_of(c) == index]
                if not owners:
                    return False
                self._remember(index, seen)
                self._covered.add(index)
                if not confirmed:
                    self._checking.add(index)
            for consumer in reversed(owners):
                self._pause_one(consumer)
        self.note_holders()
        return True

    def _current(self, generation: int | None) -> bool:
        """Whether a verdict reached at *generation* still applies."""
        return generation is None or generation == self._generation

    def confirm(self, index: int, generation: int | None = None) -> bool:
        """Call a camera released for a check covered. True when it was being checked."""
        with self._lock:  # moves no owner, so it need not wait for a transition
            if index not in self._checking or not self._current(generation):
                return False
            self._checking.discard(index)
        return True

    def set_unreadable(
        self, index: int, unreadable: bool, generation: int | None = None
    ) -> bool:
        """Say whether covered camera *index* can still be read. True when that changed."""
        with self._lock:
            if index not in self._covered - self._checking or not self._current(generation):
                return False
            if (index in self._unreadable) == bool(unreadable):
                return False
            self._unreadable ^= {index}
        return True

    def uncover(self, index: int, generation: int | None = None) -> bool:
        """Give camera *index* back to its owners. True when it was covered and given back.

        Refused while the index holds another camera than the covered one
        (:meth:`same_camera`).
        """
        if not self.same_camera(index):
            return False
        with self._transition:
            with self._lock:
                if not self._on or index not in self._covered:
                    return False
                if generation is not None and generation != self._generation:
                    return False
                self._covered.discard(index)
                self._checking.discard(index)
                self._unreadable.discard(index)
                consumers = list(self._consumers)
                withheld, parked = set(self._withheld), set(self._parked)
                covered = set(self._covered)
            # An owner restore() left closed comes back once nothing speaks against it.
            back = {
                c.name for c in consumers
                if c.name in parked and _index_of(c) not in covered
                and (not covered or (at := _index_of(c)) is None or self.same_camera(at))
            }
            owners = [
                c for c in consumers
                if c.name not in withheld and (_index_of(c) == index or c.name in back)
            ]
            with self._lock:
                self._parked.difference_update(c.name for c in owners)
                if not self._covered:
                    self._forget_seen()
            self._reestablish(may_move=False)
            for consumer in owners:
                self._resume_one(consumer)
        self.note_holders()
        return True

    def withhold(self, names: Iterable[str]) -> tuple[str, ...]:
        """Release the named owners for a reason of their own, until :meth:`restore` (#1017).

        For ``handsfree pause`` with the global stop off: it stops the face switch and gaze
        through the same ``pause`` that ``camera off`` uses, without touching the user's
        ON/OFF state or a cover. While an owner is withheld, ``on``, ``use``, an uncover, a
        retry and an idle probe all leave it released, so neither ``camera on`` nor a cover
        coming off undoes the pause. Owners that are already released are paused again, which
        is harmless. Returns the names of the registered owners among *names* (sorted,
        de-duplicated): those are now withheld. Never raises.
        """
        wanted = set(names)
        with self._transition:
            with self._lock:
                targets = [c for c in self._consumers if c.name in wanted]
                self._withheld.update(c.name for c in targets)
                self._parked.difference_update(c.name for c in targets)
            for consumer in reversed(targets):
                self._pause_one(consumer)
        self.note_holders()
        return tuple(sorted({c.name for c in targets}))

    def restore(self, names: Iterable[str]) -> tuple[str, ...]:
        """End :meth:`withhold` for the named owners. Returns the names it ended (sorted).

        An owner is reopened only where nothing else releases it: the switch is ON and its
        camera is not released for a cover. Otherwise it stays released, and the ``camera
        on`` or the uncover that would have reopened it does so then. So a ``camera off``
        is never undone here. While a cover stands, an owner whose index no longer holds the
        camera it did (:meth:`same_camera`) stays closed too and is listed in :attr:`parked`:
        the covered camera may have moved there. Never raises.
        """
        wanted = set(names)
        with self._transition:
            with self._lock:
                lifted = [
                    c for c in self._consumers if c.name in wanted and c.name in self._withheld
                ]
                self._withheld.difference_update(c.name for c in lifted)
                reopen = [
                    c for c in lifted if self._on and _index_of(c) not in self._covered
                ]
            # Looked at with no `_lock` held. An owner on a covered index never gets here.
            elsewhere = {
                c.name for c in reopen
                if (index := _index_of(c)) is not None and not self.same_camera(index)
            }
            with self._lock:
                self._parked.update(elsewhere)
            reopen = [c for c in reopen if c.name not in elsewhere]
            if reopen:
                self._reestablish(may_move=False)
            for consumer in reopen:
                self._resume_one(consumer)
        self.note_holders()
        return tuple(sorted({c.name for c in lifted}))

    def held_indices(self) -> tuple[int, ...]:
        """Camera indexes some owner holds right now (sorted)."""
        with self._lock:
            consumers = list(self._consumers)
        found: set[int] = set()
        for consumer in consumers:
            index = _index_of(consumer)
            if index is None:
                continue
            try:
                if consumer.holders():
                    found.add(index)
            except Exception:
                log.debug("camera holders() raised for %s", consumer.name, exc_info=True)
        return tuple(sorted(found))

    def holders(self) -> tuple[str, ...]:
        """Which camera features hold the device right now (sorted, de-duplicated)."""
        with self._lock:
            consumers = list(self._consumers)
        names: set[str] = set()
        for consumer in consumers:
            try:
                names.update(str(n) for n in consumer.holders())
            except Exception:
                log.debug("camera holders() raised for %s", consumer.name, exc_info=True)
        return tuple(sorted(names))

    def note_holders(self) -> tuple[str, ...]:
        """Log one line when the set of holders changed since the last call (#922 item 4)."""
        current = self.holders()
        with self._lock:
            previous = self._held_logged
            self._held_logged = current
        if current != previous:
            if current:
                log.info("Camera is held by: %s.", ", ".join(current))
            else:
                log.info("Camera is not held by YazSes.")
        return current

    def status(self) -> CameraStatus:
        with self._lock:
            consumers = list(self._consumers)
            on = self._on
        failures: dict[str, str] = {}
        for consumer in consumers:
            try:
                reason = str(consumer.failure() or "")
            except Exception:
                reason = ""
            if reason and on:
                failures[consumer.name] = reason[:_MAX_REASON]
        return CameraStatus(
            on=on,
            holders=self.holders(),
            failures=failures,
            consumers=tuple(c.name for c in consumers),
            active=self.active,
            covered=self.covered,
            unreadable=self.unreadable,
            indexes=tuple(sorted(
                {i for i in (_index_of(c) for c in consumers) if i is not None}
            )),
            notes=self._current_notes(),
        )

    @staticmethod
    def _pause_one(consumer: CameraConsumer) -> None:
        try:
            consumer.pause()
        except Exception:
            log.warning("Camera feature %s could not release the camera.",
                        consumer.name, exc_info=True)

    @staticmethod
    def _resume_one(consumer: CameraConsumer) -> None:
        try:
            consumer.resume()
        except Exception:
            log.warning("Camera feature %s could not reopen the camera.",
                        consumer.name, exc_info=True)
