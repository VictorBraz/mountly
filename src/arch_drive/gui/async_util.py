"""Run blocking work on a thread, deliver the result on the GTK main loop."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from gi.repository import GLib

log = logging.getLogger(__name__)


def _deliver(callback: Callable[[Any], object], arg: Any) -> bool:
    try:
        callback(arg)
    except Exception:
        log.exception("GUI callback failed")
    return GLib.SOURCE_REMOVE


def run_async(
    fn: Callable[[], Any],
    on_ok: Callable[[Any], object] | None = None,
    on_err: Callable[[Exception], object] | None = None,
) -> None:
    """Call fn() on a worker thread; then on_ok(result) or on_err(exception) on the main loop."""

    def work() -> None:
        try:
            result = fn()
        except Exception as exc:
            if on_err is not None:
                GLib.idle_add(_deliver, on_err, exc)
            else:
                log.error("Background task failed: %s", exc.__class__.__name__)
            return
        if on_ok is not None:
            GLib.idle_add(_deliver, on_ok, result)

    threading.Thread(target=work, daemon=True, name="arch-drive-worker").start()
