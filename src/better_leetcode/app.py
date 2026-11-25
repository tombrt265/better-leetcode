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
    DataTable,
    Footer,
    Input,
    Label,
    Markdown,
    OptionList,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)
from textual.widgets.option_list import Option

from . import ai
from .editor import CodeEditor
from .leetcode_api import LeetCodeError
from .problem import Problem, load_problem, local_problems, parse_testcases

HARNESS = Path(__file__).with_name("harness.py")
RUN_TIMEOUT = 10.0  # seconds for a full (non-debug) run
DIFFICULTY_COLORS = {"Easy": "#00b8a3", "Medium": "#ffc01e", "Hard": "#ff375f"}


# =========================================================================== start screen


class StartScreen(Screen):
    BINDINGS = [Binding("d", "daily", "Today's daily", show=True)]

    def compose(self) -> ComposeResult:
        with Vertical(id="start"):
            yield Static("[b]better leetcode[/b]  ·  practice with a Haiku tutor", id="logo")
            with Horizontal(id="open-row"):
                yield Input(placeholder="Problem number or slug (e.g. 1 or two-sum)", id="ref")
                yield Button("Open", id="open", variant="primary")
                yield Button("Today's daily", id="daily", variant="success")
            yield Label("Recent problems")
            yield OptionList(id="recent")
        yield Footer()

    def on_screen_resume(self) -> None:
        recent = self.query_one("#recent", OptionList)
        recent.clear_options()
        for name, slug in local_problems():
            recent.add_option(Option(name, id=slug))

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
                "cases (empty input, duplicates, limits) - add some in the Testcases tab.",
                style="dim",
            )
        self.results.write(msg)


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
