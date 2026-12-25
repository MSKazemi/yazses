"""macOS clipboard writer — ``NSPasteboard``, marked as confidential.

``pbcopy`` can write only the text. ``NSPasteboard`` can also say what the text is:

* ``prepareForNewContentsWithOptions:`` with ``NSPasteboardContentsCurrentHostOnly``
  keeps it on this Mac, so Universal Clipboard does not offer it to other devices.
* ``org.nspasteboard.ConcealedType`` (https://nspasteboard.org) asks clipboard managers
  to treat it as confidential. It is a convention: a manager may ignore it.

``AppKit`` comes from ``pyobjc-framework-Cocoa``, a base dependency on macOS. It is
imported inside the call so this module imports on any OS.
"""
from __future__ import annotations

_CONCEALED_TYPE = "org.nspasteboard.ConcealedType"


class MacosClipboardWriter:
    """:class:`~yazses.platform.base.ClipboardWriter` for macOS."""

    def write_text(self, text: str) -> None:
        from AppKit import (  # type: ignore[import-not-found]
            NSPasteboard,
            NSPasteboardContentsCurrentHostOnly,
            NSPasteboardTypeString,
        )

        board = NSPasteboard.generalPasteboard()
        board.prepareForNewContentsWithOptions_(NSPasteboardContentsCurrentHostOnly)
        # The mark goes first: if it cannot be set, the text is not written.
        if not board.setString_forType_("", _CONCEALED_TYPE):
            raise OSError("NSPasteboard did not accept the concealed mark")
        if not board.setString_forType_(text, NSPasteboardTypeString):
            raise OSError("NSPasteboard did not accept the text")
