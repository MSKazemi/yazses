---
title: YazSes troubleshooting — dictation not working, no text, mic issues
description: Fixes for the most common YazSes problems — hotkey not firing, no text appearing, silent audio discarded, microphone switching, and Wayland text injection.
---

# Troubleshooting

## Start here: prove where it breaks

Before reading further, let YazSes tell you which part is broken:

```sh
yazses verify     # records you, then runs capture → silence gate → transcription → cleaning
```

It reports each link in the chain and stops at the first failure, so you get the one thing
to fix rather than four symptoms of it. `yazses doctor` complements it by checking
prerequisites — a mic exists, the injector is installed, the model is cached — but every one
of those can pass while dictation still produces nothing, which is why `verify` exists.

If you want to report a problem, `yazses report` writes a diagnostic file locally — versions,
daemon state, settings with paths and identifiers removed, and the metadata-only log tail.
Your dictated text is never in it, and **nothing is uploaded**; the file is yours to read
before deciding to attach it to an issue.

## YazSes usually tells you first

Most failures now announce themselves as a desktop notification that names the cause and
the command that fixes it — a microphone another program has taken, a missing `ydotool`, a
full disk. So the first thing to do is read the message rather than start here.

Two details worth knowing:

- **The same problem is announced once every five minutes, not once per attempt.** A
  microphone that will not open fails on every burst, and repeat toasts would only teach
  you to dismiss them. The state is still in `yazses status` and the tray tooltip
  throughout. A lost dictation is the exception: every time the words you dictated are not
  typed, the notification says *What you just said was not typed*, or *may not have been
  fully typed* when part of it can already be on screen.
- **When YazSes cannot work out what went wrong**, the notification carries a *Prepare a
  bug report* button. It assembles the same redacted bundle `yazses report` writes and
  opens GitHub's issue form with it **filled in** — you read it there, in your own
  browser and account, and press submit yourself. **YazSes sends nothing**; the browser
  makes the request. A failure YazSes *does* recognise gets no button, because it already
  told you the fix.

!!! tip "Some of this fixes itself — check before you debug"

    A microphone that was stolen mid-session, a silence gate that drifted above
    your voice, a crashed daemon and a crashed tray all recover on their own, and
    each says so when it happens. If you are about to debug one of those, read
    **[what recovers by itself, and what does not](reliability.md)** first — it
    also lists the failures that are deliberately left for you, so you can tell
    which kind you are looking at.

## The app opened and nothing happened for minutes

**Symptom.** You started YazSes for the first time and holding the hotkey does nothing.
Either nothing seems to happen at all, or the tray icon is there but only shows that it
is loading.

**First, check what you started.** Not every launcher starts dictation:

