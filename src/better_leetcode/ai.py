"""Claude Haiku as a tutor: hints, concept explanations and follow-up questions."""

from __future__ import annotations

from collections.abc import AsyncIterator

import anthropic

MODEL = "claude-haiku-5-5"

TUTOR_SYSTEM = """\
You are a patient algorithms tutor helping a learner who is working on a LeetCode \
problem in Python. The learner wants to understand the underlying principles well \
enough to solve the problem themselves.

Ground rules:
- Never give the full solution or complete solution code unless the learner explicitly \
asks for the solution. Prefer concepts, guiding questions and small generic examples.
- Use Markdown. Keep code snippets short and generic (illustrating a technique, not \
solving this problem).
- Be concrete and encouraging; assume the learner is new to the technique.

The problem:

# {title} ({difficulty})

{statement}
"""

HINTS_PROMPT = """\
Which basic principles, data structures, algorithms or techniques do I need to have \
understood to solve this problem?

Give me a short checklist (3-6 items). For each item: its name in bold, then one \
sentence on what it is and one sentence hinting *why* it matters here - without \
revealing how the final solution fits together. End with one guiding question I \
should ask myself before I start coding."""

EXPLAIN_PROMPT = """\
Explain the principles I need for this problem at a high level, one section per \
principle ({principles}).

For each principle:
- The core idea in plain words, and the intuition for why it works.
- A tiny generic example (different from this problem), with a few lines of Python if useful.
- Typical time/space complexity, and the "smell" in a problem statement that suggests it.

Finish with a short section "Connecting it to this problem" that points me in the \
right direction with questions, not answers."""


def tutor_system(problem) -> str:
    return TUTOR_SYSTEM.format(title=problem.title, difficulty=problem.difficulty, statement=problem.markdown)


async def stream_reply(system: str, messages: list[dict]) -> AsyncIterator[str]:
    """Yield text chunks from Haiku. Raises TutorError with a friendly message."""
    client = anthropic.AsyncAnthropic()
    try:
        async with client.messages.stream(
            model=MODEL,
            max_tokens=16000,
            system=system,
            messages=messages,
            output_config={"effort": "medium"},
        ) as stream:
            async for text in stream.text_stream:
                yield text
            final = await stream.get_final_message()
        if final.stop_reason == "refusal":
            yield "\n\n*(Haiku declined to answer this one.)*"
        elif final.stop_reason == "max_tokens":
            yield "\n\n*(Answer was cut off.)*"
    except anthropic.AuthenticationError as exc:
        raise TutorError("Anthropic authentication failed - check ANTHROPIC_API_KEY in your .env file.") from exc
    except anthropic.RateLimitError as exc:
        raise TutorError("Rate limited by the Anthropic API - try again in a moment.") from exc
    except anthropic.APIStatusError as exc:
        raise TutorError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise TutorError("Could not connect to the Anthropic API.") from exc
    except anthropic.AnthropicError as exc:
        raise TutorError(str(exc)) from exc
    except TypeError as exc:
        if "authentication" not in str(exc):
            raise
        raise TutorError(
            "No Anthropic API key found. Copy .env.example to .env, set "
            "ANTHROPIC_API_KEY in it, and restart."
        ) from exc
    finally:
        await client.close()


class TutorError(Exception):
    pass
