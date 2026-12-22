#!/usr/bin/env python3
"""Unified frozen-safe entry point for Smetchik Beta Portable (`Smetchik.exe`).

- Normal launch: starts Smetchik Studio offline UI.
- Worker launch (`--worker-solve ...`): runs `solve.main(...)` headless in child process.
"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler


def _setup_gui_logging() -> None:
    """In windowed PyInstaller builds stdout/stderr are None; attach a rotating log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        from smetchik.paths import get_log_file

        log_path = get_log_file()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_path, maxBytes=1024 * 1024, backupCount=2, encoding="utf-8"
        )
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
            handlers=[handler],
        )

        class _LogStream:
            def write(self, msg: str) -> int:
                s = (msg or "").rstrip("\r\n")
                if s:
                    logging.info("%s", s)
                return len(msg or "")

            def flush(self) -> None:
                handler.flush()

            def reconfigure(self, **_kwargs) -> None:
                return

        if sys.stdout is None:
            sys.stdout = _LogStream()  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = _LogStream()  # type: ignore[assignment]
    except Exception:
        pass


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker-solve":
        # Worker must always talk UTF-8 over its stdout/stderr pipes even if frozen.
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass
        import solve

        return int(solve.main(sys.argv[2:]))

    _setup_gui_logging()
    from scripts import studio_app

    return int(studio_app.main(sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
