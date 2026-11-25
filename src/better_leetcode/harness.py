"""Runs a user's solution against test cases in a separate process.

Usage: python harness.py <spec.json>

The spec holds the solution path, LeetCode metaData, the test cases and (for debug
mode) breakpoints. Results/events are written as JSON lines to the original stdout;
the user's own print() output is captured separately. In debug mode, commands
(continue/step/next/out/stop/break N/clear N) are read line by line from stdin.

This file is deliberately self-contained (stdlib only) so it can run as a script.
"""

from __future__ import annotations

import bdb
import io
import json
import math
import os
import reprlib
import sys
import time
import traceback
from collections import deque

# --------------------------------------------------------------------------- LeetCode helpers


class ListNode:
    def __init__(self, val=0, next=None):
        self.val = val
        self.next = next

    def __repr__(self):
        vals, node, seen = [], self, set()
        while node is not None and id(node) not in seen and len(vals) < 50:
            seen.add(id(node))
            vals.append(node.val)
            node = node.next
        tail = ", ...cycle" if node is not None and id(node) in seen else (", ..." if node else "")
        return f"ListNode({' -> '.join(map(str, vals))}{tail})"


class TreeNode:
    def __init__(self, val=0, left=None, right=None):
        self.val = val
        self.left = left
        self.right = right

    def __repr__(self):
        return f"TreeNode({json.dumps(tree_to_list(self, limit=40))})"


def build_list(values):
    dummy = cur = ListNode()
    for v in values or []:
        cur.next = ListNode(v)
        cur = cur.next
    return dummy.next


def list_to_py(node, limit=100_000):
    out, seen = [], set()
    while node is not None and len(out) < limit:
        if id(node) in seen:
            out.append("<cycle>")
            break
        seen.add(id(node))
        out.append(node.val)
        node = node.next
    return out


def build_tree(values):
    if not values or values[0] is None:
        return None
    root = TreeNode(values[0])
    queue, i = deque([root]), 1
    while queue and i < len(values):
        node = queue.popleft()
        if i < len(values) and values[i] is not None:
            node.left = TreeNode(values[i])
            queue.append(node.left)
        i += 1
        if i < len(values) and values[i] is not None:
            node.right = TreeNode(values[i])
            queue.append(node.right)
        i += 1
    return root


def tree_to_list(root, limit=1_000_000):
    out, queue = [], deque([root])
    while queue and len(out) < limit:
        node = queue.popleft()
        if node is None:
            out.append(None)
            continue
        out.append(node.val)
        queue.append(node.left)
        queue.append(node.right)
    while out and out[-1] is None:
        out.pop()
    return out


PRELUDE = """
from typing import *
from collections import *
from heapq import *
from bisect import *
from itertools import *
from functools import *
from math import *
from string import *
from operator import *
import collections, heapq, bisect, itertools, functools, math, string, re, random, sys, operator
"""


def to_arg(value, typ):
    if typ == "ListNode":
        return build_list(value)
    if typ == "TreeNode":
        return build_tree(value)
    if typ == "ListNode[]":
        return [build_list(v) for v in value]
    if typ == "TreeNode[]":
        return [build_tree(v) for v in value]
    return value


def to_jsonable(value):
    if isinstance(value, ListNode):
        return list_to_py(value)
    if isinstance(value, TreeNode):
        return tree_to_list(value)
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((to_jsonable(v) for v in value), key=repr)
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return repr(value)


# --------------------------------------------------------------------------- comparing


def _equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-5)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    return a == b


def _canonical(x):
    if isinstance(x, list):
        return sorted((_canonical(v) for v in x), key=lambda v: json.dumps(v, sort_keys=True))
    return x


def compare(output, expected_raw, any_order):
    """Returns (passed: bool|None, note)."""
    if expected_raw is None:
        return None, ""
    try:
        expected = json.loads(expected_raw)
    except ValueError:
        expected = expected_raw.strip('"')
    if _equal(output, expected):
        return True, ""
    if any_order and isinstance(output, list) and isinstance(expected, list):
        if _equal(_canonical(output), _canonical(expected)):
            return True, "matched ignoring order"
    return False, ""


