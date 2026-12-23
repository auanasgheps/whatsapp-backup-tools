from __future__ import annotations

import atexit
import logging
import sys
import threading
import time
import typing

_INDETERMINATE_MILESTONE_STEP = 1000


def _enable_windows_vt() -> None:
    """Enable Virtual Terminal Processing on Windows console handles if available."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        for handle_id in (-11, -12):
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


def _iter_logger_handlers(logger: logging.Logger | None) -> list[logging.Handler]:
    """Collect handlers on *logger* and its ancestors while ``propagate`` is True."""
    handlers: list[logging.Handler] = []
    seen_handlers: set[int] = set()
    seen_loggers: set[int] = set()
    curr: object = logger

    while curr is not None and id(curr) not in seen_loggers:
        seen_loggers.add(id(curr))
        curr_handlers = getattr(curr, "handlers", None)
        if isinstance(curr_handlers, (list, tuple)):
            for handler in curr_handlers:
                if id(handler) not in seen_handlers:
                    seen_handlers.add(id(handler))
                    handlers.append(handler)
        if not isinstance(curr, logging.Logger) or not curr.propagate:
            break
        curr = curr.parent
    return handlers


class _ConsoleFilter(logging.Filter):
    """Filter out progress milestone log records from console when TTY is active."""

    def __init__(self, is_tty: bool):
        super().__init__()
        self._is_tty = is_tty

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "is_progress", False) and self._is_tty:
            return False
        return True


class ProgressReporter:
    """
    Reports progress for long-running operations.

    In interactive terminals (TTY), renders an in-place status line with carriage return.
    In non-interactive environments or file logs, emits periodic milestone messages.
    """

    def __init__(
        self,
        description: str,
        total: int,
        logger: logging.Logger,
        stream: typing.TextIO,
        min_interval_seconds: float,
    ):
        self._description = description
        self._total = total
        self._logger = logger
        self._stream = stream
        self._min_interval_seconds = min_interval_seconds
        self._lock = threading.RLock()

        self._last_update_time = 0.0
        self._last_len = 0
        self._last_rendered_line = ""
        self._last_current = 0
        self._cursor_hidden = False
        self._is_tty = hasattr(stream, "isatty") and stream.isatty()
        self._last_milestone = -1
        self._finished = False

        self._console_filter: _ConsoleFilter | None = None
        self._hooked_handlers: list[tuple[logging.Handler, typing.Callable]] = []
        self._hooked_handler: logging.Handler | None = None
        self._orig_emit: typing.Callable | None = None

        if self._is_tty:
            _enable_windows_vt()
            atexit.register(self._show_cursor)

        self._setup_interleaving_guard()

    def __enter__(self) -> ProgressReporter:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        with self._lock:
            if not self._finished:
                self._finished = True
                if self._is_tty and self._stream is not None and self._last_len > 0:
                    self._stream.write("\n")
                    self._stream.flush()
                    self._last_len = 0
                self._teardown_interleaving_guard()

    def _hide_cursor(self) -> None:
        """Hide terminal cursor to prevent update strobing."""
        with self._lock:
            if self._is_tty and self._stream is not None and not self._cursor_hidden:
                self._stream.write("\033[?25l")
                self._stream.flush()
                self._cursor_hidden = True

    def _show_cursor(self) -> None:
        """Restore terminal cursor."""
        with self._lock:
            if self._cursor_hidden and self._stream is not None:
                self._stream.write("\033[?25h")
                self._stream.flush()
                self._cursor_hidden = False

    def _setup_interleaving_guard(self) -> None:
        """Prevent console log messages from colliding with the in-place status line."""
        with self._lock:
            if not self._is_tty or self._logger is None:
                return

            self._console_filter = _ConsoleFilter(self._is_tty)

            for handler in _iter_logger_handlers(self._logger):
                if isinstance(handler, logging.FileHandler):
                    continue
                if isinstance(handler, logging.StreamHandler):
                    handler_stream = getattr(handler, "stream", None)
                    if handler_stream is not self._stream and not (
                        hasattr(handler_stream, "isatty") and handler_stream.isatty()
                    ):
                        continue
                    handler.addFilter(self._console_filter)
                    orig_emit = handler.emit

                    reporter_self = self

                    def _make_wrapped_emit(orig: typing.Callable) -> typing.Callable:
                        def wrapped_emit(record: logging.LogRecord) -> None:
                            if getattr(record, "is_progress", False):
                                orig(record)
                                return

                            with reporter_self._lock:
                                had_progress = reporter_self._last_len > 0
                                saved_line = reporter_self._last_rendered_line

                                if had_progress and reporter_self._stream is not None:
                                    reporter_self._stream.write(
                                        "\r" + " " * reporter_self._last_len + "\r"
                                    )
                                    reporter_self._stream.flush()
                                    reporter_self._last_len = 0

                                orig(record)

                                if (
                                    had_progress
                                    and reporter_self._stream is not None
                                    and saved_line
                                    and not reporter_self._finished
                                ):
                                    reporter_self._stream.write(saved_line)
                                    reporter_self._stream.flush()
                                    reporter_self._last_len = len(saved_line)

                        return wrapped_emit

                    handler.emit = _make_wrapped_emit(orig_emit)
                    self._hooked_handlers.append((handler, orig_emit))

            if self._hooked_handlers:
                self._hooked_handler = self._hooked_handlers[0][0]
                self._orig_emit = self._hooked_handlers[0][1]

    def _teardown_interleaving_guard(self) -> None:
        """Restore original handler emit, show cursor, and remove console filter."""
        with self._lock:
            try:
                atexit.unregister(self._show_cursor)
            except Exception:
                pass
            self._show_cursor()

            for handler, orig_emit in self._hooked_handlers:
                handler.emit = orig_emit
                if self._console_filter is not None:
                    try:
                        handler.removeFilter(self._console_filter)
                    except ValueError:
                        pass
            self._hooked_handlers.clear()
            self._hooked_handler = None
            self._orig_emit = None
            self._console_filter = None

    def _format_percentage(self, current: int, total: int) -> float:
        """Calculate percentage safely."""
        if total <= 0:
            return 100.0
        return min(100.0, max(0.0, (current / total) * 100.0))

    def _format_stats(self, stats: dict[str, int]) -> str:
        """Format operational counters into a human-readable string."""
        if not stats:
            return ""
        return " | " + " | ".join(f"{key}: {val:,}" for key, val in stats.items())

    def _format_status_line(self, current: int, stats: dict[str, int]) -> str:
        """Build status line for interactive terminal display."""
        pct = self._format_percentage(current, self._total)
        stats_str = self._format_stats(stats)
        if self._total > 0:
            return f"{self._description}: {pct:.1f}% ({current:,}/{self._total:,}){stats_str}"
        return f"{self._description}: {current:,}{stats_str}"

    def _format_milestone_log(self, current: int, stats: dict[str, int]) -> str:
        """Build milestone log string for file and non-interactive output."""
        pct = self._format_percentage(current, self._total)
        stats_str = self._format_stats(stats)
        if self._total > 0:
            return f"{self._description}: {current}/{self._total} ({pct:.1f}%){stats_str}"
        return f"{self._description}: {current}{stats_str}"

    def _should_log_milestone(self, current: int, total: int) -> bool:
        """Determine if the current row triggers a milestone log entry."""
        if total <= 0:
            return (
                current > 0
                and current % _INDETERMINATE_MILESTONE_STEP == 0
                and current != self._last_milestone
            )

        if total >= 1000:
            step = 1000
        else:
            step = max(1, total // 5)

        if current == total:
            return current != self._last_milestone

        if current % step == 0 and current != self._last_milestone:
            return True

        return False

    def update(self, current: int, stats: dict[str, int]) -> None:
        """Update progress with current item count and stats dictionary."""
        milestone_msg: str | None = None

        with self._lock:
            if self._finished:
                return

            self._last_current = current
            now = time.monotonic()
            is_first_or_last = current == 1 or (self._total > 0 and current == self._total)

            if self._should_log_milestone(current, self._total):
                self._last_milestone = current
                if self._logger is not None:
                    milestone_msg = self._format_milestone_log(current, stats)

            if (
                self._is_tty
                and self._stream is not None
                and (
                    is_first_or_last or (now - self._last_update_time >= self._min_interval_seconds)
                )
            ):
                line = self._format_status_line(current, stats)
                if line != self._last_rendered_line or is_first_or_last:
                    self._hide_cursor()
                    self._last_update_time = now
                    self._last_rendered_line = line

                    padding = max(0, self._last_len - len(line))
                    self._stream.write("\r" + line + (" " * padding))
                    self._stream.flush()
                    self._last_len = len(line)

        if milestone_msg is not None and self._logger is not None:
            self._logger.info(milestone_msg, extra={"is_progress": True})

    def finish(self, stats: dict[str, int]) -> None:
        """Finalize progress display, writing final line and newline."""
        milestone_msg: str | None = None

        with self._lock:
            if self._finished:
                return
            self._finished = True

            final_count = self._total if self._total > 0 else self._last_current
            if (self._total > 0 or self._last_current > 0) and self._last_milestone != final_count:
                self._last_milestone = final_count
                if self._logger is not None:
                    milestone_msg = self._format_milestone_log(final_count, stats)

            if self._is_tty and self._stream is not None:
                self._show_cursor()
                line = self._format_status_line(final_count, stats)
                padding = max(0, self._last_len - len(line))
                self._stream.write("\r" + line + (" " * padding) + "\n")
                self._stream.flush()
                self._last_len = 0

        try:
            if milestone_msg is not None and self._logger is not None:
                self._logger.info(milestone_msg, extra={"is_progress": True})
        finally:
            self._teardown_interleaving_guard()
