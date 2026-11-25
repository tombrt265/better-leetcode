"""Tiny client for LeetCode's GraphQL API, plus the REST endpoints used for submitting.

Public data (problems, the daily) needs no login. Your progress and submitting use the
session of a browser where you're logged in to leetcode.com (see auth.py).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import auth

BASE_URL = "https://leetcode.com"
GRAPHQL_URL = f"{BASE_URL}/graphql"

_HEADERS = {
    "Content-Type": "application/json",
    "Referer": "https://leetcode.com",
    "User-Agent": "Mozilla/5.0 (better-leetcode)",
}

_QUESTION_QUERY = """
query question($slug: String!) {
  question(titleSlug: $slug) {
    questionId
    questionFrontendId
    title
    titleSlug
    difficulty
    isPaidOnly
    content
    exampleTestcaseList
    metaData
    topicTags { name }
    codeSnippets { langSlug code }
  }
}
"""

_DAILY_QUERY = """
query { activeDailyCodingChallengeQuestion { date question { titleSlug } } }
"""

_SEARCH_QUERY = """
query search($filters: QuestionListFilterInput) {
  questionList(categorySlug: "", limit: 20, skip: 0, filters: $filters) {
    data { questionFrontendId titleSlug }
  }
}
"""

_LIST_QUERY = """
query list($skip: Int!, $limit: Int!) {
  questionList(categorySlug: "", limit: $limit, skip: $skip, filters: {}) {
    totalNum
    data {
      questionFrontendId title titleSlug difficulty isPaidOnly acRate
      topicTags { name slug }
    }
  }
}
"""
_LIST_PAGE = 100  # the API caps a page at 100 questions

_USER_QUERY = "query { userStatus { isSignedIn username } }"

# filters.status: AC = solved, TRIED = attempted but never accepted
_PROGRESS_QUERY = """
query progress($skip: Int!, $limit: Int!, $filters: QuestionListFilterInput) {
  questionList(categorySlug: "", limit: $limit, skip: $skip, filters: $filters) {
    totalNum
    data { titleSlug }
  }
}
"""


class LeetCodeError(Exception):
    pass


class NotSignedInError(LeetCodeError):
    """No usable leetcode.com login (none in any browser, or LeetCode rejected it)."""


def _not_signed_in() -> NotSignedInError:
    why = auth.last_error or "the session has expired"
    return NotSignedInError(f"Not logged in to LeetCode ({why}). Log in at leetcode.com in your browser.")


def _request(url: str, body: dict | None = None, *, signed_in: bool = False, referer: str = BASE_URL) -> dict:
    """GET (body=None) or POST JSON to leetcode.com. signed_in=True sends your browser session."""
    headers = dict(_HEADERS, Referer=referer)
    if signed_in:
        session = auth.get_session()
        if session is None:
            raise _not_signed_in()
        headers.update({"Cookie": session.cookie_header, "x-csrftoken": session.csrftoken, "Origin": BASE_URL})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        if signed_in and exc.code in (401, 403):
            auth.forget()  # maybe you logged in again since; re-read the browser next time
            raise _not_signed_in() from exc
        if exc.code == 429:
            raise LeetCodeError("LeetCode says: too many requests - wait a moment and try again") from exc
        raise LeetCodeError(f"leetcode.com answered HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise LeetCodeError(f"Could not reach leetcode.com: {exc}") from exc
    except ValueError as exc:  # HTML instead of JSON, e.g. a Cloudflare challenge
        raise LeetCodeError("leetcode.com sent an unexpected (non-JSON) reply") from exc


def _post(query: str, variables: dict | None = None, *, signed_in: bool = False) -> dict:
    payload = _request(GRAPHQL_URL, {"query": query, "variables": variables or {}}, signed_in=signed_in)
    if payload.get("errors"):
        raise LeetCodeError(payload["errors"][0].get("message", "GraphQL error"))
    return payload["data"]


def daily_slug() -> str:
    data = _post(_DAILY_QUERY)
    return data["activeDailyCodingChallengeQuestion"]["question"]["titleSlug"]


def slug_for_id(frontend_id: str) -> str:
    data = _post(_SEARCH_QUERY, {"filters": {"searchKeywords": frontend_id}})
    for q in (data.get("questionList") or {}).get("data") or []:
        if q["questionFrontendId"] == frontend_id:
            return q["titleSlug"]
    raise LeetCodeError(f"No problem with number {frontend_id} found")


def fetch_question(slug: str) -> dict:
    data = _post(_QUESTION_QUERY, {"slug": slug})
    q = data.get("question")
    if not q:
        raise LeetCodeError(f"Problem '{slug}' not found")
    if not q.get("content"):
        raise LeetCodeError(f"Problem '{slug}' is premium-only; its statement isn't public")
    return q


def fetch_question_list() -> list[dict]:
    """Every question's number, title, slug, difficulty, premium flag, acceptance and tags."""
    def page(skip: int) -> dict:
        return _post(_LIST_QUERY, {"skip": skip, "limit": _LIST_PAGE})["questionList"]

    first = page(0)
    total = first["totalNum"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        rest = list(pool.map(page, range(_LIST_PAGE, total, _LIST_PAGE)))
    questions: list[dict] = []
    for chunk in [first, *rest]:
        questions.extend(chunk["data"])
    return questions


# --------------------------------------------------------------------------- your account


def username() -> str:
    """Your LeetCode username. Raises NotSignedInError if there's no valid browser session."""
    status = _post(_USER_QUERY, signed_in=True)["userStatus"]
    if not status.get("isSignedIn"):
        auth.forget()
        raise _not_signed_in()
    return status["username"]


def fetch_progress() -> dict[str, str]:
    """{slug: "ac" | "notac"} for every problem you've solved / attempted on LeetCode."""
    out: dict[str, str] = {}
    for status, mark in (("TRIED", "notac"), ("AC", "ac")):
        skip, total = 0, 1
        while skip < total:
            page = _post(_PROGRESS_QUERY, {"skip": skip, "limit": _LIST_PAGE, "filters": {"status": status}}, signed_in=True)
            page = page["questionList"]
            total = page["totalNum"]
            out.update((q["titleSlug"], mark) for q in page["data"])
            if not page["data"]:
                break
            skip += len(page["data"])
    return out


def submit(slug: str, question_id: str, code: str, lang: str = "python3") -> int:
    """Submit code for judging on LeetCode. Returns the submission id to poll with check_submission()."""
    reply = _request(
        f"{BASE_URL}/problems/{slug}/submit/",
        {"lang": lang, "question_id": question_id, "typed_code": code},
        signed_in=True, referer=f"{BASE_URL}/problems/{slug}/",
    )
    if "submission_id" not in reply:
        raise LeetCodeError(reply.get("error") or f"LeetCode didn't accept the submission: {reply}")
    return int(reply["submission_id"])


def check_submission(submission_id: int, slug: str) -> dict:
    """The judge's state for a submission; finished once reply["state"] == "SUCCESS"."""
    return _request(
        f"{BASE_URL}/submissions/detail/{submission_id}/check/",
        signed_in=True, referer=f"{BASE_URL}/problems/{slug}/",
    )