# --------------------------------------------------------------------------- running


def load_solution(path):
    ns = {"__name__": "solution", "__file__": path, "ListNode": ListNode, "TreeNode": TreeNode}
    exec(PRELUDE, ns)
    with open(path) as f:
        code = compile(f.read(), path, "exec")
    exec(code, ns)
    return ns


def run_case(ns, meta, inputs):
    values = [json.loads(s) for s in inputs]
    if meta.get("systemdesign"):
        return run_design(ns, meta, values)
    if "Solution" not in ns:
        raise NameError("Your file must define `class Solution`")
    fn = getattr(ns["Solution"](), meta["name"])
    params = meta.get("params", [])
    if len(values) != len(params):
        raise ValueError(f"Test case has {len(values)} input line(s) but {meta['name']} takes {len(params)}")
    args = [to_arg(v, p["type"]) for v, p in zip(values, params)]
    ret = fn(*args)
    if meta.get("return", {}).get("type") == "void":
        ret = args[meta.get("output", {}).get("paramindex", 0)]
    return to_jsonable(ret)


def run_design(ns, meta, values):
    method_names, arg_lists = values
    cls = ns.get(meta["classname"])
    if cls is None:
        raise NameError(f"Your file must define `class {meta['classname']}`")
    methods = {m["name"]: m for m in meta.get("methods", [])}
    ctor_types = [p["type"] for p in meta.get("constructor", {}).get("params", [])]
    obj, out = None, []
    for name, args in zip(method_names, arg_lists):
        if obj is None:
            obj = cls(*[to_arg(a, t) for a, t in zip(args, ctor_types)])
            out.append(None)
            continue
        types = [p["type"] for p in methods.get(name, {}).get("params", [])] or [None] * len(args)
        out.append(to_jsonable(getattr(obj, name)(*[to_arg(a, t) for a, t in zip(args, types)])))
    return out


def user_traceback(exc, solution_path):
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == solution_path]
    lines = ["Traceback (your code):"] if frames else []
    for f in frames:
        lines.append(f"  line {f.lineno}, in {f.name}")
        if f.line:
            lines.append(f"    {f.line}")
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines), (frames[-1].lineno if frames else None)


class Protocol:
    def __init__(self):
        self.out = os.fdopen(os.dup(1), "w", buffering=1)

    def send(self, **msg):
        self.out.write(json.dumps(msg) + "\n")
        self.out.flush()


class StdoutForwarder(io.TextIOBase):
    """Captures print() of one test case and (in debug mode) streams it live."""

    def __init__(self, proto, live):
        self.proto, self.live, self.buf = proto, live, []

    def write(self, s):
        self.buf.append(s)
        if self.live and s:
            self.proto.send(type="stdout", text=s)
        return len(s)

    def take(self):
        s = "".join(self.buf)
        self.buf = []
        return s


