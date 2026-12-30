"""The Windows hotkey's threshold Timer races the hook thread's release."""

import threading

from yazses.platform.windows.hotkey import WindowsHotkey


def _hotkey():
    return WindowsHotkey("space", 60_000, lambda leaked: None, lambda: None)


def test_a_release_cannot_queue_its_end_before_the_start(mocker):
    hk = _hotkey()
    queued: list[str] = []
    releaser = threading.Thread(target=hk._release)

    def submit(fn, *args):
        if fn == hk._on_hold_start:
            # The key comes up between the Timer's decision and its queueing.
            releaser.start()
            releaser.join(0.2)
            queued.append("start")
        else:
            queued.append("end")

    mocker.patch.object(hk._callbacks, "submit", side_effect=submit)
    hk._press()
    hk._fire_hold_start()
    releaser.join(2.0)
    hk._cancel_timer()

    assert queued == ["start", "end"]


def test_a_stale_timer_does_not_start_the_next_press(mocker):
    hk = _hotkey()
    submit = mocker.patch.object(hk._callbacks, "submit")
    hk._press()
    stale = hk._press_gen
    hk._release()
    hk._press()
    hk._fire_hold_start(stale)
    hk._cancel_timer()

    submit.assert_not_called()
