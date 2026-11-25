"""Python code editor with a breakpoint / execution-line gutter."""

from __future__ import annotations

from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.message import Message
from textual.strip import Strip
from textual.widgets import TextArea

MARKER_WIDTH = 2
BP_STYLE = Style(color="#ff5555", bold=True)
EXEC_STYLE = Style(color="#f1fa8c", bold=True)
ERROR_STYLE = Style(color="#ff5555", bold=True)
EXEC_BG = Style(bgcolor="#4a4413")
ERROR_BG = Style(bgcolor="#4a1a1a")


class CodeEditor(TextArea):
    """TextArea + clickable breakpoint gutter, current-line and error-line highlighting.

    Line numbers in this class's public API are 1-based (like tracebacks)."""

    class BreakpointToggled(Message):
        def __init__(self, line: int, enabled: bool) -> None:
            super().__init__()
            self.line = line
            self.enabled = enabled

    def __init__(self, text: str, **kwargs) -> None:
        super().__init__(
            text,
            language="python",
            show_line_numbers=True,
            tab_behavior="indent",
            soft_wrap=False,
            **kwargs,
        )
        self.breakpoints: set[int] = set()
        self.exec_line: int | None = None
        self.error_line: int | None = None

    # ------------------------------------------------------------------ state

    def toggle_breakpoint(self, line: int | None = None) -> None:
        if line is None:
            line = self.cursor_location[0] + 1
        if not 1 <= line <= self.document.line_count:
            return
        enabled = line not in self.breakpoints
        (self.breakpoints.add if enabled else self.breakpoints.discard)(line)
        self.post_message(self.BreakpointToggled(line, enabled))
        self.refresh_markers()

    def set_exec_line(self, line: int | None) -> None:
        self.exec_line = line
        if line is not None:
            self.scroll_to(y=max(0, line - 1 - self.size.height // 3), animate=False)
        self.refresh_markers()

    def set_error_line(self, line: int | None) -> None:
        self.error_line = line
        self.refresh_markers()

    def refresh_markers(self) -> None:
        self._line_cache.clear()
        self.refresh()

    # ------------------------------------------------------------------ rendering

    @property
    def gutter_width(self) -> int:
        base = super().gutter_width
        return base + MARKER_WIDTH if base else 0

    def _render_line(self, y: int) -> Strip:
        strip = super()._render_line(y)
        if not self.show_line_numbers:
            return strip
        line = self.scroll_offset.y + y + 1
        if line > self.document.line_count:
            return strip

        marker, style, bg = "  ", None, None
        if line == self.error_line:
            marker, style, bg = "✖ ", ERROR_STYLE, ERROR_BG
        if line in self.breakpoints:
            marker, style = "● ", BP_STYLE
        if line == self.exec_line:
            marker, style, bg = ("▶ " if line not in self.breakpoints else "◉ "), EXEC_STYLE, EXEC_BG

        if marker == "  " and bg is None:
            return strip
        rest = strip.crop(MARKER_WIDTH, strip.cell_length)
        if bg is not None:
            rest = Strip([Segment(t, (s or Style()) + bg, c) for t, s, c in rest], rest.cell_length)
        return Strip.join([Strip([Segment(marker, style)], MARKER_WIDTH), rest])

    # ------------------------------------------------------------------ mouse

    async def _on_click(self, event: events.Click) -> None:
        offset = event.get_content_offset(self)
        if offset is not None and offset.x < self.gutter_width:
            self.toggle_breakpoint(self.scroll_offset.y + offset.y + 1)
            event.stop()
