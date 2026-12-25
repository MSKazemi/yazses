"""``yazses-settings`` entry point — the settings window process.

Thin Qt shell around :mod:`yazses.settingsui.model` and
:mod:`yazses.settingsui.controller`: builds one group per feature category with a
checkbox per row, stages checkbox changes in memory, and writes them all when
Apply is clicked — mirroring `yazses features enable/disable`. Experimental
features are confirmed the moment you check them, before anything is staged.

Every row explains itself three ways, because one way always excludes someone:
a one-line summary that is always visible, a hover tooltip with the full card,
and a "?" button that opens the same card in a dialog — reachable by keyboard,
by touch, and by a screen reader, none of which can hover. The wording is
:mod:`yazses.settingsui.help`, rendered from the same registry entries
`yazses features info` prints.

**Restore defaults** stages, it does not write: it moves every switch back to
its shipped state and leaves them staged, so the change is visible and
cancellable before Apply commits it — and so a misclick costs nothing.

There is one window per user and config file: a second launch asks the open one to come
to the front, on the page it asked for, and exits
(:mod:`yazses.settingsui.single_window`), so two windows cannot overwrite each other's
settings.

All the bookkeeping (what is staged, what was confirmed, what landed) lives in
the pure :class:`~yazses.settingsui.controller.PendingChanges` /
:class:`~yazses.settingsui.controller.SettingsController` pair, so this file only
translates between those and widgets — and reports every outcome, including the
ones that failed.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any

from yazses.settingsui.access_page import AccessibilityPage
from yazses.settingsui.background import Background
from yazses.settingsui.commands_page import CommandsPage
from yazses.settingsui.context import PageContext
from yazses.settingsui.controller import (
    ApplyReport,
    PendingChanges,
    SettingsController,
    defaults_diff,
)
from yazses.settingsui.dictation_page import DictationPage
from yazses.settingsui.files_page import FilesPage
from yazses.settingsui.help import (
    accessible_description,
    help_html,
    reset_message,
    summary_line,
)
from yazses.settingsui.launch import has_display, pyside_available
from yazses.settingsui.maintenance_panel import attach_maintenance
from yazses.settingsui.meetings_page import MeetingsPage
from yazses.settingsui.model import SettingRow, SettingsModel, build_settings_model
from yazses.settingsui.overview_page import OverviewPage
from yazses.settingsui.pages import (
    PAGES,
    category_entries,
    category_item_text,
    category_selectable,
    dirty_page_keys,
    effective_selection,
    page_from_argv,
    resolve_page,
    section_visible,
)
from yazses.settingsui.palette import THEME_CHOICES
from yazses.settingsui.privacy_view import privacy_card
from yazses.settingsui.search import describe_filter, matches, visible_counts
from yazses.settingsui.setup_dialog import offer_on_open, open_setup
from yazses.settingsui.shell import SIDEBAR_WIDTH, SettingsShell, build_page
from yazses.settingsui.single_window import (
    ACTIVATION_ENV,
    ALREADY_OPEN,
    Outcome,
    ShowRequest,
    unanswered_message,
)
from yazses.settingsui.single_window_qt import claim_window, raise_window
from yazses.settingsui.switches import SwitchHub
from yazses.settingsui.theme import FOCUS_RING_CSS, mute_label, muted_style_for
from yazses.settingsui.theme_qt import apply_theme
from yazses.settingsui.widgets import compact_combo as _compact_combo
from yazses.system.relaunch import Mode, command_for

log = logging.getLogger(__name__)

# Both fallbacks name the *whole* terminal equivalent, `reset` included: a
# machine that cannot run Qt (an old distribution, a headless box) is exactly the
# one that must not be left without a way to undo a setting.
_TERMINAL_EQUIVALENT = (
    "    yazses features                     list every capability and its state\n"
    "    yazses features info <name>         what one does, when to use it, an example\n"
    "    yazses features enable <name>       turn one on\n"
    "    yazses features disable <name>      turn one off\n"
    "    yazses features reset               restore every capability to its default"
)
_MISSING_PYSIDE_MSG = (
    "The settings window needs PySide6, which is not installed.\n"
    "Every setting is also available from the terminal:\n" + _TERMINAL_EQUIVALENT
)


def _missing_pyside_message() -> str:
    """:data:`_MISSING_PYSIDE_MSG` with the install command for *this* install.

    Computed when the window refuses, not at import: the command depends on how
    YazSes was installed (``system/remedy.py``), and it used to be a hard-coded
    ``uv sync`` of the overlay extra, which does nothing outside a source checkout.
    """
    try:
        from yazses.system.remedy import install_hint

        hint = install_hint("desktop", feature="tray")
    except Exception:  # noqa: BLE001 - the refusal must reach the user regardless
        hint = ""
    if not hint:
        return _MISSING_PYSIDE_MSG
    head, _, rest = _MISSING_PYSIDE_MSG.partition("\n")
    return f"{head}\n{hint}\n{rest}"
_NO_DISPLAY_MSG = (
    "The settings window needs a graphical session — no DISPLAY or WAYLAND_DISPLAY\n"
    "is set, so there is nothing to open it on (an SSH session without X forwarding,\n"
    "or a headless machine).\n"
    "Use the terminal instead:\n" + _TERMINAL_EQUIVALENT
)


def run(page: str | None = None) -> None:
    """Entry point — the `yazses-settings` GUI script / `yazses settings`.

    *page* is the page to open on (`--page`); when the caller passes none it is read from
    the command line. An unknown name opens the window on Overview and is logged: a stale
    shortcut must still open the window.

    If the window is already open, it is asked to come to the front (on *page*, if one was
    named) and this process exits without opening another.
    """
    # No console on Windows for a GUI script: sys.stderr is None, which would
    # take down both basicConfig and the print() diagnostics below.
    from yazses.system.wincon import alert, ensure_streams

    # The return value says whether anything printed below will actually be seen.
    # It used to be discarded, and that was the whole of the Windows bug: launched
    # from the tray, this process has no console, `ensure_streams` binds stderr to
    # os.devnull so writes do not raise, and every explanation went to nowhere. The
    # user clicked "Settings…" and got silence.
    console_visible = ensure_streams()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    def _fatal(message: str) -> None:
        """Report why the window will not open, on a surface the user can see."""
        print(message, file=sys.stderr)
        if not console_visible:
            alert(message, "YazSes — Settings cannot open")
        log.error("settings window refused to start: %s", message.splitlines()[0])
        sys.exit(1)

    if not pyside_available():
        _fatal(_missing_pyside_message())
    if not has_display(os.environ):
        _fatal(_NO_DISPLAY_MSG)

    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:  # installed but unusable (missing Qt libs on old distros)
        _fatal(f"{_missing_pyside_message()}\n\nImport failed: {exc}")

    from yazses.config import Config, legacy_default_config_path, load_config
    from yazses.language.service import apply_language_change, prepare_language_change
    from yazses.platform import get_platform
    from yazses.settingsui import first_run
    from yazses.system.configedit import set_config_key

    platform = get_platform()
    config_file = platform.paths.config_file

    def _load() -> Config:
        return load_config(config_file)

    def _write(section: str, key: str, value: object, quote: bool | None) -> None:
        set_config_key(config_file, section, key, value, quote=quote)

    def _raw() -> dict | None:
        # The file as written, for the hands-free preset's safety-floor gate. A missing file
        # is an empty config; an unreadable one is None, which that gate refuses.
        from yazses import tomlio

        try:
            return tomlio.read(config_file) if config_file.exists() else {}
        except Exception:  # noqa: BLE001 - surfaced as a refusal, never raised at Qt
            return None

    def _preview_language(profile: str, *, model: str | None = None):
        return prepare_language_change(config_file, profile, model=model)

    def _apply_language(
        profile: str,
        *,
        model: str | None = None,
        echo=print,
    ):
        return apply_language_change(
            config_file,
            profile,
            model=model,
            echo=echo,
        )

    controller = SettingsController(
        _load,
        _write,
        language_previewer=_preview_language,
        language_applier=_apply_language,
        raw_config_loader=_raw,
    )

    # Read before Qt starts: a Wayland session's token is consumed by the first window.
    token = os.environ.get(ACTIVATION_ENV, "")
    app = QApplication.instance() or QApplication(sys.argv)
    requested = page if page is not None else page_from_argv(sys.argv[1:])
    key = resolve_page(requested)

    # Before the window is built, so two launches at once cannot both build one.
    claim = claim_window(platform, config_file, ShowRequest(key or "", token))
    if claim.outcome is Outcome.FORWARDED:
        print(ALREADY_OPEN)
        sys.exit(0)
    if claim.outcome is Outcome.UNANSWERED:
        from PySide6.QtWidgets import QMessageBox

        message = unanswered_message(claim.holder)
        print(message, file=sys.stderr)
        log.error("%s", message.replace("\n", " "))
        # A launch from the tray or the app grid has no terminal to read that on.
        QMessageBox.warning(None, "YazSes Settings", message)
        sys.exit(1)

    # Connected before the window connects its own `aboutToQuit` slot, which can wait
    # minutes for an install: a closed window must not still count as the open one.
    app.aboutToQuit.connect(claim.window.close)
    try:
        # Only the process that opens the window, and before the config is read: on a new
        # install this writes the one the daemon would.
        new_install = first_run.prepare(config_file, legacy_default_config_path())
        model = build_settings_model(_load())
        # Before the window is built, so secondary text is coloured against these colours;
        # again with the window, which takes the stylesheet.
        apply_theme(app, None, model.window_theme)
        window = SettingsWindow(model, controller)
        apply_theme(app, window._win, model.window_theme)
        if requested is not None:
            if key is None:
                log.warning("There is no page named %r; opening Overview.", requested)
            else:
                window.open_page(key)
        window.show()
        claim.window.attach(
            lambda request: window.bring_to_front(request.page, request.token)
        )
        if new_install:
            offer_on_open(window, config_file)
        sys.exit(app.exec())
    finally:
        claim.window.close()


def _key_to_hold(configured: str) -> str:
    """The key behind *configured*: ``auto`` is resolved as the daemon resolves it."""
    if configured.strip() != "auto":
        return configured
    try:
        from yazses.platform import get_platform

        return str(get_platform().default_hotkey)
    except Exception:  # noqa: BLE001 - the page then says "your hold-to-talk key"
        return ""


#: The width a page keeps at the narrowest window, beside the sidebar.
_PAGE_MIN_WIDTH = 592


def _data_dir() -> str:
    """Where YazSes keeps its data, or "" on a platform that cannot say."""
    try:
        from yazses.platform import get_platform

        return str(get_platform().paths.data_dir)
    except Exception:  # noqa: BLE001 - the panel still lists its facts
        return ""


def _rich_text():
    """``Qt.TextFormat.RichText``, imported at call time like the rest of Qt here."""
    from PySide6.QtCore import Qt

    return Qt.TextFormat.RichText


def _top_aligned(*items):
    """A widget holding *items* at the top, so a short page does not stretch its controls."""
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    for item in items:
        layout.addWidget(item)
    layout.addStretch(1)
    return holder


def _unframe(box):
    """Drop a group box's frame and title: the page's own heading says what it is.

    Only the page-level boxes (Speech, Audio, About and updates) go through here. The
    capability categories keep their titled `QGroupBox`, which is what the filter hides
    and what the ampersand guard reads.
    """
    box.setTitle("")
    box.setStyleSheet("QGroupBox { border: 0; margin: 0; padding: 0; }")
    return box


#: Stylesheets for a capability row's holder. The divider keeps a long list scannable; the
#: left bar marks a row whose switch has been moved but not yet applied — the one thing the
#: window never showed, so a staged change was invisible until you scrolled back to it.
#: Pixels a category line may use for its text: the column's width less the item padding
#: and the frame, with a little slack so a measured line is never wider than a drawn one.
_CATEGORY_TEXT_WIDTH = 214

_MIC_REFRESH_FAILED = "Could not list microphones; the previous list is kept."

_ROW_STYLE = "#featureRow { border: 0; border-bottom: 1px solid palette(midlight); }"
_ROW_STYLE_STAGED = (
    "#featureRow { border: 0; border-bottom: 1px solid palette(midlight);"
    " border-left: 3px solid palette(highlight); }"
)


def _offered_injection_backends():
    """``Platform.injection_backends`` for this OS, or ``None`` (list everything).

    ``None`` as well when the platform cannot be built: this only decides which rows to
    show, and a settings window that will not open helps nobody on an unsupported OS.
    """
    try:
        from yazses.platform import get_platform

        return get_platform().injection_backends
    except Exception:  # noqa: BLE001 - see above
        return None


def _read_text(widget):
    return widget.currentText().strip()


def _read_data(widget):
    return widget.currentData()


def _read_line(widget):
    return widget.text()


def _read_number(widget):
    return int(widget.value())


def _read_profile(widget):
    return str(widget.currentData() or "")


#: ``(baseline attribute, widget attribute, reader)`` for every form control Apply writes.
#: The baseline names are the keys of :data:`yazses.settingsui.pages.FIELD_PAGES`, and a
#: test fails if the window grows a baseline either table does not list.
_FORM_FIELDS = (
    ("_hotkey_baseline", "_hotkey_box", _read_text),
    ("_theme_baseline", "_theme_box", _read_data),
    ("_profile_baseline", "_profile_box", _read_profile),
    ("_model_baseline", "_model_box", _read_text),
    ("_language_baseline", "_language_box", _read_data),
    ("_compute_baseline", "_compute_box", _read_text),
    ("_prompt_baseline", "_prompt_edit", _read_line),
    ("_backend_baseline", "_backend_box", _read_text),
    ("_consent_baseline", "_consent_box", _read_data),
    ("_guard_baseline", "_guard_box", _read_data),
    ("_padding_baseline", "_padding_spin", _read_number),
    ("_mic_baseline", "_mic_box", _read_data),
    ("_vad_baseline_pos", "_vad_slider", _read_number),
)


#: Why the Language box is greyed. True in code: an exact profile sets the language
#: (``_on_language_profile_selection_changed`` and the profile-sync path), and the
#: Custom / advanced entry is what hands the picker back.
LANGUAGE_REASON = (
    "Set by the language profile above. Choose Custom / advanced to pick the language yourself."
)


def _guarded_main_window(base, close_allowed):
    """A *base* (QMainWindow) that refuses to close while ``close_allowed()`` is false.

    The subclass is made here, not at module scope, because the base class is Qt's and
    this module must import without PySide6 (AGENTS.md rule 3).
    """

    class _GuardedWindow(base):  # type: ignore[misc, valid-type]
        def closeEvent(self, event):  # noqa: N802 - Qt's name
            if close_allowed():
                super().closeEvent(event)
            else:
                event.ignore()

    return _GuardedWindow()


class SettingsWindow:
    """The settings window itself. Only imports Qt when instantiated."""

    def __init__(self, model: SettingsModel, controller: SettingsController) -> None:
        from PySide6.QtWidgets import (
            QCheckBox,
            QLabel,
            QMainWindow,
            QPushButton,
            QWidget,
        )

        self._controller = controller
        self._model = model
        self._checkboxes: dict[str, QCheckBox] = {}
        # Typed Any for the same reason as the QThread refs below: PySide6 ships
        # no stubs in this tree.
        self._info_buttons: dict[str, Any] = {}
        self._rows: dict[str, SettingRow] = {
            row.slug: row for group in model.groups for row in group.rows
        }
        self._defaults = dict(model.defaults)
        self._pending = PendingChanges(
            {slug: row.enabled for slug, row in self._rows.items()}
        )

        self._win = _guarded_main_window(QMainWindow, self._close_allowed)
        # Asked by the Overview page before it starts a restart of its own.
        self._win._yazses_restarting = lambda: self._restart_thread is not None  # type: ignore[attr-defined]
        self._restart_thread: Any = None
        self._win.setWindowTitle("YazSes Settings")
        self._win.resize(1060, 760)
        self._win.setMinimumSize(_PAGE_MIN_WIDTH + SIDEBAR_WIDTH, 520)

        central = QWidget()
        self._shell = SettingsShell(central, self._win)

        # A snap missing `audio-record` or `raw-input` starts normally and never
        # hears a word. This window is the only surface a GUI user reaches --
        # they came from the app grid, not a terminal -- so it is the only place
        # that can tell them. Pinned above every page, so no page hides it.
        self._add_snap_banner(self._shell.banner_layout)

        self._selected_category: str | None = None
        #: ``{slug: holder}`` for every capability row, so the staged accent and the
        #: category counts can reach a row without walking widgets.
        self._row_holders: dict[str, Any] = {}
        self._staged_rows: set[str] = set()
        self._switches = SwitchHub(self._rows, self._checkboxes)
        self._page_context = self._build_page_context()

        # The pages. Each builder is the one the single-column window already used; only
        # where its widget lands has changed, so every control keeps its behaviour.
        general = self._build_general_page(model)
        speech = self._build_speech_rows(model)
        audio = self._build_audio_rows(model)
        handsfree = self._build_handsfree_page()
        updates = attach_maintenance(self)  # Check for updates; Install now
        features = self._build_features_page(model)
        # After the Features page: the cards on these mirror its checkboxes.
        self._app_pages = self._build_app_pages(model)
        contents = {
            "general": _top_aligned(general),
            "speech": _top_aligned(_unframe(speech)),
            "audio": _top_aligned(_unframe(audio)),
            "features": features,
            "handsfree": _top_aligned(handsfree),
            "updates": _top_aligned(_unframe(updates)),
            **{key: page.widget for key, page in self._app_pages.items()},
        }
        for spec in PAGES:
            self._shell.add_page(
                build_page(spec, contents[spec.key], scrollable=spec.key != "features")
            )
        self._shell.finish()

        self._hint = QLabel("")
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(muted_style_for(self._hint))
        self._shell.footer_layout.addWidget(self._hint)

        from PySide6.QtWidgets import QHBoxLayout

        buttons = QHBoxLayout()
        reset_btn = QPushButton("Restore defaults")
        reset_btn.setToolTip(
            "Move every capability back to the state a fresh install ships with. "
            "Staged only — nothing is written until you click Apply."
        )
        self._reset_button = reset_btn
        reset_btn.clicked.connect(self._on_restore_defaults)
        buttons.addWidget(reset_btn)
        buttons.addStretch(1)

        apply_btn = QPushButton("Apply")
        # Ctrl+Return applies (see _install_shortcuts). Not a default button: a QMainWindow
        # has none, and a plain Enter in a text field must never write changes.
        apply_btn.setToolTip("Apply the staged changes (Ctrl+Return).")
        apply_btn.setAccessibleDescription("Apply the staged changes. Shortcut: Ctrl+Return.")
        self._apply_button = apply_btn
        # Dependency-install state (#135). `_auto_install` mirrors the CLI's
        # --no-install; the thread/worker refs keep Qt from collecting a
        # running QThread out from under the install.
        self._auto_install = True
        # Typed as Any: PySide6 has no stubs in this tree (mypy already ignores
        # its imports repo-wide), so a precise QThread annotation would be an
        # error rather than documentation.
        self._restart_pending = False
        self._install_thread: Any = None
        #: Summary held back when Apply started an install: the restart is
        #: offered from `_on_install_finished` instead, never before the
        #: packages it is meant to activate exist.
        self._restart_when_installed: str | None = None
        self._install_worker: Any = None
        # The restart after Apply runs on its own worker (it blocks for up to two minutes).
        self._restart_worker: Any = None
        self._restart_summary = ""
        self._restart_relay: Any = None
        # A QThread destroyed while it still runs aborts the process. Quitting the
        # application (the last window closing, the tray's Quit, a signal) must wait for
        # a running worker rather than tear it down.
        from PySide6.QtWidgets import QApplication

        _app = QApplication.instance()
        if _app is not None:
            _app.aboutToQuit.connect(self._finish_workers)
        # High-level language application has its own worker because it may install
        # OpenCC and download a Whisper model before the atomic config commit.
        self._language_thread: Any = None
        self._language_worker: Any = None
        self._install_after_language: dict[str, tuple[str, ...]] | None = None
        # Capabilities this Apply turned on, whose "reads ON yet changes nothing" advice
        # waits for the language-profile write, because the advice depends on that language.
        self._pending_caveat_slugs: list[str] = []
        self._restart_base_needed = False
        self._profile_syncing = False
        apply_btn.clicked.connect(self._on_apply)
        buttons.addWidget(apply_btn)
        self._shell.footer_layout.addLayout(buttons)

        self._win.setCentralWidget(central)
        self._install_shortcuts()
        self._wire_dirty_markers()
        self._refresh_markers()
        self._start_page_refresh()

    def _build_page_context(self) -> PageContext:
        """What the app pages may do. Looked up at call time, so each stays replaceable."""
        background = self._background = Background(self._win)

        def _client_call(method: str, **params: Any) -> Any:
            try:
                from yazses.platform import get_platform

                platform = get_platform()
                client = platform.ipc_client_factory(platform.paths.ipc_socket)
                return client.call(method, **params)
            except Exception:  # noqa: BLE001 - "no answer" is the ordinary case
                logging.getLogger(__name__).debug("%s got no answer", method, exc_info=True)
                return None

        def _open_path(path: str) -> None:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                self._warn("Could not open the folder", path)

        return PageContext(
            load_config=self._controller.load_config,
            client_call=_client_call,
            run=background.run,
            daemon_running=lambda: self._daemon_running(),
            start_daemon=lambda: self._start_daemon(),
            restart_daemon=lambda: self._run_restart(),
            goto=lambda key: self._shell.select(key),
            open_path=_open_path,
            switches=self._switches,
            window=self._win,
            open_setup=lambda: open_setup(self),
        )

    def _start_daemon(self) -> tuple[bool, str]:
        """Start YazSes, and nothing more than that. Blocking.

        ``yazses start`` *restarts* a daemon that is already running, without the guard
        ``restart`` has for a meeting still being written, so a live one is left alone.
        ``--no-autostart``: a button that says "Start" must not also add a login item.
        """
        if self._daemon_running():
            return True, ""
        return self._run_cli("start", "--no-autostart")

    def _starting_or_restarting(self) -> bool:
        background = getattr(self, "_background", None)
        return background is not None and any(
            background.running(key) for key in ("start", "restart")
        )

    def _build_app_pages(self, model: SettingsModel) -> dict[str, Any]:
        ctx = self._page_context
        hotkey = _key_to_hold(model.hotkey)
        return {
            "overview": OverviewPage(ctx, hotkey),
            "dictation": DictationPage(ctx, hotkey),
            "meetings": MeetingsPage(ctx),
            "files": FilesPage(ctx),
            "commands": CommandsPage(ctx),
            "accessibility": AccessibilityPage(ctx, model.groups),
        }

    def _start_page_refresh(self) -> None:
        """Poll only the page on screen, and only while the window is."""
        from PySide6.QtCore import QTimer

        def _tick() -> None:
            if self._win.isVisible():
                self._refresh_current_page()

        self._page_timer = QTimer(self._win)
        self._page_timer.timeout.connect(_tick)

        def _changed(_row: int = 0) -> None:
            page = self._app_pages.get(self._shell.current_key())
            interval = getattr(page, "interval_ms", 0)
            if interval:
                self._page_timer.start(interval)
                _tick()
            else:
                self._page_timer.stop()

        self._shell.sidebar.currentRowChanged.connect(_changed)
        self._on_page_changed = _changed
        _changed()

    def _refresh_current_page(self) -> None:
        refresh = getattr(self._app_pages.get(self._shell.current_key()), "refresh", None)
        if refresh is not None:
            refresh()

    def _add_snap_banner(self, outer) -> None:
        """Show the missing-permission banner, if there is one. Never raises."""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel

        try:
            from yazses.settingsui.controls import snap_interface_banner

            text = snap_interface_banner()
        except Exception:  # noqa: BLE001 — a diagnostic must not stop the window
            return
        if not text:
            return
        banner = QLabel(text)
        banner.setWordWrap(True)
        # Selectable, because the fix is a command the user has to copy into a
        # terminal and retyping `sudo snap connect yazses:audio-record` by hand
        # from a screenshot is exactly where people give up.
        banner.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        banner.setStyleSheet(
            "QLabel { background: #7a2d2d; color: #ffffff; padding: 10px; "
            "border-radius: 6px; font-weight: 600; }"
        )
        outer.addWidget(banner)

    def _build_general_page(self, model: SettingsModel):
        """The hold-to-talk key, and the one thing about this window worth knowing up front."""
        from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self._build_hotkey_row(model.hotkey))
        layout.addLayout(self._build_theme_row(model.window_theme))

        note = QLabel(
            "Changes are staged, not saved: nothing is written until you click Apply, and "
            "most take effect after a restart. A dot beside a page in the sidebar means it "
            "holds changes you have not applied yet."
        )
        note.setWordWrap(True)
        mute_label(note, "margin-top: 8px;")
        layout.addWidget(note)
        layout.addWidget(privacy_card(self._page_context, _data_dir()))
        return page

    def _build_theme_row(self, current: str):
        """This window's colours: previewed as you choose, saved by Apply."""
        from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel

        line = QHBoxLayout()
        label = QLabel("Window look:")
        line.addWidget(label)
        box = _compact_combo()
        for text, value in THEME_CHOICES:
            box.addItem(text, value)
        box.setCurrentIndex(max(0, box.findData(current)))
        box.setAccessibleName("Window look")
        box.setToolTip(
            "How this window is coloured. 'Match my desktop' leaves the system's own "
            "colours."
        )
        label.setBuddy(box)
        line.addWidget(box)
        line.addStretch(1)
        self._theme_box = box
        self._theme_baseline = current
        box.currentIndexChanged.connect(
            lambda _index: apply_theme(QApplication.instance(), self._win, box.currentData())
        )
        return line

    def _apply_theme(self) -> tuple[bool, str | None]:
        """Save the chosen look if it moved. Returns (changed, error). No restart."""
        box = getattr(self, "_theme_box", None)
        if box is None:  # pragma: no cover - the row is always built
            return False, None
        chosen = str(box.currentData())
        if chosen == self._theme_baseline:
            return False, None
        result = self._controller.set_window_theme(chosen)
        if not result.ok:
            return False, result.error or "Could not save the window look."
        self._theme_baseline = chosen
        return True, None

    def _build_handsfree_page(self):
        """The hands-free controls, on the page itself.

        The page heading already says what they are for; the controls sit straight under it,
        the same as every other page. The panel reads the daemon only while this page is on
        screen (it polls on show and stops on hide) and never opens the camera. Pause, Resume
        and Recenter are its first three Tab stops, so they are the first controls a keyboard
        user reaches after the sidebar (#420).
        """
        from yazses.handsfree.panel_io import gather_panel_inputs, perform_action
        from yazses.settingsui.handsfree_panel import HandsFreePanel

        #: ``{slug: desired}`` for what is staged, replaced (never mutated) so the panel's
        #: worker thread can read it without a lock.
        self._staged_snapshot: dict[str, bool] = {}

        def _ipc(method: str, params: dict) -> Any:
            from yazses.platform import get_platform

            platform = get_platform()
            return platform.ipc_client_factory(platform.paths.ipc_socket).call(method, **params)

        def _gather():
            from yazses.platform import get_platform

            return gather_panel_inputs(
                self._controller.load_config(), get_platform(), _ipc,
                staged=self._staged_snapshot,
            )

        def _write_table(name: str, entries) -> None:
            from yazses.platform import get_platform
            from yazses.system.configedit import set_config_table_array

            set_config_table_array(get_platform().paths.config_file, name, entries)

        def _perform(spec):
            return perform_action(
                spec, ipc=_ipc, write_key=self._controller.write_key, write_table=_write_table
            )

        def _toggle(slug: str, desired: bool) -> None:
            box = self._checkboxes.get(slug)
            if box is not None and box.isEnabled():
                box.setChecked(desired)

        def _apply() -> str:
            self._on_apply()
            return self._hint.text()  # what landed, what is installing, whether to restart

        def _busy() -> str:
            # The settings window disables its own Apply exactly while a package install or a
            # language-profile preparation runs on its worker thread (it never runs two).
            if self._apply_button.isEnabled():
                return ""
            return self._hint.text() or "Packages are being prepared."

        self._handsfree_panel = HandsFreePanel(
            _gather, _perform, toggle_feature=_toggle, apply_staged=_apply,
            apply_busy=_busy, embedded=True,
        )
        return self._handsfree_panel.widget

    def _build_hotkey_row(self, current: str):
        """The hold-to-talk key picker — the one setting everybody changes.

        Above the filter box because it is not a capability and filtering it away
        would be surprising: someone typing "hotkey" into a *feature* filter should
        not make the hotkey control vanish.

        A dropdown rather than a "press a key" capture: the platforms bind eleven
        specific keys, and a capture box would happily accept F13 and then leave
        the user unable to dictate. `SUPPORTED_HOTKEYS` is the same list
        `yazses hotkey set` offers, so the two surfaces cannot disagree.
        """
        from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QVBoxLayout

        from yazses.hotkeys.names import SETTABLE_HOTKEYS

        line = QHBoxLayout()
        label = QLabel("Hold-to-talk key:")
        line.addWidget(label)

        box = QComboBox()
        box.addItems(SETTABLE_HOTKEYS)
        if current in SETTABLE_HOTKEYS:
            box.setCurrentIndex(SETTABLE_HOTKEYS.index(current))
        elif current:
            # A hand-edited config can hold something not offered. Show it rather
            # than silently selecting a different key the user never chose.
            box.insertItem(0, current)
            box.setCurrentIndex(0)
        box.setAccessibleName("Hold-to-talk key")
        box.setToolTip(
            "The key you hold down to dictate. Same list as `yazses hotkey set`.\n"
            "auto = let YazSes pick the usual key for this operating system.\n"
            "right_option / left_option are the macOS names for the alt keys.\n"
            "Applied when you click Apply, and it takes effect after the restart."
        )
        self._hotkey_box = box
        self._hotkey_baseline = current
        line.addWidget(box, 1)

        # "auto" does not say which key to hold; the answer used to live in the tooltip
        # only. Say it beside the box, and keep it right as the choice changes.
        from yazses.settingsui.controls import hotkey_note

        try:
            from yazses.platform import get_platform

            platform_default = str(getattr(get_platform(), "default_hotkey", "") or "")
        except Exception:  # noqa: BLE001 - a note is never worth failing the page for
            platform_default = ""
        note = QLabel()
        note.setWordWrap(True)
        note.setAccessibleName("Hold-to-talk key in effect")

        def _refresh_note(text: str = "") -> None:
            words = hotkey_note(box.currentText(), platform_default)
            note.setText(words)
            note.setVisible(bool(words))

        box.currentTextChanged.connect(_refresh_note)
        _refresh_note()
        self._hotkey_note = note
        # Under the row, not beside it: a note in the row adds its width to the row's
        # minimum and gave the General page a sideways scrollbar at a large font.
        column = QVBoxLayout()
        column.addLayout(line)
        column.addWidget(note)
        return column

    def _build_speech_rows(self, model: SettingsModel):
        """What YazSes hears, how it decodes, and how the text gets out.

        These are the highest-leverage settings in the product and were, until
        recently, reachable only by hand-editing TOML: the window offered 147
        capability toggles and could not change which model transcribed you or what
        language it expected.

        Three of them exist here mainly for the way they can be *wrong*, which is the
        argument for a window over a text editor:

        * **model + language are not independent.** An `.en` checkpoint has no
          language tokens, so pairing it with another language yields fluent English
          nonsense rather than an error. The controller refuses the pair.
        * **compute type is a property of the machine.** An unsupported value raises
          inside the model load and is reported as *"model unavailable"*, naming the
          wrong cause entirely. The list comes from ctranslate2's own answer for this
          CPU, so an unloadable value cannot be picked.
        * **pre-speech padding is the fix for a symptom nobody connects to a
          setting** — the first word of each burst going missing.
        """
        from PySide6.QtWidgets import (
            QFormLayout,
            QGroupBox,
            QLabel,
            QLineEdit,
            QSpinBox,
        )

        from yazses.settingsui.controls import (
            PADDING_MAX_MS,
            PADDING_MIN_MS,
            clamp_padding_ms,
            compute_type_choices,
            injection_backend_choices,
            language_choices,
            model_choices,
            portal_applies,
            portal_consent_choices,
            target_guard_choices,
        )
        from yazses.stt.download import WHISPER_MODELS

        box = QGroupBox("Speech")
        form = QFormLayout(box)

        from yazses.settingsui.language_view import profile_choices

        profile_box = _compact_combo()
        for label, value in profile_choices():
            profile_box.addItem(label, value)
        profile_index = profile_box.findData(model.language_profile)
        if profile_index >= 0:
            profile_box.setCurrentIndex(profile_index)
        profile_box.setAccessibleName("Language profile")
        profile_box.setToolTip(
            "One coherent switch for English or Mandarin. Mandarin profiles set "
            "speech language and Simplified/Traditional output together, repair an "
            "English-only model when needed, prepare missing local artifacts, then "
            "commit the config atomically. Choose Custom / advanced for other "
            "languages or manual model/language combinations."
        )
        self._profile_box = profile_box
        self._profile_baseline = model.language_profile
        self._profile_auto_model: str | None = None
        # Whether the user picked the model themselves since the profile was chosen.
        # It cannot be inferred by comparing the box to _profile_auto_model: choosing a
        # model re-runs the preview, the preview adopts that model as the candidate, and
        # the two are equal again -- so every pick looked automatic.
        self._profile_model_user_choice = False
        form.addRow(QLabel("Language profile:"), profile_box)

        models = model_choices(WHISPER_MODELS, current=model.stt_model)
        model_box = _compact_combo()
        model_box.addItems(models)
        if model.stt_model in models:
            model_box.setCurrentIndex(models.index(model.stt_model))
        model_box.setAccessibleName("Transcription model")
        model_box.setToolTip(
            "Which Whisper checkpoint transcribes your speech.\n"
            "Bigger is more accurate and slower; base.en is the shipped balance.\n"
            "A name ending in .en is English-only and cannot decode any other "
            "language.\n"
            "Same list as `yazses model list`. Takes effect after the restart."
        )
        self._model_box = model_box
        self._model_baseline = model.stt_model
        form.addRow(QLabel("Model:"), model_box)

        languages = language_choices(current=model.language)
        language_box = _compact_combo()
        for label, value in languages:
            language_box.addItem(label, value)
        for index, (_label, value) in enumerate(languages):
            if value == model.language:
                language_box.setCurrentIndex(index)
                break
        language_box.setAccessibleName("Spoken language")
        language_box.setToolTip(
            "The language you dictate in.\n"
            "Auto-detect decides per utterance — useful when you switch languages, "
            "slightly slower and occasionally wrong on short bursts.\n"
            "Anything other than English needs a multilingual model (one without "
            "the .en suffix)."
        )
        self._language_box = language_box
        self._language_baseline = model.language
        form.addRow(QLabel("Language:"), language_box)
        # Shown only while the profile owns the field: a greyed box with no reason looks broken.
        self._language_reason = QLabel(LANGUAGE_REASON)
        self._language_reason.setWordWrap(True)
        form.addRow(QLabel(""), self._language_reason)

        profile_box.currentIndexChanged.connect(
            self._on_language_profile_selection_changed
        )
        model_box.currentTextChanged.connect(
            self._on_language_profile_model_changed
        )
        # An exact profile owns the speech-language field. Custom/advanced mode
        # exposes the low-level language picker instead.
        self._set_language_field_enabled(not bool(model.language_profile))

        computes = compute_type_choices(model.stt_device, current=model.compute_type)
        compute_box = _compact_combo()
        compute_box.addItems(computes)
        if model.compute_type in computes:
            compute_box.setCurrentIndex(computes.index(model.compute_type))
        compute_box.setAccessibleName("Compute type")
        compute_box.setToolTip(
            "How the model's weights are quantised — the accuracy/speed lever "
            "below model size.\n"
            "int8 is the shipped default: fastest on CPU, and the difference on "
            "clean speech is small.\n"
            "float32 is the most accurate and roughly 2-4x slower.\n"
            f"This list is what ctranslate2 reports for {model.stt_device!r} on this "
            "machine, so it cannot offer one that fails to load."
        )
        self._compute_box = compute_box
        self._compute_baseline = model.compute_type
        form.addRow(QLabel("Compute type:"), compute_box)

        prompt_edit = QLineEdit(model.initial_prompt)
        prompt_edit.setPlaceholderText("Names, jargon and spellings to expect — e.g. YazSes, Kubernetes, Seyedkazemi")
        prompt_edit.setAccessibleName("Vocabulary")
        prompt_edit.setToolTip(
            "Words primed into the decoder so it spells them your way.\n"
            "Most useful for proper nouns and domain jargon it keeps getting "
            "wrong — write them as you would say them, separated by commas.\n"
            "`yazses tune` proposes additions here from what you actually dictate.\n"
            "Ignored by the Parakeet engine, which has no prompt input."
        )
        self._prompt_edit = prompt_edit
        self._prompt_baseline = model.initial_prompt
        form.addRow(QLabel("Vocabulary:"), prompt_edit)

        backend_box = _compact_combo()
        # Only what this OS acts on (Windows honours `auto` and `clipboard`; the
        # Linux tools are logged and ignored there), plus the configured value.
        offered = _offered_injection_backends()
        backends = injection_backend_choices(offered, model.injection_backend)
        backend_box.addItems(backends)
        if model.injection_backend in backends:
            backend_box.setCurrentIndex(backends.index(model.injection_backend))
        backend_box.setAccessibleName("Injection backend")
        backend_box.setToolTip(
            "How finished text reaches the focused window.\n"
            "auto = type it (works everywhere, including terminals).\n"
            "clipboard = paste it — faster for long text, but a no-op in terminals.\n"
            "Change this only if text arrives garbled or not at all."
        )
        self._backend_box = backend_box
        self._backend_baseline = model.injection_backend
        form.addRow(QLabel("Text injection:"), backend_box)

        consent_box = _compact_combo()
        for label, value in portal_consent_choices(model.portal_consent):
            consent_box.addItem(label, value)
            if value == model.portal_consent:
                consent_box.setCurrentIndex(consent_box.count() - 1)
        consent_box.setAccessibleName("Desktop portal permission")
        consent_box.setToolTip(
            "On Wayland, typing into another window needs either ydotoold "
            "(`yazses setup`, then log out) or the desktop portal.\n"
            "The portal asks once and then shows a screen-sharing indicator while "
            "it is active — it only ever sends keystrokes, never your screen.\n"
            "Until you choose, dictation pastes via the clipboard instead."
        )
        self._consent_box = consent_box
        self._consent_baseline = model.portal_consent
        form.addRow(QLabel("Desktop portal:"), consent_box)
        if not portal_applies(offered):
            # A Wayland permission. The widget stays built, so Apply still reads an
            # unchanged value from it and writes nothing; only the row is hidden.
            form.setRowVisible(consent_box, False)

        guards = target_guard_choices(current=model.target_guard)
        guard_box = _compact_combo()
        for label, value in guards:
            guard_box.addItem(label, value)
        for index, (_label, value) in enumerate(guards):
            if value == model.target_guard:
                guard_box.setCurrentIndex(index)
                break
        guard_box.setAccessibleName("No text field focused")
        guard_box.setToolTip(
            "What to do when you dictate with no editable field focused, so the "
            "words would go nowhere or land in the wrong place.\n"
            "This is the state the tray icon shows in yellow.\n"
            "The guard only acts when YazSes is confident there is no target, so "
            "it does not interfere with normal dictation."
        )
        self._guard_box = guard_box
        self._guard_baseline = model.target_guard
        form.addRow(QLabel("Nowhere to type:"), guard_box)

        padding = QSpinBox()
        padding.setRange(PADDING_MIN_MS, PADDING_MAX_MS)
        padding.setSingleStep(50)
        padding.setSuffix(" ms")
        padding.setValue(clamp_padding_ms(model.pre_speech_padding_ms))
        padding.setAccessibleName("Pre-speech padding")
        padding.setToolTip(
            "Silence prepended before the audio is decoded.\n"
            "Raise this if the first word of a burst keeps getting cut off — "
            "Whisper needs a moment of lead-in before it starts hearing.\n"
            "Costs nothing but a few milliseconds of decode per burst."
        )
        self._padding_spin = padding
        self._padding_baseline = clamp_padding_ms(model.pre_speech_padding_ms)
        form.addRow(QLabel("Pre-speech padding:"), padding)

        return box

    def _build_audio_rows(self, model: SettingsModel):
        """Microphone and silence threshold — the other two value settings.

        Device enumeration is injected and wrapped: it opens PortAudio, which on a
        machine with no sound card, a busy ALSA device or a container raises. The
        settings window must still open there — every *other* setting is still
        editable, and a window that refuses to appear because a microphone is
        missing is a worse failure than a dropdown with one entry in it.
        """
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QFormLayout,
            QGroupBox,
            QHBoxLayout,
            QLabel,
            QPushButton,
            QSlider,
            QVBoxLayout,
        )

        from yazses.settingsui.controls import (
            VAD_SLIDER_STEPS,
            mic_choices,
            slider_to_threshold,
            threshold_to_slider,
        )

        box = QGroupBox("Audio")
        form = QFormLayout(box)
        # A row too wide for the window puts its field under its label instead of squeezing
        # the label: at a large font "Silence threshold:" was cut to "Silence thre".
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        devices, default_name = self._probe_devices()
        choices = mic_choices(devices, default_name=default_name, pinned=model.microphone)
        mic = _compact_combo()
        for choice in choices:
            mic.addItem(choice.label, choice.value)
        # Select by *value*, not by label: the label carries ● and ★ markers that
        # change with the machine, and matching on it would silently reset the pin.
        for index, choice in enumerate(choices):
            if choice.value == model.microphone:
                mic.setCurrentIndex(index)
                break
        mic.setAccessibleName("Microphone")
        mic.setToolTip(
            "Which microphone to record from. ● is the current system default, "
            "★ is the one pinned here.\n"
            "Pin one only if a device keeps stealing capture — following the "
            "system default is the right state for most people.\n"
            "Same list as `yazses audio devices`."
        )
        self._mic_box = mic
        self._mic_baseline = model.microphone
        self._mic_device_count = len(devices)
        refresh = QPushButton("Refresh")
        refresh.setAccessibleName("Refresh microphones")
        refresh.setToolTip(
            "Look for microphones plugged in since this window opened. "
            "Your selection is kept and nothing is saved."
        )
        refresh.clicked.connect(self._refresh_microphones)
        mic_row = QHBoxLayout()
        mic_row.setContentsMargins(0, 0, 0, 0)
        mic_row.addWidget(mic, 1)
        mic_row.addWidget(refresh)
        form.addRow(QLabel("Microphone:"), mic_row)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, VAD_SLIDER_STEPS)
        slider.setValue(threshold_to_slider(model.vad_threshold))
        slider.setAccessibleName("Silence threshold")
        slider.setToolTip(
            "Audio quieter than this is discarded as silence — the number behind "
            "'Silent audio -- discarding'.\n"
            "Move it left if your speech is being dropped, right if a noisy room "
            "triggers stray transcripts.\n"
            "`yazses mic-level --set` measures a value for you instead of guessing."
        )
        self._vad_slider = slider
        # The *position*, not the float. threshold_to_slider quantises to 1000
        # integer steps, so round-tripping 0.01 yields 0.01001 — comparing floats
        # made an untouched slider look moved and rewrote the key on every Apply.
        self._vad_baseline_pos = threshold_to_slider(model.vad_threshold)

        readout = QLabel(f"{model.vad_threshold:.4g}")
        readout.setStyleSheet(muted_style_for(readout))
        self._vad_readout = readout
        slider.valueChanged.connect(
            lambda pos: readout.setText(f"{slider_to_threshold(pos):.4g}")
        )

        # The live meter. A slider without one is a user guessing at a float; with
        # one they can *see* their voice sitting under the line, which is the
        # question behind every "Silent audio -- discarding" report.
        #
        # Fed from the daemon's status reply rather than by opening the microphone
        # here: the daemon already publishes `audio_level`, it is the process that
        # owns the device, and a second capture stream in this window would fight
        # the one dictation uses.
        from PySide6.QtWidgets import QProgressBar

        meter = QProgressBar()
        meter.setRange(0, 100)
        meter.setTextVisible(False)
        meter.setAccessibleName("Microphone level")
        self._meter = meter
        self._meter_label = QLabel("")
        self._meter_label.setWordWrap(True)
        self._meter_label.setStyleSheet(muted_style_for(self._meter_label))
        self._latest_level: float | None = None

        # Re-judge on drag: tuning against the *saved* threshold would leave you
        # unable to tell when you had moved it far enough.
        slider.valueChanged.connect(lambda _pos: self._refresh_meter())

        wrap = QVBoxLayout()
        wrap.addWidget(slider)
        wrap.addWidget(readout)
        wrap.addWidget(meter)
        wrap.addWidget(self._meter_label)
        form.addRow(QLabel("Silence threshold:"), wrap)
        self._start_level_polling()
        return box

    def _start_level_polling(self) -> None:
        """Poll the daemon for the live input level, on a Qt timer.

        The call runs off the GUI thread, one at a time: a daemon that has stopped answering
        holds it for the client's whole timeout, and asked here every 150 ms that froze the
        window.

        Never raises into the window: no daemon is the ordinary case (the settings
        window opens fine without one), and an unreachable socket must leave the
        meter saying so rather than taking the dialog down.
        """
        from PySide6.QtCore import QTimer

        def _tick() -> None:
            self._background.run("level", self._daemon_status, self._apply_level)

        self._level_timer = QTimer(self._win)
        self._level_timer.timeout.connect(_tick)
        # 150 ms while the window is open — the same cadence the tray uses while
        # recording, fast enough that the bar tracks a syllable.
        self._level_timer.start(150)

    def _apply_level(self, status: dict | None) -> None:
        """Update the meter from one status reply, or from nothing."""
        if status is None:
            self._latest_level = None
            self._recording = False
        else:
            try:
                self._latest_level = float(status.get("audio_level") or 0.0)
            except (TypeError, ValueError):
                self._latest_level = None
            # The daemon only updates `audio_level` while a hold is in progress —
            # idle it reports 0.0. Without this distinction the meter would say
            # "below the line" whenever you were not speaking, which is a claim
            # about your microphone rather than about the fact that nothing is
            # listening. Caught by running it against the live daemon.
            self._recording = str(status.get("state") or "").lower() == "recording"
        self._refresh_meter()

    def _refresh_meter(self) -> None:
        from yazses.settingsui.controls import meter_reading, slider_to_threshold

        meter = getattr(self, "_meter", None)
        if meter is None:  # pragma: no cover - built together with the slider
            return
        if self._latest_level is None:
            meter.setValue(0)
            # Deliberately not "silent": that would be a claim about the
            # microphone, and with no daemon we do not have one.
            self._meter_label.setText("YazSes is not running, so there is no level to show.")
            return

        if not getattr(self, "_recording", False):
            meter.setValue(0)
            self._meter_label.setText(
                "Hold your dictation key and speak — the bar shows whether you clear the line."
            )
            return

        threshold = slider_to_threshold(self._vad_slider.value())
        position, above = meter_reading(self._latest_level, threshold)
        meter.setValue(position)
        self._meter_label.setText(
            "Your voice is above the line — this would be transcribed."
            if above
            else "Below the line — audio this quiet is discarded as silence."
        )

    def _refresh_microphones(self) -> None:
        """Re-list the microphones, keeping whatever is selected and staging nothing.

        Runs on the GUI thread, like the probe that builds the page; it is a click the
        user asked for. The real enumerator reports a PortAudio failure by returning an
        empty list rather than raising, so an empty result while the list already held
        devices is treated as a failed refresh, like an exception: the list and the
        selection stay as they were and the footer hint says so. (A genuine "every
        microphone was unplugged" looks the same and is kept the same way.) Signals are
        blocked while the items are rebuilt so the page is not marked dirty, and the
        selection is restored by value, not by label. The star follows the saved pin,
        not the staged choice.
        """
        mic = getattr(self, "_mic_box", None)
        if mic is None:
            return
        try:
            from yazses.audio.devices import current_default_input_name, list_input_devices

            devices, default_name = list_input_devices(), current_default_input_name()
        except Exception:  # noqa: BLE001 - keep the existing list
            log.debug("could not re-enumerate input devices", exc_info=True)
            self._hint.setText(_MIC_REFRESH_FAILED)
            return
        if not devices and getattr(self, "_mic_device_count", 0) > 0:
            self._hint.setText(_MIC_REFRESH_FAILED)
            return
        if self._hint.text() == _MIC_REFRESH_FAILED:
            self._hint.setText("")
        from yazses.bidi import wrap_user_text
        from yazses.settingsui.controls import mic_choices

        selected = mic.currentData()
        selected = self._mic_baseline if selected is None else selected
        choices = mic_choices(devices, default_name=default_name, pinned=self._mic_baseline)
        entries = [(choice.label, choice.value) for choice in choices]
        if not any(value == selected for _label, value in entries):
            # A staged (unsaved) choice whose device is gone: keep it selected and say why.
            entries.append((f"{wrap_user_text(selected)} (not connected)", selected))
        blocked = mic.blockSignals(True)
        try:
            mic.clear()
            for label, value in entries:
                mic.addItem(label, value)
            for index, (_label, value) in enumerate(entries):
                if value == selected:
                    mic.setCurrentIndex(index)
                    break
        finally:
            mic.blockSignals(blocked)
        self._mic_device_count = len(devices)

    def _probe_devices(self):
        """(devices, default_name), or ([], None) when audio cannot be opened."""
        try:
            from yazses.audio.devices import current_default_input_name, list_input_devices

            return list_input_devices(), current_default_input_name()
        except Exception:  # noqa: BLE001 - a missing sound card must not block the window
            log.debug("could not enumerate input devices for the settings window", exc_info=True)
            return [], None

    def _build_filter_box(self):
        """The filter box. Mirrors `yazses features --on/--tier/--category`.

        Two hundred rows in one scroll means the only way to reach a capability
        was to pass every other one — and a row you never reach cannot explain
        itself, however good its help text is.
        """
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

        wrap = QVBoxLayout()
        wrap.setContentsMargins(16, 0, 16, 4)
        line = QHBoxLayout()
        line.addWidget(QLabel("Search:"))

        box = QLineEdit()
        box.setPlaceholderText("Search capabilities — name, category, or what it does (Ctrl+F)")
        box.setClearButtonEnabled(True)
        box.setToolTip(
            "Matches the name, the toggle name, the category and the description,"
            " so 'stutter' finds Dysfluency-Friendly.\n"
            "on: / off: — only what is currently enabled or disabled\n"
            "tier:core|on|rec|opt|exp — only one recommendation tier"
        )
        box.setAccessibleName("Filter capabilities")
        box.textChanged.connect(self._on_filter_changed)
        self._filter_box = box
        line.addWidget(box, 1)
        wrap.addLayout(line)

        # The syntax used to live only in a tooltip, which nobody finds unprompted.
        syntax = QLabel(
            "Type a word to search. Add on: or off: to show only enabled or disabled "
            "features, or tier: plus a tier name (core, on, rec, opt, exp) to show one tier."
        )
        syntax.setWordWrap(True)
        syntax.setStyleSheet(muted_style_for(syntax))
        wrap.addWidget(syntax)

        self._filter_status = QLabel("")
        self._filter_status.setWordWrap(True)
        self._filter_status.setStyleSheet(muted_style_for(self._filter_status))
        wrap.addWidget(self._filter_status)
        return wrap

    def _on_filter_changed(self, query: str) -> None:
        """Hide what does not match — and any category left with nothing in it.

        Only visibility changes. A hidden row keeps its staged state, so filtering
        mid-edit can never quietly discard a change or exclude one from Apply.
        """
        self._refresh_features_view()

    def _build_features_page(self, model: SettingsModel):
        """The capability list: a category column beside the rows, the filter on top.

        The rows scroll on their own, in the page's full height. Before this they were the
        last child of a single column and got whatever the controls above left over —
        about 70 px at the default window size — which is why the largest part of the
        product could not be seen.
        """
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QFrame,
            QGroupBox,
            QHBoxLayout,
            QLabel,
            QListWidget,
            QListWidgetItem,
            QScrollArea,
            QVBoxLayout,
            QWidget,
        )

        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self._build_filter_box())

        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)

        cats = QListWidget()
        cats.setFixedWidth(244)
        cats.setFrameShape(QFrame.Shape.NoFrame)
        # Long names ("Conversation & recording capture") wrap instead of clipping, and a
        # horizontal scrollbar would only ever mean something was cut off.
        cats.setWordWrap(True)
        cats.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        cats.setTextElideMode(Qt.TextElideMode.ElideNone)
        cats.setStyleSheet(
            "QListWidget { background: transparent; }"
            "QListWidget::item { padding: 6px 8px; border-radius: 5px; }"
            "QListWidget::item:selected { background: palette(highlight);"
            " color: palette(highlighted-text); }"
            f"QListWidget::item:focus {{ {FOCUS_RING_CSS} }}"
        )
        cats.setAccessibleName("Capability categories")
        cats.setAccessibleDescription(
            "Show one category of capabilities, or All. The numbers are how many are on "
            "out of how many; while you filter they are how many match."
        )
        cats.setToolTip("Pick a category to show only its capabilities.")
        self._category_list = cats
        everything = QListWidgetItem("All capabilities")
        everything.setData(Qt.ItemDataRole.UserRole, "")
        cats.addItem(everything)
        for group in model.groups:
            item = QListWidgetItem(group.category)
            item.setData(Qt.ItemDataRole.UserRole, group.category)
            if group.blurb:
                item.setToolTip(group.blurb)
            cats.addItem(item)
        cats.setCurrentRow(0)
        cats.currentRowChanged.connect(self._on_category_selected)
        split.addWidget(cats)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._feature_scroll = scroll
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(4, 0, 4, 0)

        # (group_box, category, [(slug, row_widget), ...]) — everything the filter
        # needs to hide a row and, when a whole category empties, its heading too.
        self._group_widgets: list[tuple[Any, str, list[tuple[str, Any]]]] = []
        for group in model.groups:
            # "Commands & automation": a bare & is a Qt mnemonic marker and rendered as "_a".
            box = QGroupBox(group.category.replace("&", "&&"))
            box_layout = QVBoxLayout(box)
            if group.blurb:
                blurb = QLabel(group.blurb)
                blurb.setWordWrap(True)
                blurb.setStyleSheet(muted_style_for(blurb))
                box_layout.addWidget(blurb)
            members: list[tuple[str, Any]] = []
            for row in group.rows:
                # A QWidget per row, not a bare layout: Qt can hide a widget, and
                # there is no equivalent for a layout short of walking its items.
                holder = QWidget()
                holder.setObjectName("featureRow")
                holder.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                holder.setStyleSheet(_ROW_STYLE)
                layout = self._build_row(row)
                layout.setContentsMargins(6, 4, 6, 4)
                holder.setLayout(layout)
                box_layout.addWidget(holder)
                members.append((row.slug, holder))
                self._row_holders[row.slug] = holder
            self._group_widgets.append((box, group.category, members))
            body_layout.addWidget(box)
        body_layout.addStretch(1)
        scroll.setWidget(body)
        split.addWidget(scroll, 1)
        outer.addLayout(split, 1)

        self._refresh_features_view()
        return page

    def _on_category_selected(self, row: int) -> None:
        item = self._category_list.item(row) if row >= 0 else None
        value = str(item.data(self._user_role()) or "") if item is not None else ""
        self._selected_category = value or None
        self._refresh_features_view()
        self._feature_scroll.verticalScrollBar().setValue(0)

    @staticmethod
    def _user_role():
        from PySide6.QtCore import Qt

        return Qt.ItemDataRole.UserRole

    def _refresh_features_view(self) -> None:
        """Re-judge what the Features page shows: the filter, the category, and the counts.

        One function owns every visibility decision on the page, because two controls (the
        filter and the category column) hide the same section widgets, and two writers to
        one `setVisible` is how a category the filter had emptied came back. Only
        visibility changes — a hidden row keeps its staged state.
        """
        from PySide6.QtCore import QSize, Qt

        query = self._filter_box.text()
        filtering = bool(query.strip())
        entries = category_entries(
            self._model.groups, lambda slug: self._checkboxes[slug].isChecked(), query
        )
        selected = effective_selection(self._selected_category, entries, filtering=filtering)

        cats = self._category_list
        cats.blockSignals(True)
        try:
            all_item = cats.item(0)
            total_on = sum(e.enabled for e in entries)
            total = sum(e.total for e in entries)
            matching_all = sum(e.matching for e in entries)
            all_item.setText(
                f"All capabilities · {matching_all} match" if filtering
                else f"All capabilities · {total_on}/{total}"
            )
            for index, entry in enumerate(entries, start=1):
                item = cats.item(index)
                item.setText(category_item_text(entry, filtering=filtering))
                # Hidden, not greyed: a disabled item's text was unreadable on a light
                # theme, and a category the filter emptied has nothing to offer anyway.
                item.setHidden(not category_selectable(entry, filtering=filtering))
            target = 0 if selected is None else 1 + next(
                i for i, e in enumerate(entries) if e.category == selected
            )
            if cats.currentRow() != target:
                cats.setCurrentRow(target)
            # New text can need a second line. Qt sizes a wrapped item from the text it was
            # first laid out with, and in practice clipped "Commands & automation · 0/13"
            # to "…"; so each item's height is measured from its own wrapped text.
            metrics = cats.fontMetrics()
            for index in range(cats.count()):
                item = cats.item(index)
                wrapped = metrics.boundingRect(
                    0, 0, _CATEGORY_TEXT_WIDTH, 10_000,
                    int(Qt.TextFlag.TextWordWrap), item.text(),
                )
                item.setSizeHint(QSize(0, wrapped.height() + 14))
            cats.doItemsLayout()
        finally:
            cats.blockSignals(False)

        for (box, category, members), entry in zip(self._group_widgets, entries, strict=True):
            for slug, holder in members:
                holder.setVisible(matches(self._rows[slug], query, category=category))
            box.setVisible(
                section_visible(category, selected=selected, matching=entry.matching)
            )
        matching, total_rows = visible_counts(self._model.groups, query)
        status = describe_filter(matching, total_rows, query)
        self._filter_status.setText(status)
        # Empty, it would still reserve a line of space between the search box and the list.
        self._filter_status.setVisible(bool(status))

    def _install_shortcuts(self) -> None:
        """Ctrl+F: jump to the capability search. Ctrl+Return: Apply. (Ctrl+1..9 are the shell's.)"""
        from PySide6.QtGui import QKeySequence, QShortcut

        self._find_shortcut = QShortcut(QKeySequence.StandardKey.Find, self._win)
        self._find_shortcut.activated.connect(self._focus_filter)
        # Through the button, so a disabled Apply (an install is running) stays disabled.
        # Ctrl+Enter is the keypad's Enter key, so both Enter keys work.
        self._apply_shortcuts = [
            QShortcut(QKeySequence(sequence), self._win) for sequence in ("Ctrl+Return", "Ctrl+Enter")
        ]
        for shortcut in self._apply_shortcuts:
            shortcut.activated.connect(lambda: self._apply_button.click())

    def _focus_filter(self) -> None:
        self._shell.select("features")
        self._filter_box.setFocus()
        self._filter_box.selectAll()

    def _wire_dirty_markers(self) -> None:
        """Re-judge the sidebar marks whenever a form control moves."""
        for _baseline, widget_attr, _read in _FORM_FIELDS:
            widget = getattr(self, widget_attr, None)
            if widget is None:  # pragma: no cover - the rows are always built
                continue
            for signal in ("currentIndexChanged", "valueChanged", "textChanged"):
                if hasattr(widget, signal):
                    getattr(widget, signal).connect(lambda *_a: self._refresh_markers())
                    break

    def _changed_fields(self) -> list[str]:
        """Baseline names of the form controls whose value differs from what is saved."""
        changed: list[str] = []
        for baseline_attr, widget_attr, read in _FORM_FIELDS:
            widget = getattr(self, widget_attr, None)
            if widget is None:  # pragma: no cover - the rows are always built
                continue
            value = read(widget)
            # Same rule as Apply: no answer, or an empty hotkey, means "nothing chosen" and
            # Apply skips it — so it must not light a marker for a change Apply would not make.
            if value is None or (baseline_attr == "_hotkey_baseline" and not value):
                continue
            if value != getattr(self, baseline_attr, value):
                changed.append(baseline_attr)
        return changed

    def _dirty_pages(self) -> frozenset[str]:
        """The pages holding a change Apply has not written: the sidebar dots' one source."""
        return dirty_page_keys(
            staged_features=len(self._pending), changed_fields=self._changed_fields()
        )

    def _refresh_markers(self) -> None:
        """Repaint what mirrors unapplied state: the sidebar dots and the staged-row accents.

        Cheap enough to run on every slider tick. The category counts are not here — they
        follow the capability boxes and are redone by :meth:`_refresh_staged_views`.
        """
        self._shell.mark(self._dirty_pages())
        staged = {slug for slug, _desired in self._pending.items()}
        for slug in staged ^ self._staged_rows:
            holder = self._row_holders.get(slug)
            if holder is not None:
                holder.setStyleSheet(_ROW_STYLE_STAGED if slug in staged else _ROW_STYLE)
        self._staged_rows = staged

    def _refresh_staged_views(self) -> None:
        """After a capability box moved, was reset, or was applied: marks and counts."""
        self._switches.sync()
        self._refresh_markers()
        self._refresh_features_view()

    def _build_row(self, row: SettingRow):
        from PySide6.QtWidgets import (
            QCheckBox,
            QHBoxLayout,
            QLabel,
            QToolButton,
            QVBoxLayout,
        )

        card = help_html(row)
        spoken = accessible_description(row)

        line = QVBoxLayout()
        top = QHBoxLayout()
        cb = QCheckBox(row.label)
        cb.setChecked(row.enabled)
        cb.setEnabled(row.toggleable)
        cb.setToolTip(card)
        # A disabled QCheckBox does not show its tooltip on every platform, and a
        # greyed row is exactly the one people need explained ("why can't I turn
        # this on?"). The description is on the row's ? button either way.
        cb.setAccessibleDescription(spoken)
        cb.toggled.connect(lambda checked, r=row: self._on_toggled(r, checked))
        self._checkboxes[row.slug] = cb
        top.addWidget(cb)
        top.addStretch(1)

        info = QToolButton()
        info.setText("?")
        info.setAutoRaise(True)
        info.setToolTip(card)
        info.setAccessibleName(f"Details about {row.label}")
        info.setAccessibleDescription(spoken)
        info.clicked.connect(lambda _checked=False, r=row: self._show_details(r))
        self._info_buttons[row.slug] = info
        top.addWidget(info)
        line.addLayout(top)

        subtitle = QLabel(summary_line(row))
        subtitle.setWordWrap(True)
        subtitle.setToolTip(card)
        subtitle.setStyleSheet(muted_style_for(subtitle, "margin-left: 24px;"))
        line.addWidget(subtitle)
        return line

    def _show_details(self, row: SettingRow) -> None:
        """The same card the tooltip shows, in a dialog you can reach and read.

        Not a tooltip: hover is unreachable by keyboard, unavailable on touch,
        and never announced by a screen reader — and it disappears while you are
        still reading it.
        """
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self._win)
        box.setWindowTitle(row.label)
        box.setTextFormat(_rich_text())
        box.setText(help_html(row))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def _on_toggled(self, row: SettingRow, checked: bool) -> None:
        if not row.toggleable:
            return
        if checked and row.experimental and not self._pending.is_confirmed(row.slug):
            if not self._confirm_experimental(row):
                # Declined: put the box back without staging anything.
                self._set_checked_silently(row.slug, self._pending.baseline(row.slug))
                return
            self._pending.confirm(row.slug)
        self._pending.stage(row.slug, checked)
        self._show_staged()

    def _set_checked_silently(self, slug: str, checked: bool) -> None:
        """Move a checkbox without re-entering :meth:`_on_toggled`."""
        cb = self._checkboxes[slug]
        cb.blockSignals(True)
        cb.setChecked(checked)
        cb.blockSignals(False)

    def _show_staged(self) -> None:
        self._staged_snapshot = dict(self._pending.items())
        count = len(self._pending)
        self._hint.setText(
            f"{count} change(s) staged — click Apply, then restart the daemon."
            if count else ""
        )
        self._refresh_staged_views()

    def _on_restore_defaults(self) -> None:
        """Move every switch back to its shipped state — staged, not written.

        Restricted to rows that are actually toggleable here, so a reset can
        never stage a greyed-out row and hand the user an Apply failure they
        cannot act on.
        """
        diff = defaults_diff(
            self._defaults,
            self._pending,
            toggleable=[slug for slug, row in self._rows.items() if row.toggleable],
        )
        labels = {slug: row.label for slug, row in self._rows.items()}
        if not diff:
            self._hint.setText(reset_message(diff, labels))
            return
        if not self._confirm_reset(diff, labels):
            return

        for slug, desired in diff:
            self._pending.stage(slug, desired)
            self._set_checked_silently(slug, desired)
        # Defaults never include an experimental capability (they are, by
        # definition, not advised), so a reset only ever turns those off and no
        # confirmation is spent here. `PendingChanges.stage` drops rows that are
        # already at their baseline, so a reset stages only genuine changes.
        self._show_staged()

    def _confirm_reset(self, diff, labels) -> bool:
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            self._win,
            "Restore default settings?",
            f"{len(diff)} capabilit{'y' if len(diff) == 1 else 'ies'} will go back "
            f"to the state a fresh install ships with.\n\n"
            + reset_message(diff, labels),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_experimental(self, row: SettingRow) -> bool:
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.warning(
            self._win,
            "Experimental feature",
            f"{row.label} is experimental — {row.why}\n\nEnable it anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _selected_language_profile(self) -> str:
        box = getattr(self, "_profile_box", None)
        if box is None:
            return ""
        value = box.currentData()
        return str(value or "")

    def _language_profile_transaction_pending(self) -> bool:
        profile = self._selected_language_profile()
        return bool(profile and profile != self._profile_baseline)

    def _language_profile_model_override(self) -> str | None:
        """The model the user chose themselves, or None to follow the profile."""

        if not self._profile_model_user_choice:
            return None
        chosen = self._model_box.currentText().strip() if self._model_box else ""
        return chosen or None

    def _set_language_field_enabled(self, enabled: bool) -> None:
        """The Language box is editable only under Custom / advanced; the reason shows otherwise."""
        self._language_box.setEnabled(enabled)
        self._language_reason.setVisible(not enabled)

    def _on_language_profile_selection_changed(self, _index: int) -> None:
        profile = self._selected_language_profile()
        self._set_language_field_enabled(not bool(profile))
        self._profile_model_user_choice = False
        if not profile:
            self._profile_auto_model = None
            return
        if profile != self._profile_baseline:
            self._refresh_language_profile_preview()

    def _on_language_profile_model_changed(self, _text: str) -> None:
        if self._profile_syncing:
            return
        self._profile_model_user_choice = True
        if self._language_profile_transaction_pending():
            self._refresh_language_profile_preview()

    def _refresh_language_profile_preview(self) -> None:
        """Project a profile into the existing model/language controls, no I/O."""

        if self._profile_syncing:
            return
        profile = self._selected_language_profile()
        if not profile:
            return
        prepared, error = self._controller.preview_language_profile(
            profile,
            model=self._language_profile_model_override(),
        )
        if error or prepared is None:
            self._hint.setText(error or "Could not preview the language profile.")
            return

        self._profile_syncing = True
        try:
            candidate = prepared.candidate_stt
            self._profile_auto_model = candidate.model
            if self._model_box.currentText().strip() != candidate.model:
                self._model_box.setCurrentText(candidate.model)
            language_index = self._language_box.findData(candidate.language)
            if language_index >= 0:
                self._language_box.setCurrentIndex(language_index)
        finally:
            self._profile_syncing = False

        from yazses.settingsui.language_view import preview_hint

        self._hint.setText(preview_hint(prepared))

    def _confirm_language_requirements(self, prepared) -> bool:
        """Confirm network/package work before the worker starts spending bandwidth."""

        from yazses.settingsui.language_view import confirmation_message

        message = confirmation_message(prepared)
        if message is None:
            return True
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            self._win,
            "Prepare language profile?",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _start_language_profile_apply(self) -> tuple[bool, str | None]:
        """Preview once more, then start the shared transaction on a QThread."""

        if not self._language_profile_transaction_pending():
            return False, None
        if self._language_thread is not None:
            return False, "A language change is already running."

        profile = self._selected_language_profile()
        model_override = self._language_profile_model_override()
        prepared, error = self._controller.preview_language_profile(
            profile,
            model=model_override,
        )
        if error or prepared is None:
            return False, error or "Could not preview the language profile."
        if prepared.requirements.blocked_reason:
            return False, prepared.requirements.blocked_reason
        if prepared.requirements.missing_imports and not self._auto_install:
            return False, (
                "The Chinese script dependency is missing and automatic installs "
                "are disabled."
            )
        if not self._confirm_language_requirements(prepared):
            return False, "Language profile was not applied."

        self._start_language_worker(profile, model_override)
        return True, None

    def _start_language_worker(self, profile: str, model: str | None) -> None:
        from PySide6.QtCore import QThread

        from yazses.settingsui.worker import LanguageWorker

        self._apply_button.setEnabled(False)
        self._hint.setText(f"Preparing language profile {profile}…")
        thread = QThread(self._win)
        worker = LanguageWorker(
            profile,
            self._controller.apply_language_profile,
            model=model,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_language_progress)
        worker.finished.connect(self._on_language_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._language_thread, self._language_worker = thread, worker
        thread.start()

    def _on_language_progress(self, line: str) -> None:
        self._hint.setText(line)

    def _on_apply(self) -> None:
        profile_transaction = self._language_profile_transaction_pending()
        report = self._controller.apply(self._pending)
        hotkey_changed, hotkey_error = self._apply_hotkey()
        theme_changed, theme_error = self._apply_theme()
        audio_changed, audio_errors = self._apply_audio()
        speech_changed, speech_errors = self._apply_speech(
            skip_profile_owned=profile_transaction
        )
        language_started, language_error = self._start_language_profile_apply()
        if language_error:
            speech_errors.append(language_error)
        # Custom / advanced stores nothing of its own, so choosing it is settled by this
        # Apply. Left on the old profile, the page stayed "unapplied" for ever and choosing
        # that profile again was taken as no change, so nothing was written.
        if not self._selected_language_profile():
            self._profile_baseline = ""

        # Re-sync every checkbox with what actually landed: a row that failed
        # keeps its staged position (so Apply can be retried) but must not be
        # left claiming a state the config file does not have.
        still_staged = {slug for slug, _ in self._pending.items()}
        self._sync_target_guard(still_staged)
        for slug in self._checkboxes:
            if slug not in still_staged:
                self._set_checked_silently(slug, self._pending.baseline(slug))
        # The baselines moved (hotkey, speech, audio) and the staged set emptied: the
        # sidebar dots, the row accents and the category counts must follow.
        self._refresh_staged_views()

        # Advice for capabilities that read ON yet change nothing in this configuration
        # (the CLI prints the same after `features enable`). Read after every write above
        # so a language chosen in this same Apply counts. While a language profile is still
        # being prepared that write has not landed and the advice could be wrong, so the
        # slugs are kept and `_on_language_finished` reads the advice once the language is
        # settled.
        if language_started:
            self._pending_caveat_slugs = list(report.enabled)
        else:
            self._pending_caveat_slugs = []
            report.caveats.update(self._controller.caveats_for(report.enabled))

        summary = self._summarise(report)
        if theme_changed:
            # "Nothing to apply." would contradict the line saying the look was saved.
            others = report.applied or report.errors or report.unconfirmed
            summary = f"Window look saved. {summary if others else ''}".strip()
        if hotkey_changed:
            summary = f"Hold-to-talk key set to {self._hotkey_baseline}. {summary}".strip()
        if speech_changed:
            summary = f"Speech settings saved. {summary}".strip()
        if language_started:
            summary = f"Language profile is being prepared. {summary}".strip()
        self._hint.setText(summary)

        errors = [
            *report.errors,
            *([hotkey_error] if hotkey_error else []),
            *([theme_error] if theme_error else []),
            *audio_errors,
            *speech_errors,
        ]
        if errors:
            self._warn("Some settings were not saved", "\n".join(errors))

        base_restart_needed = bool(
            report.applied or hotkey_changed or audio_changed or speech_changed
        )
        self._restart_base_needed = base_restart_needed

        # Never run two package/network workers at once. A language profile may need
        # OpenCC/model preparation; capability packages from this same Apply wait
        # until that transaction finishes.
        if language_started:
            self._install_after_language = (
                dict(report.missing_packages) if report.missing_packages else None
            )
        else:
            self._install_after_language = None
            self._install_missing(report.missing_packages)

        restart_needed = base_restart_needed or language_started
        if restart_needed:
            if self._language_thread is not None or self._install_thread is not None:
                self._restart_when_installed = summary
                self._hint.setText(
                    f"{self._hint.text()} A restart will be offered once preparation finishes."
                )
            else:
                self._offer_restart(summary)

    def _sync_target_guard(self, still_staged: set[str]) -> None:
        """Make the two controls of ``[injection] target_guard`` agree after an Apply.

        The "Nowhere to type" box and the Text-target guard capability write the same key.
        Left alone, the one not used went on showing the old value, and choosing that value
        again was taken as no change. A choice that failed to save stays on screen.
        """
        try:
            saved = self._controller.load_config().injection.target_guard
        except Exception:  # noqa: BLE001 - the window keeps what it shows
            return
        box = self._guard_box
        if box.currentData() == self._guard_baseline:
            index = box.findData(saved)
            if index >= 0:
                self._guard_baseline = saved
                box.setCurrentIndex(index)
        if "target-guard" in self._checkboxes and "target-guard" not in still_staged:
            self._pending.settle("target-guard", saved != "off")

    def _on_language_finished(self, result) -> None:
        """Settle the profile controls, then continue any deferred feature installs."""

        self._language_thread = self._language_worker = None
        language_summary = ""

        if result.ok and result.prepared is not None:
            prepared = result.prepared
            candidate = prepared.candidate_stt
            profile = prepared.plan.canonical_profile
            self._profile_syncing = True
            try:
                index = self._profile_box.findData(profile)
                if index >= 0:
                    self._profile_box.setCurrentIndex(index)
                self._model_box.setCurrentText(candidate.model)
                language_index = self._language_box.findData(candidate.language)
                if language_index >= 0:
                    self._language_box.setCurrentIndex(language_index)
                self._set_language_field_enabled(False)
            finally:
                self._profile_syncing = False

            self._profile_baseline = profile
            self._profile_auto_model = None
            self._profile_model_user_choice = False
            self._model_baseline = candidate.model
            self._language_baseline = candidate.language
            self._refresh_markers()  # the baselines just moved to what was saved
            language_summary = f"Language profile set to {profile}."
            if self._restart_when_installed is not None:
                self._restart_when_installed = (
                    f"{language_summary} {self._restart_when_installed}".strip()
                )
        else:
            error = getattr(result, "error", "") or "Language profile change failed."
            self._warn("Language profile was not applied", error)
            if not self._restart_base_needed:
                # The pending restart existed only because the language worker had
                # started. Its config did not land, so there is nothing to restart.
                self._restart_when_installed = None

        # The advice for capabilities ticked in the same Apply, now that the language is the
        # one actually configured (a failed write leaves the old language, which is what the
        # advice must then be judged against).
        advice_slugs, self._pending_caveat_slugs = self._pending_caveat_slugs, []
        advice = "  ".join(self._controller.caveats_for(advice_slugs).values())
        if advice:
            language_summary = f"{language_summary}  {advice}".strip()
            if self._restart_when_installed is not None:
                self._restart_when_installed = f"{self._restart_when_installed}  {advice}"

        deferred = self._install_after_language
        self._install_after_language = None
        if deferred:
            self._install_missing(deferred)

        if self._install_thread is not None:
            # Existing install-finished logic owns the final restart offer.
            self._restart_base_needed = False
            return

        self._apply_button.setEnabled(True)
        pending, self._restart_when_installed = self._restart_when_installed, None
        should_restart = self._restart_base_needed or bool(
            result.ok and result.restart_required
        )
        self._restart_base_needed = False
        if pending is not None and should_restart:
            self._offer_restart(pending)
        elif language_summary:
            self._hint.setText(language_summary)


    def _apply_audio(self) -> tuple[bool, list[str]]:
        """Save the microphone and threshold if they moved. Returns (changed, errors).

        Each is written independently: a failing microphone write must not discard
        a threshold the user also just set.
        """
        changed = False
        errors: list[str] = []

        mic = getattr(self, "_mic_box", None)
        if mic is not None:
            chosen = mic.currentData()
            if chosen is not None and chosen != self._mic_baseline:
                result = self._controller.set_microphone(chosen)
                if result.ok:
                    self._mic_baseline = chosen
                    changed = True
                else:
                    errors.append(result.error or "Could not save the microphone.")

        slider = getattr(self, "_vad_slider", None)
        if slider is not None:
            from yazses.settingsui.controls import slider_to_threshold

            position = slider.value()
            if position != self._vad_baseline_pos:
                result = self._controller.set_vad_threshold(slider_to_threshold(position))
                if result.ok:
                    self._vad_baseline_pos = position
                    changed = True
                else:
                    errors.append(result.error or "Could not save the threshold.")

        return changed, errors

    def _apply_speech(
        self,
        *,
        skip_profile_owned: bool = False,
    ) -> tuple[bool, list[str]]:
        """Save the model, language and injection backend if they moved.

        Separate from `_apply_audio` for the same reason the hotkey is: these are
        not the microphone, they fail for their own reasons, and folding their
        errors into a report about audio devices would misdescribe both.

        **The model and the language are judged as a pair.** A half that moved in
        this window is passed explicitly; an untouched one is read back from the
        config, which the CLI or an editor may have changed since the window
        opened. Widening the model and moving off English in one Apply is the
        single most likely thing a non-English user does here. Validating each
        against whatever is *stored* would refuse it: the language would be checked
        against the English-only model it is in the middle of replacing. Relying on
        the model's write landing first and being read back would work, but only by
        accident of ordering and a synchronous writer — so each setter is told a
        counterpart the user changed.

        A refused value is deliberately left showing in its box rather than being
        restored: the user's intent is still on screen next to the error that
        explains it, so the fix is one more change rather than a re-selection.
        """
        changed = False
        errors: list[str] = []

        # What the user has on screen right now, regardless of which boxes moved.
        chosen_model = self._model_box.currentText().strip() if self._model_box else ""
        chosen_language = self._language_box.currentData() if self._language_box else ""
        if chosen_language is None:
            chosen_language = ""
        # None tells a setter to read that half from the config as it is now.
        new_model = chosen_model if chosen_model != self._model_baseline else None
        new_language = (
            chosen_language if chosen_language != self._language_baseline else None
        )

        # How to read each widget. A combo box answers with its text or its hidden
        # data, a line edit and a spin box with neither — so the reader travels with
        # the row instead of a `use_data` flag that only ever described combo boxes.
        def _text(widget):
            return widget.currentText().strip()

        def _data(widget):
            return widget.currentData()

        def _line(widget):
            return widget.text()

        def _number(widget):
            return int(widget.value())

        for attr, baseline_attr, setter, what, read in (
            (
                "_model_box",
                "_model_baseline",
                lambda value: self._controller.set_stt_model(value, language=new_language),
                "model",
                _text,
            ),
            (
                "_language_box",
                "_language_baseline",
                lambda value: self._controller.set_language(value, model=new_model),
                "language",
                _data,
            ),
            (
                "_compute_box",
                "_compute_baseline",
                self._controller.set_compute_type,
                "compute type",
                _text,
            ),
            (
                "_prompt_edit",
                "_prompt_baseline",
                self._controller.set_initial_prompt,
                "vocabulary",
                _line,
            ),
            (
                "_backend_box",
                "_backend_baseline",
                self._controller.set_injection_backend,
                "text injection backend",
                _text,
            ),
            (
                "_consent_box",
                "_consent_baseline",
                self._controller.set_portal_consent,
                "desktop portal permission",
                _data,
            ),
            (
                "_guard_box",
                "_guard_baseline",
                self._controller.set_target_guard,
                "no-text-target guard",
                _data,
            ),
            (
                "_padding_spin",
                "_padding_baseline",
                self._controller.set_pre_speech_padding,
                "pre-speech padding",
                _number,
            ),
        ):
            if skip_profile_owned and attr in {"_model_box", "_language_box"}:
                continue
            widget = getattr(self, attr, None)
            if widget is None:  # pragma: no cover - the rows are always built
                continue
            chosen = read(widget)
            if chosen is None:
                continue
            if chosen == getattr(self, baseline_attr):
                continue
            result = setter(chosen)
            if result.ok:
                setattr(self, baseline_attr, chosen)
                changed = True
            else:
                errors.append(result.error or f"Could not save the {what}.")

        return changed, errors

    def _apply_hotkey(self) -> tuple[bool, str | None]:
        """Save the picked hotkey if it moved. Returns (changed, error).

        Separate from the feature apply because it is not a feature: it has its
        own validation, its own failure message, and it must not be silently
        rolled into a report about capability rows.
        """
        box = getattr(self, "_hotkey_box", None)
        if box is None:  # pragma: no cover - the row is always built
            return False, None
        chosen = box.currentText().strip()
        if not chosen or chosen == self._hotkey_baseline:
            return False, None

        result = self._controller.set_hotkey(chosen)
        if not result.ok:
            # Put the box back on the value that is actually in the config, so the
            # window never shows a key it failed to save as though it were set.
            self._restore_hotkey_box()
            return False, result.error or f"Could not set the hotkey to {chosen!r}."
        self._hotkey_baseline = chosen
        return True, None

    def _restore_hotkey_box(self) -> None:
        box = getattr(self, "_hotkey_box", None)
        if box is None:  # pragma: no cover
            return
        index = box.findText(self._hotkey_baseline)
        if index >= 0:
            box.blockSignals(True)
            box.setCurrentIndex(index)
            box.blockSignals(False)

    def _offer_restart(self, summary: str = "") -> None:
        """Ask, restart, and report what the daemon actually says afterwards.

        The decision logic is `settingsui/restart.py`; this method only supplies
        the dialog and the IPC/subprocess effects, so the honest-state rules are
        unit-tested without Qt.

        The restart outcome is *appended* to Apply's summary rather than
        replacing it: on a partly-failed Apply the summary is the only place the
        window says some rows are still staged, and overwriting it left a
        half-applied change looking like a clean save.
        """
        from yazses.settingsui.restart import decide_restart

        if self._starting_or_restarting():
            self._hint.setText(
                f"{summary}  YazSes is already starting. Restart it afterwards to use "
                "the new settings.".strip()
            )
            self._restart_pending = True
            return

        # The quick half stays here: it asks the lifecycle and shows the dialog. The slow
        # half (the restart subprocess, up to 90 s, then a poll for up to 30 s more) runs
        # on a worker thread so the window keeps painting and answering.
        decided = decide_restart(
            is_running=self._daemon_running, confirm=self._confirm_restart
        )
        if decided is not None:
            self._show_restart_outcome(summary, decided)
            return
        self._start_restart_worker(summary)

    def _show_restart_outcome(self, summary: str, outcome) -> None:
        self._hint.setText("  ".join(part for part in (summary, outcome.message) if part))
        self._restart_pending = outcome.needs_restart_hint

    def _close_allowed(self) -> bool:
        """Restarts and unapplied changes first, then a transcription still running."""
        if self._starting_or_restarting():
            self._hint.setText("YazSes is still starting. Close the window when it is done.")
            return False
        if not self._other_work_allows_close():
            return False
        files_page = getattr(self, "_app_pages", {}).get("files")
        return files_page is None or files_page.may_close()

    def _other_work_allows_close(self) -> bool:
        """The window may close unless a restart runs or the user keeps unapplied changes.

        Closing mid-restart would end the application while `yazses restart` runs, and
        the user would never see whether it worked. Ignore the close and say why; the
        window closes normally once the outcome has been shown. That guard comes first,
        so no prompt is ever stacked over a running restart.

        Otherwise, if any page holds a change Apply has not written (the same judgement
        that draws the sidebar dots), ask Apply / Discard / Cancel. A hidden window has
        nobody to answer a dialog, so it closes as before.

        While a package install or language preparation owns Apply (the button is
        disabled for it), the prompt offers only Discard / Cancel and says why: the
        prompt must not be a back door around the disabled button. Closing during such a
        worker was already allowed, so Discard keeps that, and Cancel keeps the change
        for an Apply once the worker is done.
        """
        if self._restart_thread is not None:
            self._hint.setText("Restarting YazSes… please wait, then close the window.")
            return False
        if not self._win.isVisible():
            return True
        dirty = self._dirty_pages()
        if not dirty:
            return True
        can_apply = self._apply_available()
        choice = self._ask_unsaved_close(dirty, can_apply=can_apply)
        if choice == "discard":
            return True
        if choice != "apply" or not can_apply:
            return False
        self._on_apply()
        # Close only on a clean, finished Apply. A row that failed stays staged, and a
        # restart or package/language worker started by this Apply must be seen through:
        # in either case the window stays open on the outcome Apply just reported.
        return not self._worker_running() and not self._dirty_pages()

    def _worker_running(self) -> bool:
        """Whether a restart, package-install or language worker thread is still alive."""
        return any(
            getattr(self, name, None) is not None
            for name in ("_restart_thread", "_install_thread", "_language_thread")
        )

    def _apply_available(self) -> bool:
        """Whether Apply may run now: the Apply button's own gate, plus any live worker.

        Each worker start disables the button and its finish re-enables it; the thread
        check also covers the moment between a worker's start and that repaint.
        """
        return self._apply_button.isEnabled() and not self._worker_running()

    def _unsaved_close_box(self, pages: frozenset[str], can_apply: bool = True):
        """The unapplied-changes prompt, built but not shown; Cancel is the default.

        It offers Apply / Discard / Cancel, or only Discard / Cancel while Apply is
        unavailable (see :meth:`_close_allowed`). Cancel is both the default (Enter) and
        the escape (Esc) answer, so a reflexive keypress never throws away or writes
        anything.
        """
        from PySide6.QtWidgets import QMessageBox

        names = [spec.label for spec in PAGES if spec.key in pages]
        sb = QMessageBox.StandardButton
        box = QMessageBox(self._win)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Unapplied changes")
        box.setText("Some changes have not been applied yet.")
        changed = f"Changed: {', '.join(names)}. " if names else ""
        if can_apply:
            box.setInformativeText(f"{changed}Apply them now, discard them, or keep editing?")
            box.setStandardButtons(sb.Apply | sb.Discard | sb.Cancel)
        else:
            box.setInformativeText(
                f"{changed}Apply is unavailable until the current preparation finishes. "
                "Discard them, or keep editing and apply afterwards?"
            )
            box.setStandardButtons(sb.Discard | sb.Cancel)
        box.setDefaultButton(sb.Cancel)
        box.setEscapeButton(sb.Cancel)
        box.setModal(True)
        return box

    def _ask_unsaved_close(self, pages: frozenset[str], can_apply: bool = True) -> str:
        """Show the prompt and answer ``"apply"``, ``"discard"`` or ``"cancel"``."""
        from PySide6.QtWidgets import QMessageBox

        box = self._unsaved_close_box(pages, can_apply)
        try:
            box.exec()
            clicked = box.standardButton(box.clickedButton())
        finally:
            box.deleteLater()
        if clicked == QMessageBox.StandardButton.Apply:
            return "apply"
        if clicked == QMessageBox.StandardButton.Discard:
            return "discard"
        return "cancel"

    def _finish_workers(self) -> None:
        """Wait for every worker thread; run on application quit.

        `quit()` only asks a thread's event loop to stop, and these workers are blocked
        in their job, so `wait()` is what actually holds the process until each is done.
        """
        files_page = getattr(self, "_app_pages", {}).get("files")
        if files_page is not None:
            files_page.cancel()
        # Check for updates, Upgrade and Install now run on threads of their own.
        maintenance = getattr(self, "_maintenance", None)
        if maintenance is not None:
            maintenance.finish()
        for name in ("_restart_thread", "_install_thread", "_language_thread"):
            thread = getattr(self, name, None)
            if thread is None:
                continue
            try:
                thread.quit()
                thread.wait()
            except RuntimeError:  # the C++ thread object is already gone: nothing to wait for
                pass

    def _start_restart_worker(self, summary: str) -> None:
        from PySide6.QtCore import QThread

        from yazses.settingsui.worker import GuiRelay, RestartWorker

        if self._restart_thread is not None:
            return  # one restart at a time; Apply is disabled, but a queued call could land
        self._apply_button.setEnabled(False)
        self._hint.setText(
            "  ".join(part for part in (summary, "Restarting YazSes…") if part)
        )
        thread = QThread(self._win)
        # Resolved now, not in the worker, so a stub on the window is the one that runs.
        worker = RestartWorker(self._run_restart, self._daemon_status)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        self._restart_summary = summary
        # Not connected to the bound method directly: that would run it on the worker
        # thread. The relay is a QObject living here, so the result is queued to this thread.
        relay = GuiRelay(self._on_restart_finished)
        worker.finished.connect(relay.deliver)
        self._restart_relay = relay
        worker.finished.connect(thread.quit)
        thread.finished.connect(self._forget_restart_thread)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._restart_thread, self._restart_worker = thread, worker
        thread.start()

    def _on_restart_finished(self, outcome) -> None:
        self._apply_button.setEnabled(True)
        self._show_restart_outcome(self._restart_summary, outcome)

    def _forget_restart_thread(self) -> None:
        # Only a plain attribute write, so it is safe wherever Qt runs it. Done on the
        # thread's own `finished`, not when the outcome arrives: until the thread has
        # really stopped, closing the window or quitting must still wait for it.
        self._restart_thread = self._restart_worker = None

    def _confirm_restart(self) -> bool:
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            self._win,
            "Restart YazSes now?",
            "Your changes are saved. YazSes reads its configuration at startup, so "
            "they take effect after a restart.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _daemon_running(self) -> bool:
        try:
            from yazses.platform import get_platform

            return bool(get_platform().lifecycle.is_running())
        except Exception:
            logging.getLogger(__name__).debug("daemon check failed", exc_info=True)
            return False

    def _daemon_status(self):
        try:
            from yazses.platform import get_platform

            platform = get_platform()
            return platform.ipc_client_factory(platform.paths.ipc_socket).call(
                "status", consume_notifications=False
            )
        except Exception:
            return None

    @staticmethod
    def _run_restart() -> tuple[bool, str]:
        return SettingsWindow._run_cli("restart")

    @staticmethod
    def _run_cli(command: str, *options: str) -> tuple[bool, str]:
        """The same path as `yazses <command>` (``start``, ``restart``), as a subprocess.

        Shelling out rather than importing the CLI keeps the window out of the
        daemon's lifecycle: `restart` stops every daemon including detached ones,
        and doing that in-process from a GUI is how you end up killing yourself.

        The child's output is decoded as UTF-8 with ``errors="replace"``, never with the
        locale encoding that ``text=True`` alone picks. The CLI child switches a piped
        stdout/stderr to UTF-8 (`system/streams.py::ensure_printable_streams`), so on a
        Windows cp1252 host the locale decode turned its em dashes into mojibake, and a
        byte cp1252 leaves undefined (0x81, 0x8D, 0x8F, 0x90, 0x9D — the second byte of
        Cyrillic "с", of "●") raised UnicodeDecodeError out of ``subprocess.run``. That
        exception was then reported as "Restart failed — 'charmap' codec can't decode…"
        even when the restart had exited 0, hiding both the success and the real reason.
        """
        import subprocess

        try:
            result = subprocess.run(
                command_for(Mode.CLI, command, *options),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=90,
                # No terminal to answer a question on: a prompt reads end-of-file.
                stdin=subprocess.DEVNULL,
                # No console window flashing up on Windows; 0 elsewhere.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001 - reported to the user
            # An exception with an empty message (a bare TimeoutError(), an OSError with
            # no strerror) must still name something, not "Restart failed — ".
            return False, str(exc) or type(exc).__name__
        if result.returncode != 0:
            return False, (result.stderr or result.stdout or "").strip()[:200]
        return True, ""

    def _install_missing(self, missing_by_slug) -> None:
        """Start the dependency install for whatever Apply just enabled.

        Decisions live in `settingsui/deps.py`; this method owns only the thread
        and the widgets, which is the split the rest of `settingsui/` uses.
        """
        from yazses.settingsui.deps import describe_skipped, plan_installs

        if not missing_by_slug:
            return
        if not self._auto_install:
            self._hint.setText(describe_skipped(missing_by_slug))
            return
        plans = plan_installs(missing_by_slug, auto_install=True)
        if not plans:
            return
        if self._install_thread is not None:
            # An install is already running; the button is disabled, but a queued
            # signal could still land here.
            return
        self._start_install_worker(plans)

    def _start_install_worker(self, plans) -> None:
        from PySide6.QtCore import QThread

        from yazses.settingsui.deps import describe_install_start
        from yazses.settingsui.worker import InstallWorker

        self._apply_button.setEnabled(False)
        # Says what this costs before it is spent (ADR-018), and -- because this window
        # has no cancel to offer -- says so when the answer is gigabytes.
        self._hint.setText(describe_install_start(plans))

        thread = QThread(self._win)
        worker = InstallWorker(plans)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_install_progress)
        worker.finished.connect(self._on_install_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        # Keep strong references: a QThread garbage-collected mid-run takes the
        # install with it and Qt warns about a destroyed running thread.
        self._install_thread, self._install_worker = thread, worker
        thread.start()

    def _on_install_progress(self, line: str) -> None:
        self._hint.setText(line)

    def _on_install_finished(self, summary) -> None:
        from yazses.settingsui.deps import describe_summary

        self._install_thread = self._install_worker = None
        self._apply_button.setEnabled(True)
        message = describe_summary(summary)
        if message:
            self._hint.setText(message)
        if summary.failed:
            # The config key stands on a failed install (see settingsui/deps.py);
            # saying so is the whole point, otherwise the toggle looks inert.
            self._warn(
                "Some packages could not be installed",
                "\n".join(f.slug + ": " + (f.error or "install failed")
                           for f in summary.failed),
            )

        # Apply deferred the restart because this install was in flight. Offer it
        # now -- including when packages failed, since the rest of the change did
        # land and still needs a restart to take effect; `describe_summary` has
        # already said what failed.
        pending, self._restart_when_installed = self._restart_when_installed, None
        if pending is not None:
            self._offer_restart(pending)

    def _summarise(self, report: ApplyReport) -> str:
        parts: list[str] = []
        if report.applied:
            parts.append(
                f"Applied {report.applied} change(s). "
                "Restart the daemon to apply: yazses restart"
            )
        elif not report.errors and not report.unconfirmed:
            parts.append("Nothing to apply.")
        if report.errors:
            parts.append(f"{len(report.errors)} change(s) failed — still staged.")
        if report.unconfirmed:
            parts.append(
                f"{len(report.unconfirmed)} experimental change(s) need confirming."
            )
        for slug, packages in report.missing_packages.items():
            parts.append(
                f"{slug} needs packages that are not installed ({' '.join(packages)}). "
                f"Install them with: yazses features enable {slug}"
            )
        parts.extend(report.caveats.values())
        return "  ".join(parts)

    def _warn(self, title: str, body: str) -> None:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.warning(self._win, title, body, QMessageBox.StandardButton.Ok)

    def open_page(self, key: str) -> None:
        """Show the page *key*; an unknown key is ignored."""
        self._shell.select(key)

    def show(self) -> None:
        self._win.show()
        # Not left to the first timer tick: the opening page would sit on "Checking…".
        self._refresh_current_page()

    def bring_to_front(self, page: str = "", token: str = "") -> None:
        """A later launch asked for this window: turn to *page*, if named, and raise it.

        Staged changes are untouched; changing page writes nothing.
        """
        if page:
            self.open_page(page)
        raise_window(self._win, token)
        self._refresh_current_page()


if __name__ == "__main__":  # pragma: no cover - exercised by `python -m yazses.settingsui.app`
    # Same reason as `cli.py`: without this, `-m yazses.settingsui.app` imports the
    # module and exits, so a caller reaching for it would open no window and see no
    # error. `run()` is also the `yazses-settings` gui-script entry point.
    run()
