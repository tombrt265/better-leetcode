"""Textual IDE for practicing LeetCode problems with a Haiku tutor."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from rich.console import Group
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Input,
    Label,
    Markdown,
    OptionList,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)
from textual.widgets.option_list import Option

from . import ai, auth, catalog, leetcode_api
from .editor import CodeEditor
from .leetcode_api import LeetCodeError
from .problem import Problem, load_problem, local_problems, parse_testcases

HARNESS = Path(__file__).with_name("harness.py")
RUN_TIMEOUT = 10.0  # seconds for a full (non-debug) run
JUDGE_TIMEOUT = 120.0  # seconds to wait for LeetCode's judge after submitting
PROGRESS_SYNC = 300.0  # seconds between background syncs of your progress while browsing
PROGRESS_MIN_GAP = 15.0  # don't re-fetch progress more often than this
DIFFICULTY_COLORS = {"Easy": "#00b8a3", "Medium": "#ffc01e", "Hard": "#ff375f"}


# =========================================================================== start screen


class StartScreen(Screen):
    BINDINGS = [
        Binding("d", "daily", "Today's daily", show=True),
        Binding("r", "random", "Random match", show=True),
        Binding("ctrl+f", "focus_search", "Search", show=True),
        Binding("ctrl+r", "reload_account", "Reload login", show=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.questions: list[catalog.QuestionInfo] = []
        self.matches: list[catalog.QuestionInfo] = []
        self.index_age: float | None = None  # unix time of the cached index
        self.refreshing = False
        self._search_timer = None
        # your leetcode.com progress: {slug: "ac" | "notac"}
        self.username, self.progress = catalog.load_progress()
        self.account_state = "cached" if self.username else "checking"  # checking/cached/live/out/error
        self.account_error = ""
        self._progress_fetched = 0.0  # monotonic time of the last fetch started

    def compose(self) -> ComposeResult:
        with Vertical(id="start"):
            with Horizontal(id="head"):
                yield Static("[b]better leetcode[/b]  ·  practice with a Haiku tutor", id="logo")
                yield Static("", id="account")
            with Horizontal(id="open-row"):
                yield Input(placeholder="Problem number or slug (e.g. 1 or two-sum)", id="ref")
                yield Button("Open", id="open", variant="primary")
                yield Button("Today's daily", id="daily", variant="success")
            with Horizontal(id="lists"):
                with Vertical(id="recent-col"):
                    yield Label("Recent problems")
                    yield OptionList(id="recent")
                with Vertical(id="browse-col"):
                    with Horizontal(id="browse-head"):
                        yield Label("Browse problems", id="browse-title")
                        yield Static("", id="browse-status")
                    with Horizontal(id="filters"):
                        yield Select(
                            [(Text(d, style=DIFFICULTY_COLORS[d]), d) for d in catalog.DIFFICULTIES],
                            prompt="Any difficulty", id="f-difficulty",
                        )
                        yield Select([], prompt="Any topic", id="f-topic")
                        yield Select([], prompt="+ topic", id="f-topic2")
                        yield Input(placeholder="Filter by title or number", id="f-text")
                        yield Checkbox("Premium", id="f-paid")
                        yield Checkbox("Hide solved", id="f-unsolved")
                        yield Button("🎲 Random", id="random", variant="primary")
                    yield DataTable(id="browse", cursor_type="row", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#browse", DataTable)
        table.add_column("", key="done", width=1)
        table.add_column("#", key="id", width=5)
        table.add_column("Title", key="title", width=44)
        table.add_column("Difficulty", key="difficulty", width=10)
        table.add_column("Accept.", key="ac", width=7)
        table.add_column("Topics", key="topics")
        self._update_account()
        self._load_index()
        self.set_interval(PROGRESS_SYNC, self._sync_progress)

    def _sync_progress(self, force: bool = False) -> None:
        """Re-fetch your progress from leetcode.com, unless that just happened."""
        if not force and time.monotonic() - self._progress_fetched < PROGRESS_MIN_GAP:
            return
        if self.app.screen is not self:
            return  # the interval keeps ticking while a problem is open
        self._progress_fetched = time.monotonic()
        self._load_progress()

    def on_screen_resume(self) -> None:
        recent = self.query_one("#recent", OptionList)
        recent.clear_options()
        for name, slug in local_problems():
            recent.add_option(Option(name, id=slug))
        # a submission may have just updated the cache: show that right away, then sync with LeetCode
        username, progress = catalog.load_progress()
        if username:
            self.username, self.progress = username, progress
            self._update_account()
        if self.questions:
            self._apply_filters()  # refresh the ✓ marks
        self._sync_progress()

    # ------------------------------------------------------------------ question index

    @work(thread=True, exclusive=True, group="index")
    def _load_index(self, force: bool = False) -> None:
        """Show the cached index right away, then refresh it from leetcode.com if it's old."""
        cached = catalog.load_cached()
        if cached:
            self.app.call_from_thread(self._set_index, cached)
        if cached and not force and not catalog.is_stale():
            return
        self.app.call_from_thread(self._set_refreshing, True)
        try:
            fresh = catalog.refresh()
        except LeetCodeError as exc:
            if not cached:
                self.app.call_from_thread(
                    self.notify, f"Couldn't download the problem list: {exc}", severity="error", timeout=8)
            fresh = None
        finally:
            self.app.call_from_thread(self._set_refreshing, False)
        if fresh:
            self.app.call_from_thread(self._set_index, fresh)

    def _set_refreshing(self, on: bool) -> None:
        self.refreshing = on
        self._update_status()

    def _set_index(self, questions: list[catalog.QuestionInfo]) -> None:
        self.questions = questions
        self.index_age = catalog.cache_time()
        options = [(t, t) for t in catalog.all_tags(questions)]
        for sel_id in ("#f-topic", "#f-topic2"):
            sel = self.query_one(sel_id, Select)
            keep = sel.value
            sel.set_options(options)
            if keep != Select.NULL and (keep, keep) in options:
                sel.value = keep
        self._apply_filters()

    def _update_status(self) -> None:
        status = self.query_one("#browse-status", Static)
        if not self.questions:
            status.update("[i]Downloading the problem list…[/i]" if self.refreshing else "[red]No problem list[/red]")
            return
        text = f"{len(self.matches):,} of {len(self.questions):,}"
        if self.refreshing:
            text += " · [i]updating…[/i]"
        elif self.index_age:
            text += f" · updated {_ago(self.index_age)}"
        status.update(f"[dim]{text}[/dim]")

    # ------------------------------------------------------------------ your account

    @work(thread=True, exclusive=True, group="progress")
    def _load_progress(self, reload_login: bool = False) -> None:
        """Read the browser login and fetch which problems you've solved on leetcode.com."""
        if reload_login:
            auth.get_session(reload=True)
        try:
            username, progress = catalog.refresh_progress()
        except leetcode_api.NotSignedInError as exc:
            catalog.forget_progress()
            self.app.call_from_thread(self._set_progress, None, {}, "out", str(exc))
        except LeetCodeError as exc:
            # offline or LeetCode hiccup: keep showing the cached progress
            self.app.call_from_thread(self._set_progress, self.username, self.progress, "error", str(exc))
        else:
            self.app.call_from_thread(self._set_progress, username, progress, "live", "")

    def _set_progress(self, username: str | None, progress: dict[str, str], state: str, error: str) -> None:
        self.username, self.progress = username, progress
        self.account_state, self.account_error = state, error
        self._update_account()
        if self.questions:
            self._apply_filters()

    def _update_account(self) -> None:
        label = self.query_one("#account", Static)
        solved = sum(1 for v in self.progress.values() if v == catalog.SOLVED)
        session = auth.peek()
        source = f" via {session.browser}" if session else ""
        if self.account_state == "checking":
            label.update("[dim i]checking LeetCode login…[/]")
        elif self.account_state == "out":
            label.update("[yellow]not logged in[/] [dim]· log in at leetcode.com in your browser, then Ctrl+R[/]")
        else:
            text = f"👤 [b]{escape(self.username or '?')}[/b] [dim]· {solved} solved{source}[/]"
            if self.account_state == "error":
                text += " [yellow](offline - cached)[/]"
            label.update(text)
        label.tooltip = self.account_error or None

    def action_reload_account(self) -> None:
        self._progress_fetched = time.monotonic()
        self.account_state = "checking"
        self._update_account()
        self._load_progress(reload_login=True)

    # ------------------------------------------------------------------ filtering

    def _filters(self) -> dict:
        def val(sel_id: str) -> str | None:
            v = self.query_one(sel_id, Select).value
            return None if v == Select.NULL else v

        tags = tuple(t for t in (val("#f-topic"), val("#f-topic2")) if t)
        return {
            "difficulty": val("#f-difficulty"),
            "tags": tags,
            "text": self.query_one("#f-text", Input).value,
            "include_paid": self.query_one("#f-paid", Checkbox).value,
            "exclude": self._solved() if self.query_one("#f-unsolved", Checkbox).value else frozenset(),
        }

    def _solved(self) -> set[str]:
        return {slug for slug, st in self.progress.items() if st == catalog.SOLVED}

    def _mark(self, slug: str, local: set[str]) -> Text | str:
        status = self.progress.get(slug)
        if status == catalog.SOLVED:
            return Text("✓", style="bold green")
        if status == catalog.ATTEMPTED:
            return Text("~", style="yellow")
        if slug in local:
            return Text("•", style="dim")
        return ""

    def _apply_filters(self) -> None:
        self.matches = catalog.search(self.questions, **self._filters())
        local = {slug for _, slug in local_problems()}
        table = self.query_one("#browse", DataTable)
        table.clear()
        for q in self.matches:
            title = _clip(q.title, 44)
            if q.paid_only:
                title = Text(title + " 🔒", style="dim")
            table.add_row(
                self._mark(q.slug, local),
                q.id,
                title,
                Text(q.difficulty, style=DIFFICULTY_COLORS.get(q.difficulty, "")),
                f"{q.ac_rate:.0f}%",
                Text(_clip(", ".join(q.tags), 50), style="dim"),
                key=q.slug,
            )
        self._update_status()

    @on(Select.Changed)
    @on(Checkbox.Changed, "#f-paid")
    @on(Checkbox.Changed, "#f-unsolved")
    def _filters_changed(self) -> None:
        if self.questions:
            self._apply_filters()

    @on(Input.Changed, "#f-text")
    def _text_changed(self) -> None:
        # debounce: re-filtering ~4k rows on every keystroke feels sluggish
        if self._search_timer:
            self._search_timer.stop()
        self._search_timer = self.set_timer(0.2, self._filters_changed)

    @on(Input.Submitted, "#f-text")
    def _text_submitted(self) -> None:
        self.query_one("#browse", DataTable).focus()

    def action_focus_search(self) -> None:
        self.query_one("#f-text", Input).focus()

    @on(DataTable.RowSelected, "#browse")
    def _browse_selected(self, event: DataTable.RowSelected) -> None:
        self.app.open_problem(event.row_key.value)

    @on(Button.Pressed, "#random")
    def action_random(self) -> None:
        if not self.questions:
            self.notify("The problem list isn't loaded yet", severity="warning")
            return
        done = {slug for _, slug in local_problems()} | self._solved()
        q = catalog.pick_random(self.matches, exclude=done)
        if q is None:
            self.notify("No problems match these filters", severity="warning")
        else:
            self.app.open_problem(q.slug)

    # ------------------------------------------------------------------ opening

    @on(Input.Submitted, "#ref")
    @on(Button.Pressed, "#open")
    def _open(self) -> None:
        ref = self.query_one("#ref", Input).value.strip()
        if ref:
            self.app.open_problem(ref)

    @on(Button.Pressed, "#daily")
    def action_daily(self) -> None:
        self.app.open_problem("daily")

    @on(OptionList.OptionSelected, "#recent")
    def _recent(self, event: OptionList.OptionSelected) -> None:
        self.app.open_problem(event.option.id)


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _ago(ts: float) -> str:
    secs = max(0, time.time() - ts)
    if secs < 90:
        return "just now"
    if secs < 5400:
        return f"{secs / 60:.0f} min ago"
    if secs < 2 * 86400:
        return f"{secs / 3600:.0f} h ago"
    return f"{secs / 86400:.0f} days ago"


