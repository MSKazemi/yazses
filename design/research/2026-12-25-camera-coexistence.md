# Can YazSes share the webcam with video-call apps? (#925)

Research note, 2026-12-25. From reading code on `origin/main` (`ad0420a7`) and public
documentation. **No camera was opened and no call app was run.** No behaviour was changed.

## Answer

YazSes cannot be relied on to share the camera. It can release it: by hand (`yazses camera off`,
the tray), or for the face switch's own camera when no face is seen
(`[facegesture] release_when_idle`). The acceptance criterion of #925 (a running Meet, Teams or
Zoom call never shows "camera not available") is **not met and not tested**: there is no
yield-on-demand, and release is manual in the usual case.

## What the code does

- Every camera owner calls `cv2.VideoCapture(index)` with no backend argument
  (`perception/camera.py`, `facegesture/backend.py`, `gaze/mediapipe_backend.py`,
  `gaze/l2cs.py`). There is no PipeWire client, no virtual-camera output and no Media Foundation
  sharing attribute.
- The face switch and the shared source hold the device while running. Gaze on its own camera
  holds it from the first hold that uses it.
- `camera off` releases every owner.
- `release_when_idle` (`facegesture/camera_lease.py`): releases after `idle_timeout_s` without a
  face, then probes for about 3 s every 10 s. A probe that cannot open is retried later.
  Consequences: (a) a user sitting in front of the camera is never idle, so a call started then
  does not get the camera; (b) a call that starts during a probe can find it busy; (c) a probe
  that succeeds alongside a call (a system that does share) and sees a face keeps the camera.
  It does not apply to the shared camera, gaze or the Head-Pointer.
- Nothing detects that another application wants the camera.

## Per OS

Evidence levels: **observed** (a report from a real machine), **documented** (platform
documentation or upstream source), **unobserved** (inference or nothing).

### Linux (V4L2)

- Observed: #922 (reported, not reproduced here): `yazses-daemon` sole holder of
  `/dev/video0`, call apps reporting the camera unavailable.
- Documented: several opens are allowed; after one file handle allocates streaming buffers,
  others get `EBUSY` for buffers and streaming
  ([V4L2 open](https://docs.kernel.org/userspace-api/media/v4l/open.html)). The same page says
  sharing one stream is better handled by a proxy in user space.
- Unobserved, inferred from the above: PipeWire is such a V4L2 client, so while YazSes streams
  directly, PipeWire cannot serve that camera to anyone; while PipeWire streams, YazSes is
  refused.

**Option 1, PipeWire.** The
[camera portal](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Camera.html)
documents how a sandboxed app gets a PipeWire remote for cameras. Neither it nor the
[PipeWire portal page](https://docs.pipewire.org/page_portal.html) states that several clients can
consume one camera at once; that is widely assumed and **not verified here**. YazSes would need a
new capture backend: OpenCV's [backend list](https://github.com/opencv/opencv/blob/5.x/modules/videoio/src/videoio_registry.cpp)
has no PipeWire entry, and whether the Linux wheel includes GStreamer (which could reach PipeWire)
was not checked. It helps only if the call app also uses PipeWire. Which browsers and native
clients do so by default is **not established**: no official Zoom or Microsoft statement was found,
and browser defaults were not confirmed.

**Option 2, virtual camera.** [v4l2loopback](https://github.com/umlaeute/v4l2loopback) presents
a device that ordinary V4L2 applications read. It needs a kernel module and one producer that
owns the real camera. Several simultaneous readers, and YazSes listing and selecting the loopback
device, are unobserved.

**Option 3, yield on demand.** While YazSes streams, the other app is refused by the kernel, and
YazSes gets no notification from the capture API it uses. Finding out would need watching other
processes' opens of the device or a PipeWire-level signal. No design was verified.

### Windows (Media Foundation)

- Documented: a camera source is in controlling mode by default, only one controlling instance can
  be active, and any number of sharing-mode instances can run beside it (Windows 11 build 26100+)
  ([attribute](https://learn.microsoft.com/windows/win32/medfound/mf-devsource-attribute-frameserver-share-mode),
  [SharingMode](https://learn.microsoft.com/uwp/api/windows.media.capture.mediacaptureinitializationsettings.sharingmode)).
- Documented (source, `5.x` branch, not the exact locked wheel): OpenCV lists Media Foundation
  before DirectShow and activates the source without setting the share mode
  ([cap_msmf.cpp](https://github.com/opencv/opencv/blob/5.x/modules/videoio/src/cap_msmf.cpp)),
  so YazSes would be a controlling-mode client.
- Documented: Multi-App Camera lets several applications access the stream
  ([release notes](https://learn.microsoft.com/windows-insider/release-notes/release-preview-26h1/build-28000-2333),
  gradual rollout; [policy](https://learn.microsoft.com/windows/client-management/mdm/policy-csp-camera#configurecameraoptions)).
- Unobserved: everything about YazSes on Windows with a call app, including which backend is
  actually selected, DirectShow behaviour, and whether the headless OpenCV builds (which disable
  Media Foundation) matter for any install.
- Possible later work: a sharing-mode capture backend. It could not change the format or camera
  controls, and needs build 26100+.

### macOS (AVFoundation)

- Documented: the [AVCaptureDevice](https://developer.apple.com/documentation/avfoundation/avcapturedevice)
  overview warns that holding the configuration lock may degrade quality "in other apps sharing
  the device", and there is
  [isInUseByAnotherApplication](https://developer.apple.com/documentation/avfoundation/avcapturedevice/isinusebyanotherapplication).
  This implies sharing; the pages read do not state that concurrent capture is guaranteed.
- Unobserved: whether YazSes and a call app both get frames, and what format either gets.

### FreeBSD and other BSDs

Not researched.

## What would settle it

On real hardware, per OS: start YazSes with a camera feature then join a call, and the reverse
order, for Meet in a browser, Teams and Zoom. Record who gets frames. On Windows repeat with
Multi-App Camera on and off. On Linux record whether the call app used PipeWire or V4L2.
