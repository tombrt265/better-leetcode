"""Tiny client for LeetCode's public GraphQL API (no login needed)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

GRAPHQL_URL = "https://leetcode.com/graphql"

_HEADERS = {
    "Content-Type": "application/json",
    "Referer": "https://leetcode.com",
    "User-Agent": "Mozilla/5.0 (better-leetcode)",
}

_QUESTION_QUERY = """
query question($slug: String!) {
  question(titleSlug: $slug) {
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


class LeetCodeError(Exception):
    pass


def _post(query: str, variables: dict | None = None) -> dict:
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(GRAPHQL_URL, data=body, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.load(resp)
    except urllib.error.URLError as exc:
        raise LeetCodeError(f"Could not reach leetcode.com: {exc}") from exc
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