# =========================================================================== session screen


class SessionScreen(Screen):
    BINDINGS = [
        Binding("f2", "hints", "Hints", priority=True),
        Binding("shift+f2", "hints(True)", "Re-hint", show=False, priority=True),
        Binding("f3", "explain", "Explain", priority=True),
        Binding("shift+f3", "explain(True)", "Re-explain", show=False, priority=True),
        Binding("f4", "ask", "Ask", priority=True),
        Binding("f5", "run", "Run", priority=True),
        Binding("f6", "debug", "Debug/Cont", priority=True),
        Binding("f7", "step('step')", "Into", priority=True),
        Binding("f8", "step('next')", "Over", priority=True),
        Binding("f10", "step('out')", "Out", priority=True),
        Binding("f9", "toggle_breakpoint", "Breakpt", priority=True),
        Binding("f12", "stop", "Stop", priority=True),
        Binding("f11", "submit", "Submit", priority=True),
        Binding("ctrl+s", "save", "Save", show=False, priority=True),
        Binding("ctrl+b", "copy_solution", "Copy code", priority=True),
        Binding("ctrl+o", "problems", "Problems", priority=True),
    ]

    def __init__(self, problem: Problem) -> None:
        super().__init__()
        self.problem = problem
        self.proc: asyncio.subprocess.Process | None = None
        self.debugging = False
        self.paused = False
        self.pending_bp_cmds: list[str] = []
        self.ai_busy: set[str] = set()
        self.chat: list[dict] = []
        self.chat_md = ""
        self._saved_text = ""
        self._saved_mtime = 0.0
        self._stdout_buf = ""
        self._result_count = self._pass_count = 0
        self.submitting = False

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        p = self.problem
        color = DIFFICULTY_COLORS.get(p.difficulty, "white")
        with Horizontal(id="toolbar"):
            yield Static(f"[b]{p.id}. {escape(p.title)}[/b]  [{color}]{p.difficulty}[/]", id="title")
            yield Button("💡 Hints F2", action="screen.hints", compact=True, id="btn-hints")
            yield Button("📖 Explain F3", action="screen.explain", compact=True, id="btn-explain")
            yield Button("▶ Run F5", action="screen.run", compact=True, variant="success")
            yield Button("🐞 Debug F6", action="screen.debug", compact=True, variant="warning", id="btn-debug")
            yield Button("↓ Into F7", action="screen.step('step')", compact=True, classes="dbg")
            yield Button("↷ Over F8", action="screen.step('next')", compact=True, classes="dbg")
            yield Button("↑ Out F10", action="screen.step('out')", compact=True, classes="dbg")
            yield Button("■ Stop F12", action="screen.stop", compact=True, variant="error", classes="dbg")
            yield Button("● Bp F9", action="screen.toggle_breakpoint", compact=True)
            yield Button("⬆ Submit F11", action="screen.submit", compact=True, variant="primary", id="btn-submit")
        with Horizontal(id="main"):
            with TabbedContent(id="left"):
                with TabPane("Problem", id="tab-problem"):
                    with VerticalScroll():
                        yield Markdown(p.markdown)
                with TabPane("Hints", id="tab-hints"):
                    with VerticalScroll():
                        yield Markdown("Press **F2** (or 💡 Hints) to ask Haiku which principles you need.", id="hints-md")
                with TabPane("Explanation", id="tab-explain"):
                    with VerticalScroll():
                        yield Markdown("Press **F3** (or 📖 Explain) for a high-level explanation of the principles.", id="explain-md")
                with TabPane("Ask Haiku", id="tab-ask"):
                    with Vertical():
                        with VerticalScroll(id="chat-scroll"):
                            yield Markdown(
                                "Ask anything about the problem or your code. Haiku sees your current "
                                "solution and nudges you instead of solving it for you.",
                                id="chat-md",
                            )
                        yield Input(placeholder="Ask Haiku… (Enter to send)", id="ask-input")
            with Vertical(id="right"):
                yield CodeEditor(p.solution_path.read_text(), id="editor")
                with TabbedContent(id="bottom"):
                    with TabPane("Results", id="tab-results"):
                        yield RichLog(id="results", wrap=True, markup=True)
                    with TabPane("Debugger", id="tab-debugger"):
                        with Horizontal():
                            yield DataTable(id="vars", zebra_stripes=True, cursor_type="row")
                            with Vertical(id="dbg-side"):
                                yield Static("Not debugging. Set breakpoints (F9 or click the gutter), then press F6.", id="dbg-status")
                                yield RichLog(id="dbg-out", wrap=True, markup=False)
                    with TabPane("Testcases", id="tab-testcases"):
                        yield TextArea(p.testcases_path.read_text(), id="testcases", soft_wrap=True)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"{self.problem.id}. {self.problem.title}"
        self.query_one("#vars", DataTable).add_columns("Name", "Type", "Value")
        self._saved_text = self.editor.text
        self._saved_mtime = self.problem.solution_path.stat().st_mtime
        self.set_interval(1.0, self._sync_with_disk)
        self._set_debug_ui(False)
        self.editor.focus()
        for kind in ("hints", "explain"):
            cached = self._cache_path(kind)
            if cached.exists():
                self.query_one(f"#{kind}-md", Markdown).update(cached.read_text())

    @property
    def editor(self) -> CodeEditor:
        return self.query_one("#editor", CodeEditor)

    @property
    def results(self) -> RichLog:
        return self.query_one("#results", RichLog)

    # ------------------------------------------------------------------ files

    def action_save(self, quiet: bool = False) -> None:
        text = self.editor.text
        self.problem.solution_path.write_text(text)
        self.problem.testcases_path.write_text(self.query_one("#testcases", TextArea).text)
        self._saved_text = text
        self._saved_mtime = self.problem.solution_path.stat().st_mtime
        if not quiet:
            self.notify(f"Saved {self.problem.solution_path}", timeout=2)

    def _sync_with_disk(self) -> None:
        """Autosave our edits; pick up edits made in an external editor."""
        path = self.problem.solution_path
        try:
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            return
        if mtime > self._saved_mtime and self.editor.text == self._saved_text:
            text = path.read_text()
            self.editor.load_text(text)
            self._saved_text, self._saved_mtime = text, mtime
            self.notify("Reloaded solution.py (changed on disk)", timeout=2)
        elif self.editor.text != self._saved_text:
            self.action_save(quiet=True)

    def on_unmount(self) -> None:
        try:
            self.action_save(quiet=True)
        except Exception:  # noqa: BLE001 - never block quitting
            pass
        if self.proc and self.proc.returncode is None:
            self.proc.kill()

    def action_copy_solution(self) -> None:
        self.app.copy_to_clipboard(self.editor.text)
        self.notify("Solution copied - paste it into LeetCode")

    def action_problems(self) -> None:
        self.app.pop_screen()

    # ------------------------------------------------------------------ Haiku

    def _cache_path(self, kind: str) -> Path:
        return self.problem.dir / {"hints": "hints.md", "explain": "explanation.md"}[kind]

    def action_hints(self, regenerate: bool = False) -> None:
        self.query_one("#left", TabbedContent).active = "tab-hints"
        cache = self._cache_path("hints")
        if cache.exists() and not regenerate:
            self.query_one("#hints-md", Markdown).update(cache.read_text())
            return
        messages = [{"role": "user", "content": ai.HINTS_PROMPT}]
        self._ask_haiku("hints", self.query_one("#hints-md", Markdown), messages, cache)

    def action_explain(self, regenerate: bool = False) -> None:
        self.query_one("#left", TabbedContent).active = "tab-explain"
        cache = self._cache_path("explain")
        if cache.exists() and not regenerate:
            self.query_one("#explain-md", Markdown).update(cache.read_text())
            return
        hints = self._cache_path("hints")
        if hints.exists():
            messages = [
                {"role": "user", "content": ai.HINTS_PROMPT},
                {"role": "assistant", "content": hints.read_text()},
                {"role": "user", "content": ai.EXPLAIN_PROMPT.format(principles="the ones you listed")},
            ]
        else:
            prompt = ai.EXPLAIN_PROMPT.format(principles="first identify the 3-6 principles this problem needs")
            messages = [{"role": "user", "content": prompt}]
        self._ask_haiku("explain", self.query_one("#explain-md", Markdown), messages, cache)

    def action_ask(self) -> None:
        self.query_one("#left", TabbedContent).active = "tab-ask"
        self.query_one("#ask-input", Input).focus()

    @on(Input.Submitted, "#ask-input")
    def _on_ask(self, event: Input.Submitted) -> None:
        question = event.value.strip()
        if not question or "chat" in self.ai_busy:
            return
        event.input.value = ""
        self.chat.append({
            "role": "user",
            "content": f"{question}\n\n<my_current_code>\n```python\n{self.editor.text}\n```\n</my_current_code>",
        })
        self.chat_md += f"\n\n---\n\n**You:** {question}\n\n**Haiku:** "
        self._ask_haiku("chat", self.query_one("#chat-md", Markdown), self.chat, None, prefix=self.chat_md)

    @work(group="ai")
    async def _ask_haiku(self, kind: str, md: Markdown, messages: list[dict], cache: Path | None, prefix: str = "") -> None:
        if kind in self.ai_busy:
            self.notify("Haiku is still answering…")
            return
        self.ai_busy.add(kind)
        await md.update(prefix + "*Haiku is thinking…*")
        text, last = "", 0.0
        try:
            async for chunk in ai.stream_reply(ai.tutor_system(self.problem), messages):
                text += chunk
                if time.monotonic() - last > 0.15:
                    last = time.monotonic()
                    await md.update(prefix + text)
                    if kind == "chat":
                        self.query_one("#chat-scroll").scroll_end(animate=False)
            await md.update(prefix + text)
        except ai.TutorError as exc:
            await md.update(prefix + f"**Error:** {exc}")
            if kind == "chat":
                self.chat.pop()
            return
        finally:
            self.ai_busy.discard(kind)
        if cache is not None:
            cache.write_text(text)
        if kind == "chat":
            self.chat.append({"role": "assistant", "content": text})
            self.chat_md += text
            self.query_one("#chat-scroll").scroll_end(animate=False)

    # ------------------------------------------------------------------ running & debugging

    def _harness_running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def _spec(self, debug: bool) -> Path | None:
        self.action_save(quiet=True)
        cases = parse_testcases(self.query_one("#testcases", TextArea).text)
        if not cases:
            self.notify("No test cases - add some in the Testcases tab", severity="warning")
            return None
        spec = {
            "solution": str(self.problem.solution_path),
            "meta": self.problem.meta,
            "cases": [{"inputs": c.inputs, "expected": c.expected} for c in cases],
            "any_order": self.problem.any_order,
            "debug": debug,
            "breakpoints": sorted(self.editor.breakpoints),
        }
        path = self.problem.dir / ".harness-spec.json"
        path.write_text(json.dumps(spec))
        return path

    def action_run(self) -> None:
        if self._harness_running():
            self.notify("Already running - press F12 to stop", severity="warning")
            return
        spec = self._spec(debug=False)
        if spec:
            self._start_harness(spec, debug=False)

    def action_debug(self) -> None:
        if self.debugging:
            if self.paused:
                self._send("continue")
            return
        if self._harness_running():
            self.notify("Already running - press F12 to stop", severity="warning")
            return
        spec = self._spec(debug=True)
        if spec:
            self._start_harness(spec, debug=True)

    def action_step(self, cmd: str) -> None:
        if not self.debugging:
            self.notify("Start debugging first (F6)", severity="warning")
        elif self.paused:
            self._send(cmd)

    def action_stop(self) -> None:
        if not self._harness_running():
            return
        if self.paused:
            self._send("stop")
        else:
            self.proc.kill()

    def action_toggle_breakpoint(self) -> None:
        self.editor.toggle_breakpoint()

    @on(CodeEditor.BreakpointToggled)
    def _bp_toggled(self, event: CodeEditor.BreakpointToggled) -> None:
        if self.debugging:
            self.pending_bp_cmds.append(f"{'break' if event.enabled else 'clear'} {event.line}")
            if self.paused:
                self._flush_bp_cmds()

    def _flush_bp_cmds(self) -> None:
        for cmd in self.pending_bp_cmds:
            self.proc.stdin.write((cmd + "\n").encode())
        self.pending_bp_cmds.clear()

    def _send(self, cmd: str) -> None:
        if not self._harness_running():
            return
        self._flush_bp_cmds()
        self.proc.stdin.write((cmd + "\n").encode())
        self.paused = False
        self.editor.set_exec_line(None)
        self.query_one("#dbg-status", Static).update("[i]Running…[/i]")

    def _set_debug_ui(self, debugging: bool) -> None:
        for b in self.query("Button.dbg"):
            b.disabled = not debugging
        self.query_one("#btn-debug", Button).label = "⏵ Continue F6" if debugging else "🐞 Debug F6"

    @work(group="harness", exclusive=True)
    async def _start_harness(self, spec_path: Path, debug: bool) -> None:
        self.results.clear()
        self.editor.set_error_line(None)
        self._result_count = self._pass_count = 0
        self._stdout_buf = ""
        self.debugging, self.paused = debug, False
        self.pending_bp_cmds.clear()
        self._set_debug_ui(debug)
        bottom = self.query_one("#bottom", TabbedContent)
        bottom.active = "tab-debugger" if debug else "tab-results"
        if debug:
            self.query_one("#dbg-out", RichLog).clear()
            self.query_one("#vars", DataTable).clear()
            self.query_one("#dbg-status", Static).update("[i]Starting…[/i]")
        n_cases = len(json.loads(spec_path.read_text())["cases"])
        self.results.write(f"[dim]Running {n_cases} test case(s)…[/dim]")

        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(HARNESS), str(spec_path),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=self.problem.dir, limit=16 * 1024 * 1024,
        )
        finished = False
        try:
            deadline = None if debug else time.monotonic() + RUN_TIMEOUT
            while True:
                timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
                try:
                    line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
                except TimeoutError:
                    self.proc.kill()
                    self.results.write(Text(
                        f"⏱ Time limit: stopped after {RUN_TIMEOUT:.0f}s while running case "
                        f"{self._result_count + 1} - infinite loop or too slow?", style="bold red"))
                    finished = True
                    break
                if not line:
                    break
                msg = json.loads(line)
                if msg["type"] in ("done", "stopped"):
                    finished = True
                    if msg["type"] == "stopped":
                        self.results.write(Text("Debugging stopped.", style="yellow"))
                    break
                self._handle_msg(msg)
        finally:
            await self.proc.wait()
            stderr = (await self.proc.stderr.read()).decode(errors="replace").strip()
            if not finished and stderr:
                self.results.write(Text(stderr, style="red"))
            elif not finished and self.proc.returncode not in (0, None) and self.proc.returncode != -9:
                self.results.write(Text(f"Harness exited with code {self.proc.returncode}", style="red"))
            if stderr and finished:
                # print() to stderr from the solution
                self.results.write(Panel(Text(stderr), title="stderr", border_style="dim"))
            self._summary()
            self.debugging = self.paused = False
            self._set_debug_ui(False)
            self.editor.set_exec_line(None)
            if debug:
                self.query_one("#dbg-status", Static).update("Debug session finished. See the Results tab.")

    def _handle_msg(self, msg: dict) -> None:
        kind = msg["type"]
        if kind == "result":
            self._show_result(msg)
        elif kind == "fatal":
            self.results.write(Panel(Text(msg["error"], style="red"), title="Your code doesn't load", border_style="red"))
            self.editor.set_error_line(msg.get("error_line"))
            self.query_one("#bottom", TabbedContent).active = "tab-results"
        elif kind == "stdout":
            self._stdout_buf += msg["text"]
            *lines, self._stdout_buf = self._stdout_buf.split("\n")
            for ln in lines:
                self.query_one("#dbg-out", RichLog).write(ln)
        elif kind == "paused":
            self.paused = True
            self._flush_bp_cmds()
            self.editor.set_exec_line(msg["line"])
            table = self.query_one("#vars", DataTable)
            table.clear()
            for name, typ, value in msg["locals"]:
                table.add_row(name, typ, value)
            stack = " ← ".join(f"{fn}:{ln}" for fn, ln in msg["stack"])
            self.query_one("#dbg-status", Static).update(
                f"[b]Paused[/b] at line {msg['line']} in [b]{msg['func']}[/b] · test case {msg['case'] + 1}\n"
                f"[dim]stack: {stack}[/dim]\n"
                "[dim]F6 continue · F7 step into · F8 step over · F10 step out · F12 stop[/dim]"
            )

    def _show_result(self, r: dict) -> None:
        self._result_count += 1
        meta = self.problem.meta
        if meta.get("systemdesign"):
            names = ["calls", "args"]
        else:
            names = [p["name"] for p in meta.get("params", [])]
        body = Text()
        for i, raw in enumerate(r["inputs"]):
            name = names[i] if i < len(names) else f"arg{i}"
            body.append(f"{name} = ", style="dim").append(raw + "\n")
        if "error" in r:
            body.append(r["error"] + "\n", style="red")
            if r.get("error_line"):
                self.editor.set_error_line(r["error_line"])
        else:
            body.append("Output   ", style="bold").append(r["output"] + "\n")
        if r.get("expected") is not None:
            body.append("Expected ", style="bold").append(r["expected"] + "\n")
        if r.get("note"):
            body.append(f"({r['note']})\n", style="dim italic")
        if r.get("stdout"):
            body.append("stdout\n", style="bold dim").append(r["stdout"].rstrip() + "\n", style="dim")

        passed = r.get("passed")
        if passed:
            self._pass_count += 1
            title, color = f"✔ Case {r['index'] + 1}", "green"
        elif passed is None:
            title, color = f"? Case {r['index'] + 1} (no expected output)", "blue"
        else:
            title, color = f"✘ Case {r['index'] + 1}", "red"
        self.results.write(Panel(body, title=f"{title} · {r['ms']} ms", title_align="left", border_style=color))

    def _summary(self) -> None:
        if not self._result_count:
            return
        ok = self._pass_count == self._result_count
        msg = Text(f"{self._pass_count}/{self._result_count} passed", style="bold green" if ok else "bold red")
        if ok:
            msg.append(
                "  · only your local test cases ran; LeetCode's hidden tests may still catch edge "
                "cases (empty input, duplicates, limits). Press F11 to submit to LeetCode.",
                style="dim",
            )
        self.results.write(msg)

    # ------------------------------------------------------------------ submitting to LeetCode

    def action_submit(self) -> None:
        if self.submitting:
            self.notify("Still waiting for LeetCode's verdict…")
            return
        self.action_save(quiet=True)
        self.submitting = True
        self.query_one("#btn-submit", Button).label = "⏳ Judging…"
        self.query_one("#bottom", TabbedContent).active = "tab-results"
        self.results.clear()
        self.editor.set_error_line(None)
        self.results.write(f"[dim]Submitting {escape(self.problem.title)} to leetcode.com…[/dim]")
        self._submit(self.editor.text)

    @work(thread=True, exclusive=True, group="submit")
    def _submit(self, code: str) -> None:
        call = self.app.call_from_thread
        try:
            question_id = self._question_id()
            submission_id = leetcode_api.submit(self.problem.slug, question_id, code)
            call(self.results.write, "[dim]Submitted - waiting for the judge…[/dim]")
            deadline = time.monotonic() + JUDGE_TIMEOUT
            while True:
                time.sleep(1.0)
                verdict = leetcode_api.check_submission(submission_id, self.problem.slug)
                if verdict.get("state") == "SUCCESS":
                    break
                if time.monotonic() > deadline:
                    raise LeetCodeError(
                        f"No verdict after {JUDGE_TIMEOUT:.0f}s - check your submissions on leetcode.com")
        except LeetCodeError as exc:
            call(self.results.write, Panel(Text(str(exc), style="red"), title="Submit failed", border_style="red"))
        else:
            call(self._show_verdict, verdict)
        finally:
            call(self._submit_done)

    def _question_id(self) -> str:
        """LeetCode's internal question id (not the number shown on the site), needed to submit.
        Problems saved before this was cached in problem.json get it fetched once."""
        qid = self.problem.raw.get("questionId")
        if not qid:
            qid = leetcode_api.fetch_question(self.problem.slug)["questionId"]
            self.problem.raw["questionId"] = qid
            (self.problem.dir / "problem.json").write_text(json.dumps(self.problem.raw, indent=2))
        return qid

    def _submit_done(self) -> None:
        self.submitting = False
        self.query_one("#btn-submit", Button).label = "⬆ Submit F11"

    def _show_verdict(self, v: dict) -> None:
        status = v.get("status_msg") or "Unknown result"
        accepted = status == "Accepted"
        catalog.record_submission(self.problem.slug, accepted)
        body = Text()
        correct, total = v.get("total_correct"), v.get("total_testcases")
        if correct is not None and total:
            body.append(f"{correct} / {total} test cases passed\n", style="bold")
        if accepted:
            for label, value, pct in (
                ("Runtime", v.get("status_runtime"), v.get("runtime_percentile")),
                ("Memory ", v.get("status_memory"), v.get("memory_percentile")),
            ):
                body.append(f"{label}  ", style="dim").append(str(value or "?"))
                if isinstance(pct, (int, float)):
                    body.append(f"  · beats {pct:.1f}%", style="cyan")
                body.append("\n")
        error = v.get("full_compile_error") or v.get("compile_error") \
            or v.get("full_runtime_error") or v.get("runtime_error")
        if error:
            body.append(str(error).rstrip() + "\n", style="red")
        last_input = _joined(v.get("last_testcase") or v.get("input"))
        if last_input and not accepted:
            body.append("Input\n", style="bold").append(last_input + "\n")
            output, expected = _joined(v.get("code_output")), _joined(v.get("expected_output"))
            if output:
                body.append("Output   ", style="bold").append(output + "\n")
            if expected:
                body.append("Expected ", style="bold").append(expected + "\n")
        stdout = _joined(v.get("std_output") or v.get("std_output_list"))
        if stdout and not accepted:
            body.append("stdout\n", style="bold dim").append(stdout + "\n", style="dim")
        if last_input and not accepted:
            expected = _joined(v.get("expected_output"))
            if self._add_testcase(last_input, expected or None):
                body.append("\nAdded this case to the Testcases tab - debug it with F6.", style="dim italic")
        icon, color = ("✔", "green") if accepted else ("✘", "red")
        self.results.write(Panel(body, title=f"{icon} {status} on LeetCode", title_align="left", border_style=color))
        if accepted:
            self.notify(f"Accepted! {self.problem.title} is solved.", timeout=6)

    def _add_testcase(self, inputs: str, expected: str | None) -> bool:
        """Append a failing LeetCode case to testcases.txt unless it's already there."""
        area = self.query_one("#testcases", TextArea)
        cases = parse_testcases(area.text)
        lines = [ln.strip() for ln in inputs.split("\n") if ln.strip()]
        if any(c.inputs == lines for c in cases):
            return False
        block = "\n".join(lines + ([f"=> {expected}"] if expected is not None else []))
        area.load_text(area.text.rstrip("\n") + "\n\n" + block + "\n")
        self.action_save(quiet=True)
        return True


def _joined(value) -> str:
    """LeetCode sends some judge fields as a string and some as a list of lines."""
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(str(x) for x in value).strip()
    return str(value).strip()


# =========================================================================== app


class LeetCodeApp(App):
    TITLE = "better leetcode"
    CSS_PATH = "app.tcss"
    BINDINGS = [Binding("ctrl+q", "quit", "Quit", priority=True)]

    def __init__(self, ref: str | None = None) -> None:
        super().__init__()
        self.initial_ref = ref

    def on_mount(self) -> None:
        self.push_screen(StartScreen())
        if self.initial_ref:
            self.open_problem(self.initial_ref)

    @work(thread=True, exclusive=True, group="load")
    def open_problem(self, ref: str) -> None:
        self.call_from_thread(self.notify, f"Loading {ref}…", timeout=2)
        try:
            problem = load_problem(ref)
        except LeetCodeError as exc:
            self.call_from_thread(self.notify, str(exc), severity="error", timeout=8)
            return
        self.call_from_thread(self.push_screen, SessionScreen(problem))
