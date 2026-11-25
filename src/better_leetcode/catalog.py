"""Locally cached index of every LeetCode question, for browsing by topic and difficulty.

The full list (~4k questions, ~1 MB) is fetched once and stored in
`<workspace>/.question-index.json`; it's refreshed in the background when older than a day.

Your own progress on leetcode.com (solved / attempted) is cached in `<workspace>/.progress.json`
so the ✓ marks show up instantly; it's re-fetched every time the app starts.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass

from . import leetcode_api
from .problem import workspace_root

MAX_AGE = 24 * 3600  # seconds before the cached index is refreshed
DIFFICULTIES = ("Easy", "Medium", "Hard")


@dataclass(frozen=True)
class QuestionInfo:
    id: str
    title: str
    slug: str
    difficulty: str
    paid_only: bool
    ac_rate: float
    tags: tuple[str, ...]  # display names, e.g. "Hash Table"

    @classmethod
    def from_api(cls, q: dict) -> QuestionInfo:
        return cls(
            id=q["questionFrontendId"],
            title=q["title"],
            slug=q["titleSlug"],
            difficulty=q["difficulty"],
            paid_only=bool(q["isPaidOnly"]),
            ac_rate=float(q.get("acRate") or 0.0),
            tags=tuple(t["name"] for t in q.get("topicTags") or []),
        )


def _cache_path():
    return workspace_root() / ".question-index.json"


def load_cached() -> list[QuestionInfo]:
    """The cached index, or [] if there is none (or it's unreadable)."""
    try:
        data = json.loads(_cache_path().read_text())
        return [QuestionInfo.from_api(q) for q in data["questions"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def is_stale() -> bool:
    try:
        return time.time() - _cache_path().stat().st_mtime > MAX_AGE
    except OSError:
        return True


def cache_time() -> float | None:
    try:
        return _cache_path().stat().st_mtime
    except OSError:
        return None


def refresh() -> list[QuestionInfo]:
    """Fetch the full list from leetcode.com and replace the cache. Raises LeetCodeError."""
    raw = leetcode_api.fetch_question_list()
    path = _cache_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fetched": time.time(), "questions": raw}))
    tmp.replace(path)
    return [QuestionInfo.from_api(q) for q in raw]


# --------------------------------------------------------------------------- your progress

SOLVED, ATTEMPTED = "ac", "notac"


def _progress_path():
    return workspace_root() / ".progress.json"


def load_progress() -> tuple[str | None, dict[str, str]]:
    """(username, {slug: "ac" | "notac"}) from the last fetch, or (None, {})."""
    try:
        data = json.loads(_progress_path().read_text())
        return data["username"], dict(data["status"])
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}


def _save_progress(username: str, status: dict[str, str]) -> None:
    path = _progress_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fetched": time.time(), "username": username, "status": status}))
    tmp.replace(path)


def refresh_progress() -> tuple[str, dict[str, str]]:
    """Fetch your progress from leetcode.com and cache it. Raises LeetCodeError / NotSignedInError."""
    username = leetcode_api.username()
    status = leetcode_api.fetch_progress()
    _save_progress(username, status)
    return username, status


def forget_progress() -> None:
    _progress_path().unlink(missing_ok=True)


def record_submission(slug: str, accepted: bool) -> None:
    """Update the cached progress after a submission, without a round trip."""
    username, status = load_progress()
    if username is None:
        return
    if accepted:
        status[slug] = SOLVED
    else:
        status.setdefault(slug, ATTEMPTED)
    _save_progress(username, status)


# --------------------------------------------------------------------------- filtering


def all_tags(questions: list[QuestionInfo]) -> list[str]:
    return sorted({t for q in questions for t in q.tags})


def search(
    questions: list[QuestionInfo],
    *,
    difficulty: str | None = None,
    tags: tuple[str, ...] = (),
    text: str = "",
    include_paid: bool = False,
    exclude: set[str] = frozenset(),
) -> list[QuestionInfo]:
    """Questions matching every given filter. `tags` must *all* be present on a question.
    Slugs in `exclude` (e.g. already solved) are left out."""
    text = text.strip().lower()
    out = []
    for q in questions:
        if q.paid_only and not include_paid:
            continue
        if q.slug in exclude:
            continue
        if difficulty and q.difficulty != difficulty:
            continue
        if tags and not all(t in q.tags for t in tags):
            continue
        if text and text not in q.title.lower() and text != q.id and text not in q.slug:
            continue
        out.append(q)
    return out


def pick_random(questions: list[QuestionInfo], exclude: set[str] = frozenset()) -> QuestionInfo | None:
    """A random question, preferring ones whose slug isn't in `exclude` (e.g. already started)."""
    fresh = [q for q in questions if q.slug not in exclude]
    pool = fresh or questions
    return random.choice(pool) if pool else None
