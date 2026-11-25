"""Problem model, local workspace files and test-case parsing."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup
from markdownify import markdownify

from . import leetcode_api


def workspace_root() -> Path:
    """Where problem folders live. Override with $LEETCODE_WORKSPACE."""
    env = os.environ.get("LEETCODE_WORKSPACE")
    root = Path(env).expanduser() if env else Path.cwd() / "problems"
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class TestCase:
    inputs: list[str]  # one JSON value per line, exactly like LeetCode's testcase box
    expected: str | None = None


@dataclass
class Problem:
    raw: dict

    @property
    def id(self) -> str:
        return self.raw["questionFrontendId"]

    @property
    def title(self) -> str:
        return self.raw["title"]

    @property
    def slug(self) -> str:
        return self.raw["titleSlug"]

    @property
    def difficulty(self) -> str:
        return self.raw["difficulty"]

    @property
    def meta(self) -> dict:
        return json.loads(self.raw["metaData"])

    @property
    def is_design(self) -> bool:
        return bool(self.meta.get("systemdesign"))

    @property
    def any_order(self) -> bool:
        return "any order" in self.plain_text.lower()

    @property
    def plain_text(self) -> str:
        return BeautifulSoup(self.raw["content"], "html.parser").get_text()

    @property
    def markdown(self) -> str:
        return html_to_markdown(self.raw["content"])

    @property
    def dir(self) -> Path:
        pid = self.id.zfill(4) if self.id.isdigit() else self.id
        return workspace_root() / f"{pid}-{self.slug}"

    @property
    def solution_path(self) -> Path:
        return self.dir / "solution.py"

    @property
    def testcases_path(self) -> Path:
        return self.dir / "testcases.txt"

    def python_snippet(self) -> str:
        for s in self.raw.get("codeSnippets") or []:
            if s["langSlug"] == "python3":
                return s["code"]
        raise leetcode_api.LeetCodeError("This problem has no Python 3 template")

    def example_testcases(self) -> list[TestCase]:
        outputs = parse_example_outputs(self.raw["content"])
        cases = []
        for i, block in enumerate(self.raw.get("exampleTestcaseList") or []):
            expected = outputs[i] if i < len(outputs) else None
            cases.append(TestCase(block.split("\n"), expected))
        return cases

    def ensure_workspace(self) -> None:
        """Create the problem folder with solution.py and testcases.txt (never overwrites)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "problem.json").write_text(json.dumps(self.raw, indent=2))
        if not self.solution_path.exists():
            self.solution_path.write_text(make_starter(self.python_snippet()))
        if not self.testcases_path.exists():
            self.testcases_path.write_text(format_testcases(self.example_testcases()))


def load_problem(ref: str) -> Problem:
    """ref: 'daily', a problem number ('1') or a slug ('two-sum')."""
    ref = ref.strip()
    if ref.lower() == "daily":
        slug = leetcode_api.daily_slug()
    elif ref.isdigit():
        slug = _local_slug_for_id(ref) or leetcode_api.slug_for_id(ref)
    else:
        slug = ref.lower()
    cached = _find_local(slug)
    if cached is not None:
        return Problem(json.loads(cached.read_text()))
    problem = Problem(leetcode_api.fetch_question(slug))
    problem.ensure_workspace()
    return problem


def local_problems() -> list[tuple[str, str]]:
    """(folder name, slug) of problems already started locally, newest first."""
    out = []
    dirs = [p for p in workspace_root().iterdir() if (p / "problem.json").exists()]
    dirs.sort(key=lambda p: (p / "solution.py").stat().st_mtime if (p / "solution.py").exists() else 0, reverse=True)
    for d in dirs:
        out.append((d.name, json.loads((d / "problem.json").read_text())["titleSlug"]))
    return out


def _find_local(slug: str) -> Path | None:
    for d in workspace_root().glob(f"*-{slug}"):
        if (d / "problem.json").exists():
            return d / "problem.json"
    return None


def _local_slug_for_id(pid: str) -> str | None:
    for d in workspace_root().glob(f"{pid.zfill(4)}-*"):
        if (d / "problem.json").exists():
            return json.loads((d / "problem.json").read_text())["titleSlug"]
    return None


# --------------------------------------------------------------------------- HTML


def html_to_markdown(html: str) -> str:
    # 10<sup>4</sup> would otherwise become "104"
    html = re.sub(r"<sup>(.*?)</sup>", r"^\1", html)
    html = re.sub(r"<sub>(.*?)</sub>", r"_\1", html)
    md = markdownify(html, heading_style="ATX", bullets="-")
    md = md.replace("\xa0", " ")
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def parse_example_outputs(html: str) -> list[str]:
    """Pull the 'Output: ...' value of each example out of the statement."""
    html = re.sub(r"(</p>|<br\s*/?>|</div>|</pre>)", r"\1\n", html)
    text = BeautifulSoup(html, "html.parser").get_text().replace("\xa0", " ")
    return [m.strip() for m in re.findall(r"^\s*Output:?\s*(.+?)\s*$", text, re.M)]


# --------------------------------------------------------------------------- templates


def make_starter(snippet: str) -> str:
    """LeetCode's stub ends method bodies with blank lines; add `pass` so it parses."""
    lines = snippet.rstrip().split("\n")
    out: list[str] = []
    for i, line in enumerate(lines):
        out.append(line)
        stripped = line.strip()
        if stripped.startswith("def ") and stripped.endswith(":"):
            indent = len(line) - len(line.lstrip())
            nxt = next((l for l in lines[i + 1 :] if l.strip()), None)
            if nxt is None or len(nxt) - len(nxt.lstrip()) <= indent:
                out.append(" " * (indent + 4) + "pass")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- testcases.txt

TESTCASES_HEADER = """\
# Test cases - one line per parameter (JSON), just like LeetCode's "Testcase" box.
# Optional: a line starting with "=>" gives the expected output.
# Separate test cases with a blank line. Lines starting with # are ignored.
"""


def format_testcases(cases: list[TestCase]) -> str:
    blocks = []
    for c in cases:
        lines = list(c.inputs)
        if c.expected is not None:
            lines.append(f"=> {c.expected}")
        blocks.append("\n".join(lines))
    return TESTCASES_HEADER + "\n" + "\n\n".join(blocks) + "\n"


def parse_testcases(text: str) -> list[TestCase]:
    cases: list[TestCase] = []
    for block in re.split(r"\n\s*\n", text):
        inputs, expected = [], None
        for line in block.split("\n"):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("=>"):
                expected = s[2:].strip()
            else:
                inputs.append(s)
        if inputs:
            cases.append(TestCase(inputs, expected))
    return cases