- **`yazses start`** (any platform) starts the daemon, and the daemon downloads the model.
- **The macOS app** (installed from the `.dmg`) and the **Windows *YazSes* shortcut**
  (Start menu, desktop, or the installer's *Launch YazSes now*) open the tray, and the
  tray starts the daemon. The tray icon appears at once and shows the loading state
  while the model downloads.
- **The Linux app-grid entry** and the **Windows *YazSes Settings* shortcut** open only
  the Settings window. Settings does not start the daemon, so no download begins and
  waiting will not help. Run `yazses start` (or `yazses tray`) to start dictation.

**Why.** The first start downloads the speech model (`base.en` unless you chose another).
The daemon fetches it before it starts listening for the hotkey, so the key does nothing
until the download is done. This is the one step that needs the network.

**Fix.** Usually, just wait. To see what it is doing:

- **The download notice.** When the model is not on disk yet, YazSes shows a notification
  titled *YazSes is downloading its speech model*. It does not show one when the model is
  already cached or when you asked for offline mode.
- **`yazses status`.** While the model is fetched it prints `state:    loading`. Before
  the daemon can answer at all it says the daemon *is running … but still starting up*.
  `state:    idle` means you can dictate.
- **The tray.** A tray that is already running shows the `loading` state in its tooltip
  or menu (⏳ in the macOS menu bar). Otherwise the daemon starts the tray icon only once
  the model has loaded, so the icon appearing is your cue that dictation works. No
  separate "ready" notification is sent.

If the download fails (a firewall, a proxy, no network), the wait ends in an error
instead. A notification titled *YazSes cannot start dictation* says *The speech model
'…' is missing and could not be downloaded*, `yazses status` shows `state:    error`, and
a tray that is already running turns red (⚠️ in the macOS menu bar). The message names
the two commands that fix it:

```sh
yazses model download base.en   # or the model you configured
yazses restart
```

To skip the wait on a new machine, run `yazses model download base.en` (or your model)
before the first start.
`yazses doctor` names this in its `STT model` row (`not downloaded — fetched
automatically the first time the daemon starts`). For a machine that is never online,
see [running fully air-gapped](how-to/air-gapped.md).

## My desktop asked to allow "Remote Desktop" — why does a dictation app want that?

Because on Wayland there is no narrower permission to ask for. `RemoteDesktop` is the
only portal interface that lets one application type into another's window, so every tool
that types on your behalf — dictation, accessibility software, automation — goes through
the same door, and inherits the name it was given for its original purpose, screen
sharing. The confirm button says **Share** for the same reason.

What YazSes actually requests is the keyboard, and nothing else unless you ask for it:

- it asks the portal for `KEYBOARD` devices only — the pointer is added to the same request
  only while a pointer feature you turned on (the head pointer, for example) needs it, and
  the dialog wording says so. The voice mouse grid never adds it: it has to place the
  pointer at a screen position, which this portal pointer cannot do, so on Wayland the grid
  refuses to open and says why;
- it never touches the ScreenCast interface, so no screen capture is possible with it;
- the calls are local D-Bus to your own desktop — no network, consistent with YazSes
  being offline by design.

**Your top bar will show a screen-sharing indicator the whole time the daemon runs.** That
is your desktop reporting that a `RemoteDesktop` session is open; it cannot tell that the
session was granted the keyboard alone, so it shows its generic icon. It is not evidence
that anything is being captured or sent.

You are asked **once** — the answer is remembered with a restore token stored at
`~/.local/share/yazses/portal_remote_desktop_token` (mode `0600`). Delete that file to be
asked again.

The one case where you are asked a second time: you approved typing first and turned a
pointer feature on later. The saved approval does not cover the pointer, and GNOME would
restore the keyboard-only grant without showing a dialog, so YazSes asks again (a pointer
approval saved by 2.52.0 or earlier is asked once more too, because nothing recorded what it
covered). If you cancel that dialog, the next dictation offers the saved keyboard approval
again, which GNOME restores without asking; KDE compares it with what is requested and may
show the dialog again. The question returns at the next start while the pointer feature
stays on.
The file `portal_remote_desktop_token.devices` beside the token records what you were asked.
If you approved typing but left the pointer out in the dialog itself, you are not asked
again until you delete the token file.

If the dialog at start-up is cancelled or not answered, YazSes says it did not get the
permission. With a saved approval, the next dictation offers it again; without one, run
`yazses restart` to be asked again, and until you approve, dictation falls back to the
clipboard (unless `[injection] fallback_to_clipboard` is off).

### Getting rid of the prompt entirely

The portal is a *fallback*. YazSes prefers `ydotool`, which injects directly and needs no
permission dialog, and only falls through to the portal when `ydotoold` is not running.

Two things have to be true for `ydotool` to work, and on a stock Ubuntu **neither is by
default** — which is why most Wayland users land on the portal:

1. the **`ydotoold` daemon** must be installed. Up to Debian 12 and Ubuntu 24.04 it is a
   *separate package* from the `ydotool` client; Ubuntu 26.04 includes it in `ydotool`;
   Debian 13 has `ydotool` only in
   [trixie-backports](install-linux.md#debian-13-ydotool-from-backports), which you have to
   enable yourself;
2. `/dev/uinput` must be openable by your user. It ships `0600 root:root`, so belonging to
   the `input` group grants nothing without a udev rule.

`yazses setup` does both, where the package is available:

```sh
yazses setup      # installs ydotoold + the /dev/uinput udev rule, joins `input`
# log out and back in — the group and the rule only apply to a new session
yazses doctor     # the Injection line names the backend actually in use
```

**The log-out is not optional.** Until you start a new session the rule has not reached it,
`ydotoold` still cannot open the device, and YazSes will keep using the portal.

The exception is the **strictly confined snap**, which has no package manager and cannot
install a udev rule — there the portal is genuinely the only way to type on Wayland, and
`yazses setup` is not offered.

If you declined the dialog, dictation falls back to pasting via the clipboard, which is a
no-op in terminals. Approve it, or run `yazses setup`, then `yazses restart`. Where nothing
can press Ctrl+V (the snap on GNOME or KDE Wayland), the text stays on the clipboard and a
notification asks you to paste it.

## Typing stopped after I ended the sharing session (Wayland portal)

If the desktop ends the Remote Desktop session, for example from its sharing indicator,
YazSes notices at the next use and tells you. Text not yet sent goes to the clipboard
fallback. It does not ask for permission again until you restart it:

```sh
yazses restart
```

## "Not opening the IPC socket" or "Not connecting to ..."

On Linux and macOS, YazSes refuses its local socket when the socket's directory, or the one
above it, belongs to another user (other than root), is another user's symlink, or is
writable by everyone, because someone else could then receive what is sent to it. This
mostly happens without `XDG_RUNTIME_DIR`, where the socket is under `/tmp/runtime-<uid>`.
The message names the directory. Remove it, or set `XDG_RUNTIME_DIR` to a directory only
you can use, then run `yazses restart`. In `/tmp` you cannot remove another user's
directory, so set `XDG_RUNTIME_DIR` or ask an administrator. On Linux, "Not connecting"
can also mean that the process listening on the socket belongs to another user.

## Snap and BSD: the default hotkey on a German, French or other AltGr layout

The snap on X11, and YazSes on a BSD, grab the hotkey through X11. Such a layout has no
separate Right Alt key there, so with the default `right_alt` YazSes grabs the AltGr key
instead, and AltGr characters cannot be typed while it is the hotkey. To keep them, choose
another key with `yazses hotkey set`, then run `yazses restart`. A hotkey that the layout
does not have at all is reported in the log with an error that names the fix. So is a key
that X11 refuses to grab because another program already uses it, alone or with a modifier.

## `yazses start` says it started, but `yazses status` says "not running"

YazSes now tells you why instead of printing a hopeful "still loading". If no daemon
process appears, `yazses start` reads the systemd unit and its journal and prints the cause
with the exact commands to copy — for example a unit whose program does not exist (a
packaged unit next to a pipx install), a crash loop systemd gave up on, a missing system
library (with the package name for your distribution), or an unreadable `/dev/input`.
`yazses doctor` shows the same thing under **Service health**.

The two fixes behind most cases:

```sh
yazses autostart enable                          # rewrite the unit to the install you run
systemctl --user reset-failed yazses.service     # clear "start request repeated too quickly"
```

## Dictation is heard and "typed", but nothing appears (GNOME Wayland)

**Symptom.** You hold the hotkey, speak, release — and nothing appears. Yet `yazses doctor`
says everything is fine, `yazses status` reports the burst as "typed", and the log shows
`Injecting N chars`.

**Cause.** The voice-activity overlay is a separate window that appears the moment you press
the hotkey. On native Wayland (Ubuntu's default GNOME session) the compositor gives every new
window keyboard focus, and an application cannot opt out of that. Focus moves from your text
field to the overlay, and the dictated text is typed into the overlay instead of your app.
`yazses status` counts injections, not text that arrived, so it cannot see this.

**Fix.** Turn the overlay off, then restart:

```sh
yazses features disable overlay
yazses restart
```

Or set it in `~/.config/yazses/config.toml` and restart:

```toml
[overlay]
enabled = false
```

The overlay is **optional and off by default** in current releases, and a build that includes
the Wayland guard never starts it on a native Wayland session unless you set
`QT_QPA_PLATFORM` yourself. Builds up to and including 2.40.1 do not have that guard and
started the overlay by default, so they are affected. After the restart, confirm with
`pgrep -af yazses-overlay` — it should print nothing.

Still nothing typed with the overlay off? Ask YazSes to **prove** that typing arrives, not
merely that it was sent:

```sh
yazses verify --type
```

It records a few seconds, transcribes, then types the result into a small window it opens and
checks the text arrived there. The `Delivery` line is evidence, where `doctor` and `status`
only describe the sender:

| Result | What it means |
|---|---|
| `[OK] Delivery: typed N characters and they arrived` | Typing reaches a focused window on this machine. If your own app still gets nothing, the cause is that app or something taking focus from it. |
| `[FAIL] Delivery: … nothing arrived` | The keystrokes leave YazSes and are not delivered. On Linux with ydotool, YazSes restarts the `ydotoold` user service once and tries again, and says if that helped. |
| `[FAIL] Delivery: … received "…"` | Something arrived but not what was typed: a keyboard-layout mismatch or dropped keys. Restarting does not fix that, so none is attempted. |
| `[FAIL] Delivery: not proven — …` | The check window never got keyboard focus, so nothing was typed and nothing can be said. It is never reported as a pass. |

Without the desktop extra (PySide6) or a graphical session there is no check window; the command
says so and falls back to typing into the focused window, with arrival **not** checked.

## A video-call app says "camera not available"

A YazSes camera feature (the face switch, gaze, the Head-Pointer) keeps the webcam open, and
on Linux only one program at a time can take pictures from it (on macOS and Windows see
[sharing the camera](#can-yazses-and-a-call-use-the-camera-at-once)). The face switch takes it
when the daemon starts; Glance-Type gaze takes it at the first key hold that uses it and then
keeps it. Release it before the call:

```sh
yazses camera status   # is the camera on, and which YazSes features hold it?
yazses camera off      # release it for every camera feature; dictation keeps working
yazses camera on       # take it back after the call
```

The switch takes effect at once, needs no restart, and is not saved: a restarted daemon starts
with the camera on. If `camera on` cannot reopen the device (another app still has it), it prints
the reason, `yazses camera status` keeps showing it, and the feature stays off: close the other
app and run `yazses camera on` again. The same applies when a call already had the camera as the
daemon started.

A camera that stops delivering pictures (unplugged, or taken by another program) is released too,
and `yazses camera status` says why. A camera that reports itself closed is released at once, at
the first failed read. Otherwise the face switch waits until nothing but failed reads have lasted
at least 5 seconds, then releases it and waits for `yazses camera on`. Glance-Type gaze on its own
camera reads only at a key hold, so it needs at least five holds in a row without a picture,
spanning at least 5 seconds from the first of them; it tries the camera again by itself at a later
hold, or at `yazses camera on`.

Gaze keeps showing the reason until a picture arrives. After it has opened the camera again the
reason ends with "opened again, no picture yet": hold the key once and check the status again. If
the camera would not open, it ends with "it could not be reopened". `camera status` prints each of
these after the words "could not reopen the camera", also when the device did open. Choosing a
different camera with `yazses camera use` drops the old reason.

To confirm who holds the device:

```sh
fuser -v /dev/video0                   # Linux: which process has the device open
yazses logs | grep "holding camera"    # which camera YazSes took
```

To have the face switch hand the camera back by itself while you are away, set
`[facegesture] release_when_idle = true` (off by default; `idle_timeout_s` is how long without a
face first, 60 seconds unless you change it) and run `yazses restart`. While it is released, the
switch looks every 10 seconds or so: it opens the camera for about 3 seconds and keeps it only
if it sees a face, and a camera another app holds is simply tried again later. Each look first
finds your saved or chosen camera again, as `yazses camera on` does, so a replug that renumbered
the cameras is followed (Linux only; elsewhere the index decides). If that camera is not
connected, `yazses camera status` says so, and camera features set to different indexes are put
on one, as `camera on` does, so a look may open another index than `[facegesture] camera_index`.
While some camera is released as covered, a look moves nothing, and on Linux it is skipped if
the switch's index now holds another camera than when the cover was detected (see
[Covered camera](#covered-camera-privacy-shutter)). The switch cannot
see a gesture while the camera is released, so the first moments after you sit down can be
missed. The camera light blinks at each probe. Worse, each probe holds the camera for about 3
seconds out of every 13, roughly a quarter of the time it is released, and a call app that opens
the camera during that window finds it busy and may fail to start (try again, or run
`yazses camera off` before the call). This option suits you only if you can tolerate that.
`yazses camera off` and a covered camera still win: nothing is reopened while either holds the
camera. This applies to the face switch's own camera, not to the shared camera (`[perception]`),
gaze or the Head-Pointer.

To keep the camera free for good, turn the camera feature off in `config.toml` (for the face
switch, `[facegesture] enabled = false`) and run `yazses restart`.

`release_when_idle` does not replace `yazses camera off` before a call: while the face switch holds
the camera and sees your face, it never counts as idle, so it keeps the camera while you sit in
front of it.

### Can YazSes and a call use the camera at once?

Do not count on it. YazSes has no camera-sharing feature of its own: it opens the camera directly
through OpenCV, it does not use PipeWire, and it does not create a virtual camera. It also does
not notice that a call app wants the camera. The way that does not depend on your system is
`yazses camera off` before the call and `yazses camera on` after it. Nobody has yet tested YazSes
together with Meet, Teams or Zoom on any system
([#925](https://github.com/MSKazemi/yazses/issues/925)).

| System | What the platform says | What is known about YazSes |
|---|---|---|
| Linux | A camera device can be opened by several programs, but once one of them is taking pictures the others are refused (["Multiple Opens"](https://docs.kernel.org/userspace-api/media/v4l/open.html)). This applies to a PipeWire-based app too while another program reads the device directly. | A user reported call apps getting "camera not available" while YazSes held the camera ([#922](https://github.com/MSKazemi/yazses/issues/922)). |
| Windows | Windows 11 has, on updated builds, an option **Allow multiple apps to use camera at the same time** under **Settings > Bluetooth & devices > Cameras**: select your camera, then **Edit** under **Advanced camera options** ([Microsoft's camera settings page](https://support.microsoft.com/en-US/windows/hardware/camera/manage-cameras-with-camera-settings-in-windows-11)). Microsoft calls it [Multi-App Camera](https://learn.microsoft.com/windows-insider/release-notes/release-preview-26h1/build-28000-2333); it is rolled out gradually. Without it, two programs that both open the camera for full control [cannot both run it](https://learn.microsoft.com/windows/win32/medfound/mf-devsource-attribute-frameserver-share-mode). | Not tested, with the option on or off. |
| macOS | Apple's [capture device page](https://developer.apple.com/documentation/avfoundation/avcapturedevice) speaks of other apps "sharing the device", but does not promise that two apps can take pictures at once. | Not tested. |

On Linux, two other routes exist but YazSes supports neither, and neither has been tried with it:
a virtual camera made with [v4l2loopback](https://github.com/umlaeute/v4l2loopback), fed by one
program that owns the real camera, and PipeWire's camera sharing, which would help only if every
program involved took its pictures from PipeWire.

Wrong camera? `yazses camera list` shows each camera's name and stable path, and
`yazses camera use "Logitech C920"` (or the index, or the `/dev/v4l/by-id/...` path) moves every
camera feature onto it without a restart. Add `--save` to keep the choice after a restart.

If `camera status` says the saved camera was not found, YazSes is using the configured camera
index. Reconnect the camera and run `yazses camera on` (or **Retry camera** in the tray), or save
another one. On macOS, Windows and
the BSDs the saved camera cannot be looked up without opening cameras, so only its index applies.
A saved choice written as `/dev/videoN` (YazSes 2.53.0 did this for a camera without a by-id
path) is also only an index: run `camera use ... --save` again.

Look-to-pane stopped after changing cameras, or after a replug? The gaze calibration belongs to
the camera it was made on, and while the camera at the open index is another one, or cannot be
identified, dictation stays on the focused window and gaze releases its own camera when it checks
(`camera on`, Retry or `use` opens it again only until the next gaze sample). Reconnect the
calibrated camera and run `yazses camera on`. If `camera status` still says it cannot be opened,
it came back under another index: unplug and plug it in again and run `camera on`, or run
`yazses camera use <name>`. To change cameras for good, save the new one with `--save`, run
`yazses gaze calibrate` and then `yazses restart`.

`camera status` says the gaze calibration "was made before cameras were identified"? It names
only a camera index, and it is used because the saved camera is at that index. If it was made on
another camera, run `yazses gaze calibrate`. `camera use --save` while such a calibration exists
stops it being used for a saved camera, since which camera made it cannot be known; a refinement
or `gaze rollback` does not change that, only a new `gaze calibrate` does (one made afterwards by
an older YazSes is not recognised as new). Calibrations made on macOS, Windows and the BSDs name
only an index too, and there only the index is ever compared; `--save` does not disable them.

The tray menu has the same switch: a **Camera** entry (checked while on) and, under it, a line
saying whether YazSes holds the camera right now and which features do, the camera's name, any
note about it, and **Retry camera** when a feature could not reopen it. The Linux tray also has
**Choose camera (until restart)**; that choice is not saved. The block only appears while a camera
feature is enabled.

## Covered camera (privacy shutter)

By default YazSes keeps reading a camera whose privacy cover is closed. To have it let go
instead, turn detection on in `config.toml` and run `yazses restart`:

```toml
[camera]
cover_detection = true
```

YazSes then treats a camera as covered when:

- on Linux, the camera reports its privacy control as set, or a laptop's lens-cover switch is
  closed (the switch is only used while exactly one camera is plugged in); most machines have
  neither signal; or
- the picture stays almost black and almost perfectly even for about 5 seconds, on a feature
  that reads the camera continuously (the face switch, the Head-Pointer, gestures, or the
  shared camera of `[perception]`); or
- Glance-Type gaze on its own camera, which reads one frame per key hold, gets such a black and
  even frame at least five holds in a row, spanning at least 5 seconds, and a short look right
  afterwards still sees it. For that look YazSes releases the camera; if the picture is not
  black, or the camera cannot be opened, the camera goes straight back and nothing is called
  covered. The next look then needs more such holds: 10 in a row spanning at least 10 seconds,
  after that 20 and 20 seconds, and from then on 30 and 30 seconds. A hold with a picture in
  it, `yazses camera on`, `off` or `use`, or a confirmed cover brings it back to five.

It releases the camera, and `yazses camera status`, the tray's camera line, `yazses status` and
`yazses doctor` say it looks covered. Once the hardware signal says open, the camera comes back
at once. Otherwise YazSes opens it briefly to look, after 5 seconds and then less often (at most
every 30 seconds), so the camera light may blink while it is covered. `yazses camera on` looks
immediately. With `[handsfree_safety]` on, a pointer stopped this way still needs
`yazses handsfree resume`, as after any lost signal. While gaze's camera is released,
dictation goes to the focused window.

If a covered camera is then unplugged, or another application takes it, there is nothing left to
look at. After three looks in a row that get no frame, the same places say it looked covered and
**cannot be checked: it is not readable**. That takes about half a minute if it happens just after
covering, and up to about a minute and a half once the looks are 30 seconds apart. YazSes keeps
it released and keeps looking at the same camera index, and resumes by itself once it sees a
picture there. It does not go looking for another camera. If the camera came back under another
index, run `yazses camera on`.

Replugging cameras while one is covered can put a different camera on its index. On Linux,
YazSes notes which camera is listed there when it detects the cover (from sysfs, opening
nothing). While that index holds another camera, or none that can be identified, YazSes does not
open it, neither to look nor to read its privacy signal, and resumes nothing on it. The face
switch's idle look (`release_when_idle`) at another index is skipped in the same way while some
camera is covered.
`yazses camera status` and the tray say so, and a covered camera is reported as one that cannot
be checked after three skipped looks. Put the camera back where it was and the checks go on, or
run `yazses camera on`, which forgets the cover and opens the cameras as they are now (following
a saved or chosen camera). The covered camera is not followed to a new index by itself.

Limits:

- On macOS, Windows and the BSDs cameras cannot be listed without opening them, so only the
  index is compared: a different camera on the covered index is not noticed, and can resume the
  camera features there. The same holds for a camera that was not listed when the cover was
  detected.
- Cameras are told apart by their `/dev/v4l/by-id` name, else their name. Two identical cameras
  without a by-id path are told apart only by index, so swapping them is not noticed; plugging in
  or unplugging one of them during a cover keeps the covered index released until it is as it was
  or you run `yazses camera on`.
- The camera is looked up when the cover is detected, before and after each look and each read
  of its privacy signal, and before it comes back, not continuously. A replug in the instant
  between a check and the open that follows it, or a swap and swap back during one look, is not
  seen.
- The black-picture thresholds have **not been measured across webcams**. If your covered camera
  is never detected, its picture is brighter or noisier than they allow. The daemon log shows
  the two figures (`mean`, `spread`) whenever it decides from frames.
- A completely unlit room with a dark screen looks the same as a cover. The camera comes back
  when there is light.
- With only Glance-Type gaze on its own camera, and no hardware signal, a cover is noticed
  only after those key holds (up to 30 after looks that confirmed nothing); until then gaze
  finds no face and dictation stays on the focused window. In a completely unlit room the same
  holds release it too.

## It works, but not after I reboot

YazSes is a daemon, so it should already be running when you sit down:

```sh
yazses autostart status   # will it come back after the next reboot?
yazses autostart enable   # make it
```

Installing with `pipx`, `uv tool` or `pip` does not set this up on its own. `yazses doctor`
reports it as a **Starts at login** check.

## Dictation stopped working right after I edited config.toml

If every hold is accepted but no text ever appears, read the log first:

```sh
yazses logs
```

A line like this means the pipeline threw an exception on every burst:

```
WARNING yazses.core.daemon: Pipeline error: ufunc 'less' did not contain a loop
with signature matching types (Float32DType, StrDType) -> None
```

`Float32DType` is your audio, `StrDType` is a config value that should have been a number. The usual cause is a quoted number in `config.toml`:

```toml
[accessibility]
vad_threshold = "0.004"   # wrong — this is a string
vad_threshold = 0.004     # right — bare number
```

In TOML, only string values take quotes. Numbers (`int`, `float`) and booleans must be bare, and the [Configuration Reference](configuration.md) lists the expected type for every key. A quoted number loads without any error and only fails later, deep in the pipeline, so the message never mentions the file you edited.

The safe way to change a setting is to let YazSes write it, since these commands always emit the right type:

```sh
yazses features enable <name>    # feature toggles
yazses hotkey set right_ctrl     # hold-to-talk key
yazses audio use "<mic name>"    # input device
yazses mic-level --set           # measure and write vad_threshold
```

## A settings command says nothing was changed

Commands that write `config.toml` (`features`, `audio use`, `hotkey`, `inject backend`,
`camera`, `handsfree`) change nothing and exit with status 1 when the file cannot be read.
YazSes is then using the defaults for every setting, so fix the file that the message names
and run the command again. A read-only file, a full disk or an edit that would leave the
file unreadable is also reported with status 1. `yazses handsfree disable` pauses
hands-free input before it saves, so it stops the input even if the save fails.

## Dictation still works, but it behaves differently than it used to

Every setting that affects the pipeline is announced when the daemon starts, so the log is an accurate record of what was actually in effect — including on previous days.

```sh
yazses logs -n 25          # this run's startup banner
```

A healthy start looks roughly like this. Each line reflects a config value, so a line that is present, missing, or different from what you remember tells you exactly which setting changed:

```
Loading STT model 'base.en'...          ← [stt] model
Injection backend: XdotoolInjector      ← [injection] backend
Streaming STT enabled (partial …)       ← [streaming] enabled  (absent when off)
Command key enabled: hold right_alt …   ← [hotkey] command_key (absent when unset)
YazSes ready. Hold right_ctrl to dictate.  ← [hotkey] key
Launched voice-activity overlay …       ← [overlay] enabled
```

To compare against a day when it behaved the way you wanted, look at the rotated log, which keeps the previous startups:

```sh
grep -h "YazSes ready\|Streaming STT\|Command key\|Loading STT model" \
  ~/.local/state/yazses/log/daemon.log.1 ~/.local/state/yazses/log/daemon.log
```

Two settings are worth checking first, because both change how dictation feels without ever producing an error:

- **`[streaming] enabled = true`** runs a transcription pass every 300 ms during the hold, on top of the final one. On a CPU-only machine that competes with the transcription that actually produces your text. It is off by default for this reason.
- **`[accessibility] vad_threshold`** decides what counts as silence. Too high and quiet speech is dropped with `Silent audio -- discarding`; too low and room noise is transcribed. It is specific to your microphone and room — run `yazses mic-level --set` rather than copying a value from someone else.

## A feature is on, but it does nothing (`◐ ON`)

Some capabilities need an optional library (Parakeet needs `onnx-asr`, noise
suppression needs `noisereduce`, the camera features need `mediapipe`). If the
capability is switched on but its library is missing, `yazses features` shows it as
**`◐ ON`**, and the daemon says so when it starts. This happens when the install
failed, when you used `--no-install`, when you edited `config.toml` by hand, or when
an older version's update removed the library. The daemon's notification has an
**Install now** button, and `yazses start`/`restart` offer the install in a terminal.
Or install every one in a single step — it shows the download and asks first:

```sh
yazses features install            # or: yazses features install <name>
yazses restart
```

`yazses features repair` does the same for all of them and ends with one line per
feature saying whether it was installed. `yazses features repair --dry-run` only lists
what is dormant and what each needs, and installs nothing.

`yazses features enable <name>` (add `--force` for an experimental one) does the same
for one feature and is safe to run again. If an install fails part-way or you press
Ctrl-C, whatever it had changed is undone, and an install that would move one of
YazSes's own libraries (numpy, say) out of range is refused before anything changes.

`yazses doctor` prints one row for each such feature. Updating with `yazses update`
or the tray's **Install update** keeps the libraries of every feature that works,
including ones an older version installed (only the `uv tool` install method ever
dropped them).

## YazSes typed a sentence I never said

Speech models do not return "I heard nothing". Given near-silence they return their best
guess at what a person would have said, and that guess is ordinary, fluent English — not
gibberish you could spot. YazSes filters the recognisable cases (a blank marker, a caption
artefact, a phrase repeating in a loop) but an invented sentence is indistinguishable from
a real one to everything except you.

What makes it happen is a silence gate set *below* your room, so the noise floor is treated
as speech and sent to be transcribed. Check it:

```sh
yazses verify
```

If the `Signal` line ends with **"but only just"** and a multiple close to `1`, that is the
cause. Your voice should sit several times above the gate; noise sits just over it.

To check the gate against the room alone, without speaking:

```sh
yazses doctor --mic
```

It records two seconds of your room on the microphone YazSes uses (`[audio] device` when you
have pinned one) and reports `[WARN] Mic level: ambient … >= vad_threshold …` when the room
alone already clears the gate. Plain `yazses doctor` never opens the microphone, so it cannot
tell you this.

```sh
yazses mic-level --set   # measure this room, write the threshold
yazses restart
```

Then run `yazses verify` again in a quiet room without speaking. The outcome you want is
`verify` **failing** at either `Signal` or `Speech` — the model being *given* nothing is the
only reliable way to stop it inventing. `Speech` is the one that fires when room noise
clears the gate: it runs a speech detector on what was actually recorded, so a quiet room
is named as a quiet room rather than transcribed into a confident word.

Since v2.43.2 the daemon also asks a speech detector about every burst that clears the gate,
before it is decoded. A burst that is loud but holds no speech (a fan, a chair, the hotkey
itself) is discarded with a line like `No speech in a 1.2s burst (level 0.0300 cleared
vad_threshold 0.0100, but the speech detector found none) -- discarding.` Without that,
the model answers such a burst with the words it was primed with: the built-in name
vocabulary came back as the sentence **"The app is called YazSes."** in every no-speech
test run with the real model. The log line carries numbers only, never audio or text. The
check is skipped in Whisper / Low-Effort mode, Dysfluency-Friendly mode and the sotto-voce
command channel, and does nothing when the detector cannot run. Whispering is the weak spot: in a test with a crude whisper stand-in about one word in seven
was judged to hold no speech at normal volume. If quiet or whispered speech is being
discarded as "no speech", set `[accessibility] speech_presence_check = false`.

Raising the gate too far has the opposite failure and it is the visible one: quiet speech is
dropped with `Silent audio -- discarding` in `yazses logs`. That is why the automatic tuner
only ever lowers the gate — a mic that hears too little tells you so, and a mic that hears
too much does not.

## Windows: one app gets `????` or `----` where the words should be

The giveaway is that it is *one application*. The same dictation lands correctly in a
browser and arrives in an editor or a notes app as the right **number** of characters
with every one of them wrong — rows of `?`, `-` or `.`.

Nothing is wrong with the transcript. YazSes types on Windows with `SendInput` and the
`KEYEVENTF_UNICODE` flag, and Microsoft documents two ways an application can receive
that keystroke incorrectly:

- **An ANSI window.** Windows converts each character to the application's ANSI codepage
  on the way in and substitutes `?` for anything that codepage cannot represent.
- **A text service that does not unpack `VK_PACKET`.** `KEYEVENTF_UNICODE` synthesises a
  *VK_PACKET* keystroke that carries the character as data. A text input service that
  does not read it out runs the keystroke through your keyboard layout instead, so the
  whole sentence comes out as the same wrong character repeated.

Chromium handles `VK_PACKET` explicitly, which is why the browser is always fine.

Find out which window you are really typing into:

```sh
yazses inject -d 5 --diagnose "hello world"
```

You then have five seconds to click into the application under test. It reports the
focused control, whether it is a Unicode window, and your active keyboard layout, and
then types. If the text is mangled there too, the application is the cause. If it is
clean there but dictation is not, the problem is in the hold-to-talk path, not the
injector — say so in an issue.

The fix is to paste rather than type, which depends on neither condition:

```toml
[injection]
backend = "clipboard"
```

```sh
yazses restart
```

The transcript goes on the clipboard as Unicode text and YazSes sends a real Ctrl+V.
Your previous clipboard text is put back afterwards; if Windows refuses the Ctrl+V,
the dictation stays on the clipboard instead and YazSes tells you. Two trade-offs come with it,
and they are why typing remains the default: Ctrl+V is literal in most terminals, so
dictation into a terminal stops working, and applications that refuse paste (some
password fields) receive nothing.

## `Invalid sample rate`, or `Microphone stream stalled`

Speech recognition works at 16 kHz. An input that refuses that rate (typically a pinned raw ALSA `hw:` device, or a Windows WASAPI entry) is recorded at its own rate and converted automatically; `yazses logs` shows `does not accept 16000 Hz; capturing at ... Hz and resampling` at the `INFO` level. Nothing needs to be configured. If `Invalid sample rate` still appears, the device refused every rate YazSes tried: pin another entry for the same microphone from `yazses audio devices`.

`Microphone stream stalled` means the input opened but delivered no audio at all while the key was held. That is not a quiet microphone, so changing `vad_threshold` will not help. Reconnect the device, restart the audio service, or choose another input with `yazses audio use <name>`.

## Dictation stops after connecting a USB-C monitor or headset

Some monitors, docks, and headsets register an audio input and become the operating system's default microphone. When that input is silent or very quiet, YazSes can keep running but stop writing dictated text because each recording is discarded as silence.

Check which device YazSes is using:

```sh
yazses audio status
yazses audio devices
```

The mic-change guard normally detects a default-input change and switches back to the last working microphone. To prevent the operating system from changing the capture device again, pin the intended microphone using a case-insensitive part of its displayed name, then restart YazSes:

```sh
yazses audio use "Built-in Microphone"
yazses restart
```

Run `yazses audio status` again to confirm that the pinned microphone is active. To return to following the operating system default later, run:

```sh
yazses audio use --clear
yazses restart
```