def run_all(spec, proto, ns, debugger=None):
    meta, solution_path = spec["meta"], spec["solution"]
    fwd = StdoutForwarder(proto, live=debugger is not None)
    for i, case in enumerate(spec["cases"]):
        if debugger:
            debugger.case_index = i
        sys.stdout = fwd
        t0 = time.perf_counter()
        result = {"type": "result", "index": i, "inputs": case["inputs"], "expected": case.get("expected")}
        try:
            output = run_case(ns, meta, case["inputs"])
            result["output"] = json.dumps(output)
            result["passed"], result["note"] = compare(output, case.get("expected"), spec.get("any_order"))
        except bdb.BdbQuit:
            sys.stdout = sys.__stdout__
            raise
        except Exception as exc:  # noqa: BLE001 - report anything the user's code raises
            result["error"], result["error_line"] = user_traceback(exc, solution_path)
            result["passed"] = False
        finally:
            sys.stdout = sys.__stdout__
        result["ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["stdout"] = fwd.take()
        proto.send(**result)


# --------------------------------------------------------------------------- debugger


class Debugger(bdb.Bdb):
    def __init__(self, solution_path, proto):
        super().__init__()
        self.solution = self.canonic(solution_path)
        self.proto = proto
        self.mode = "continue"
        self.case_index = 0
        self._repr = reprlib.Repr()
        self._repr.maxstring = self._repr.maxother = 160
        self._repr.maxlist = self._repr.maxtuple = self._repr.maxset = 40
        self._repr.maxdict = 25
        self._repr.maxlevel = 4

    def user_line(self, frame):
        if self.canonic(frame.f_code.co_filename) != self.solution:
            # Harness/library code: keep moving until we're back in user code.
            if self.mode == "continue":
                self.set_continue()
            else:
                self.set_step()
            return
        self.interaction(frame)

    def _vars(self, frame):
        out = []
        for name, value in frame.f_locals.items():
            if name.startswith("__"):
                continue
            if name == "self":
                attrs = getattr(value, "__dict__", {})
                for k, v in attrs.items():
                    out.append([f"self.{k}", type(v).__name__, self._safe_repr(v)])
                continue
            out.append([name, type(value).__name__, self._safe_repr(value)])
        return out

    def _safe_repr(self, value):
        try:
            return self._repr.repr(value)
        except Exception as exc:  # noqa: BLE001
            return f"<repr failed: {exc}>"

    def interaction(self, frame):
        stack = []
        f = frame
        while f is not None:
            if self.canonic(f.f_code.co_filename) == self.solution:
                stack.append([f.f_code.co_name, f.f_lineno])
            f = f.f_back
        self.proto.send(
            type="paused", line=frame.f_lineno, func=frame.f_code.co_name,
            case=self.case_index, locals=self._vars(frame), stack=stack,
        )
        while True:
            cmd = sys.stdin.readline()
            if not cmd:  # parent went away
                self.set_quit()
                return
            cmd, _, arg = cmd.strip().partition(" ")
            if cmd == "break":
                self.set_break(self.solution, int(arg))
            elif cmd == "clear":
                self.clear_break(self.solution, int(arg))
            elif cmd == "continue":
                self.mode = "continue"
                self.set_continue()
                return
            elif cmd == "step":
                self.mode = "step"
                self.set_step()
                return
            elif cmd == "next":
                self.mode = "step"
                self.set_next(frame)
                return
            elif cmd == "out":
                self.mode = "step"
                self.set_return(frame)
                return
            elif cmd == "stop":
                self.set_quit()
                return


# --------------------------------------------------------------------------- main


def main():
    with open(sys.argv[1]) as f:
        spec = json.load(f)
    proto = Protocol()
    devnull = open(os.devnull, "w")
    os.dup2(devnull.fileno(), 1)  # stray writes to fd 1 can't corrupt the protocol
    sys.stdout = sys.__stdout__ = io.TextIOWrapper(io.FileIO(os.dup(2), "w"), line_buffering=True)
    solution_path = os.path.realpath(spec["solution"])
    spec["solution"] = solution_path
    try:
        ns = load_solution(solution_path)
    except Exception as exc:  # noqa: BLE001 - syntax errors etc.
        if isinstance(exc, SyntaxError):
            msg, line = f"SyntaxError: {exc.msg} (line {exc.lineno})", exc.lineno
        else:
            msg, line = user_traceback(exc, solution_path)
        proto.send(type="fatal", error=msg, error_line=line)
        return

    if not spec.get("debug"):
        run_all(spec, proto, ns)
        proto.send(type="done")
        return

    dbg = Debugger(solution_path, proto)
    for line in spec.get("breakpoints", []):
        dbg.set_break(dbg.solution, line)
    if not spec.get("breakpoints"):
        dbg.mode = "step"  # no breakpoints: pause on the first line of your code
    try:
        dbg.runcall(run_all, spec, proto, ns, dbg)
    except bdb.BdbQuit:
        pass
    proto.send(type="stopped" if dbg.quitting else "done")


if __name__ == "__main__":
    main()
