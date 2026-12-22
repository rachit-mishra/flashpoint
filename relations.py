"""
relations.py: LLM labelling of actor-pair relationships for Conflict Watch.

Pipeline (one refresh):
  1. Recall    : keyword matching (main._detect_actors) proposes candidate pairs.
                 Cheap and high-recall, but it can't tell a missile strike from
                 a phone call, or Gaza the place from Hamas the group.
  2. Label     : Claude Haiku 5.5 labels every candidate pair in batches of 20
                 stories, with structured output: relation, confidence, and the
                 exact phrase from the text that justifies it.
  3. Ground    : the quoted evidence must appear verbatim in the story text. An
                 ungrounded quote is treated as low confidence.
  4. Escalate  : low-confidence or ungrounded labels go to an agent (Claude
                 Sonnet 5.5) that can read the full article (web_fetch) and look
                 up the pair's recent history in our database before deciding.
                 Capped per refresh to bound cost.

Every function degrades to "no change" (the keyword label stays) when there is
no API key or a call fails, so the dashboard never depends on the LLM path.
"""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Callable

RELATIONS = ["conflict", "cooperation", "diplomacy", "economic", "co_mention", "not_involved"]

# relation -> value stored in network_observations.type (keeps old UI/edge colours)
RELATION_TO_TYPE = {
    "conflict":     "conflict",
    "cooperation":  "alliance",
    "diplomacy":    "diplomatic",
    "economic":     "economic",
    "co_mention":   "mention",
    "not_involved": None,          # row is deleted: the actor was mis-detected
}

LABEL_MODEL     = "claude-haiku-5-5"
AGENT_MODEL     = "claude-sonnet-5-5"
GOLD_MODEL      = "claude-opus-5-5"    # eval reference labels only (evals/relations_eval.py)
BATCH_SIZE      = 20
ESCALATE_BELOW  = float(os.getenv("RELATION_ESCALATE_BELOW", "0.7"))
AGENT_MAX_CALLS = int(os.getenv("RELATION_AGENT_MAX_PER_REFRESH", "4"))

LABEL_SYSTEM = """You label relationships between pairs of geopolitical actors in news stories.

For every story you get its text and a list of candidate actor pairs. The pairs were proposed by keyword matching, which is often wrong. For each pair decide what THIS story says about how the two actors relate to each other:

- conflict: hostile action or direct confrontation between the two: attacks, strikes, shelling, border clashes, military threats, accusations of sponsoring attacks, sanctions imposed as punishment, expulsions.
- cooperation: working together: alliances, joint exercises, arms or aid supplied by one to the other, security partnerships.
- diplomacy: talks, visits, negotiations, ceasefire or peace efforts, statements addressed to each other without hostile action.
- economic: trade, investment, energy, tariffs or debt between the two, without hostility as the main point.
- co_mention: both appear, but the story is not about their relationship (e.g. listed among many countries, or each in an unrelated role).
- not_involved: one of the actors is not actually in the story; the keyword match was a false positive (for example "Gaza" mentioned as a place when the story is not about Hamas, or a name that refers to something else).

Judge the relationship between the two named actors, not the overall mood of the story. A story about Israel and Iran fighting, where the USA only comments, is conflict for Israel-Iran but diplomacy or co_mention for USA-Iran.

confidence is your probability (0 to 1) that the relation is correct. Use the full range: below 0.7 when the text is short, ambiguous, or you are inferring beyond it.

evidence must be copied exactly, character for character, from the story text: the shortest phrase that supports the label. Use an empty string only for not_involved."""

LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "story": {"type": "integer"},
                    "pairs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "a": {"type": "string"},
                                "b": {"type": "string"},
                                "relation": {"type": "string", "enum": RELATIONS},
                                "confidence": {"type": "number"},
                                "evidence": {"type": "string"},
                            },
                            "required": ["a", "b", "relation", "confidence", "evidence"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["story", "pairs"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

AGENT_SYSTEM = """You are the escalation reviewer for Flashpoint's Conflict Watch. A cheaper model was unsure how two actors relate in a news story. Decide it properly.

You have two tools:
- web_fetch: read the full article at its URL (use it unless the headline alone is decisive).
- pair_history: the recent labelled stories for this actor pair from our database, for context.

Relations: conflict (hostile action or confrontation between the two), cooperation, diplomacy, economic, co_mention (both appear but the story is not about their relationship), not_involved (one actor is not really in the story; the keyword match was wrong).

Judge only what this story says about these two actors. Many publishers block fetching; if the article can't be fetched, decide from the headline and summary and say so in the rationale. evidence is a verbatim quote from the article, headline or summary, with no prefix or commentary. Keep the rationale to two or three sentences."""

AGENT_SCHEMA = {
    "type": "object",
    "properties": {
        "relation": {"type": "string", "enum": RELATIONS},
        "confidence": {"type": "number"},
        "evidence": {"type": "string"},
        "rationale": {"type": "string"},
        "read_article": {"type": "boolean"},
    },
    "required": ["relation", "confidence", "evidence", "rationale", "read_article"],
    "additionalProperties": False,
}

PAIR_HISTORY_TOOL = {
    "name": "pair_history",
    "description": "Recent stories already stored for an actor pair, newest first, with their "
                   "current relation labels. Use it to understand the usual relationship.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
        "required": ["a", "b"],
        "additionalProperties": False,
    },
}


def _client():
    key = os.getenv("ANTHROPIC_API_KEY", "")
    if not key:
        return None
    import anthropic
    return anthropic.Anthropic(api_key=key)


def _text_of(response) -> str:
    return "".join(b.text for b in response.content if b.type == "text")


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("’", "'").replace("‘", "'").split())


def grounded(evidence: str, text: str) -> bool:
    """True if the quoted evidence appears in the story text (whitespace/quote-insensitive)."""
    return bool(evidence.strip()) and _norm(evidence) in _norm(text)


class Usage:
    """Token accounting so evals and logs can report real cost."""
    PRICES = {LABEL_MODEL: (0.10, 0.50), AGENT_MODEL: (2.00, 10.00),
              GOLD_MODEL: (4.00, 20.00)}  # $ per 1M tokens in / out

    def __init__(self):
        self.tokens: dict[str, list[int]] = {}
        self.web_fetches = 0

    def add(self, model: str, usage) -> None:
        t = self.tokens.setdefault(model, [0, 0])
        t[0] += (usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0) \
                + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
        t[1] += usage.output_tokens or 0

    def dollars(self) -> float:
        return sum(i / 1e6 * self.PRICES[m][0] + o / 1e6 * self.PRICES[m][1]
                   for m, (i, o) in self.tokens.items() if m in self.PRICES)


# ── Step 2: batch labelling ─────────────────────────────────────────────────────

def label_stories(stories: list[dict], usage: Usage | None = None) -> dict[tuple, dict]:
    """stories: [{key, text, pairs: [(a, b), ...]}].  Returns {(key, a, b): label}.

    label = {relation, confidence, evidence, grounded}. Pairs missing from the
    model's answer are simply absent from the result.
    """
    client = _client()
    out: dict[tuple, dict] = {}
    if not client:
        return out
    for start in range(0, len(stories), BATCH_SIZE):
        chunk = stories[start:start + BATCH_SIZE]
        listing = "\n\n".join(
            f"Story {i}:\n{s['text'][:1200]}\nPairs: " + "; ".join(f"{a} - {b}" for a, b in s["pairs"])
            for i, s in enumerate(chunk))
        try:
            resp = client.messages.create(
                model=LABEL_MODEL,
                max_tokens=8000,
                system=LABEL_SYSTEM,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": LABEL_SCHEMA}},
                messages=[{"role": "user", "content": listing}],
            )
        except Exception as exc:
            print(f"[Relations] label batch failed: {exc}")
            continue
        if usage:
            usage.add(LABEL_MODEL, resp.usage)
        if resp.stop_reason in ("refusal", "max_tokens"):
            print(f"[Relations] label batch stopped: {resp.stop_reason}")
            continue
        try:
            results = json.loads(_text_of(resp))["results"]
        except (ValueError, KeyError):
            continue
        for r in results:
            idx = r.get("story")
            if not isinstance(idx, int) or not 0 <= idx < len(chunk):
                continue
            story = chunk[idx]
            wanted = {tuple(sorted(p)) for p in story["pairs"]}
            for p in r.get("pairs", []):
                pair = tuple(sorted((p["a"], p["b"])))
                if pair not in wanted:
                    continue
                conf = max(0.0, min(1.0, float(p["confidence"])))
                ok = p["relation"] == "not_involved" or grounded(p["evidence"], story["text"])
                out[(story["key"], *pair)] = {
                    "relation": p["relation"], "confidence": conf,
                    "evidence": p["evidence"], "grounded": ok,
                }
    return out


def needs_escalation(label: dict) -> bool:
    return label["confidence"] < ESCALATE_BELOW or not label["grounded"]


# ── Step 4: escalation agent ────────────────────────────────────────────────────

def review_with_agent(story: dict, a: str, b: str, first_label: dict,
                      history_fn: Callable[[str, str], list[dict]],
                      usage: Usage | None = None) -> dict | None:
    """Agentic review of one uncertain pair. Returns a label dict or None on failure.

    story: {key (url), title, text}. history_fn(a, b) -> recent rows for the pair.
    """
    client = _client()
    if not client:
        return None
    tools = [
        {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 1, "max_content_tokens": 6000},
        PAIR_HISTORY_TOOL,
    ]
    prompt = (
        f"Story URL: {story['key']}\n"
        f"Headline and summary:\n{story['text'][:1500]}\n\n"
        f"Actor pair: {a} - {b}\n"
        f"First-pass label: {first_label['relation']} (confidence {first_label['confidence']:.2f}, "
        f"evidence {'found' if first_label['grounded'] else 'NOT found'} in the text: "
        f"\"{first_label['evidence']}\")\n\n"
        "Decide the relation for this pair."
    )
    messages = [{"role": "user", "content": prompt}]
    container = None
    for _ in range(8):  # bounded agent loop: tool calls + pause_turn resumes
        kwargs = dict(
            model=AGENT_MODEL,
            max_tokens=16000,
            system=AGENT_SYSTEM,
            tools=tools,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": AGENT_SCHEMA}},
            messages=messages,
            # Server-side refusal fallback (routes a declined request to another model)
            extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"},
            extra_body={"fallbacks": "default", **({"container": container} if container else {})},
        )
        try:
            resp = client.messages.create(**kwargs)
        except Exception as exc:
            print(f"[Relations] agent call failed: {exc}")
            return None
        if usage:
            usage.add(AGENT_MODEL, resp.usage)
            usage.web_fetches += sum(1 for blk in resp.content
                                     if blk.type == "server_tool_use" and blk.name == "web_fetch")
        if getattr(resp, "container", None):
            container = resp.container.id
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":
            continue
        if resp.stop_reason == "tool_use":
            results = []
            for blk in resp.content:
                if blk.type != "tool_use":
                    continue
                if blk.name == "pair_history":
                    rows = history_fn(blk.input.get("a", a), blk.input.get("b", b))
                    content = json.dumps(rows[:15], ensure_ascii=False)
                    results.append({"type": "tool_result", "tool_use_id": blk.id, "content": content})
                else:
                    results.append({"type": "tool_result", "tool_use_id": blk.id,
                                    "content": "Unknown tool", "is_error": True})
            messages.append({"role": "user", "content": results})
            continue
        if resp.stop_reason != "end_turn":
            print(f"[Relations] agent stopped: {resp.stop_reason}")
            return None
        try:
            d = json.loads(_text_of(resp))
        except ValueError:
            return None
        return {
            "relation": d["relation"],
            "confidence": max(0.0, min(1.0, float(d["confidence"]))),
            "evidence": d["evidence"], "rationale": d["rationale"],
            "read_article": bool(d["read_article"]), "grounded": True,
        }
    return None


# ── Glue for main.py ────────────────────────────────────────────────────────────

def pair_history_from_db(db_path: str) -> Callable[[str, str], list[dict]]:
    def fn(a: str, b: str) -> list[dict]:
        s, t = sorted((a, b))
        with sqlite3.connect(db_path) as c:
            rows = c.execute("""
                SELECT substr(seen_at,1,10), type, title FROM network_observations
                WHERE source=? AND target=? ORDER BY seen_at DESC LIMIT 15""", (s, t)).fetchall()
        return [{"date": d, "label": ty, "headline": ti} for d, ty, ti in rows]
    return fn


def label_and_store(db_path: str, stories: list[dict], max_agent_calls: int = AGENT_MAX_CALLS) -> dict:
    """Label stories, escalate uncertain pairs, and write results to the DB.

    stories: [{key: url, title, text, pairs}]. Returns a summary for logging.
    """
    usage   = Usage()
    labels  = label_stories(stories, usage)
    by_key  = {s["key"]: s for s in stories}
    history = pair_history_from_db(db_path)
    escalated = 0
    final: dict[tuple, tuple[dict, str]] = {}
    # most uncertain first, so the agent budget goes where it matters
    for k, lab in sorted(labels.items(), key=lambda kv: kv[1]["confidence"]):
        method = "llm"
        if needs_escalation(lab) and escalated < max_agent_calls:
            escalated += 1
            rev = review_with_agent(by_key[k[0]], k[1], k[2], lab, history, usage)
            if rev:
                lab, method = rev, "agent"
        final[k] = (lab, method)

    # Pairs the model skipped in a story it did answer: mark as attempted so
    # they keep their keyword label instead of being retried every refresh.
    answered = {k[0] for k in labels}
    skipped = [(s["key"], *sorted(p)) for s in stories if s["key"] in answered
               for p in s["pairs"] if (s["key"], *sorted(p)) not in labels]

    deleted = updated = 0
    with sqlite3.connect(db_path) as c:
        c.executemany("UPDATE network_observations SET label_method='keyword' "
                      "WHERE url=? AND source=? AND target=?", skipped)
        for (url, s, t), (lab, method) in final.items():
            etype = RELATION_TO_TYPE[lab["relation"]]
            if etype is None:
                c.execute("DELETE FROM network_observations WHERE url=? AND source=? AND target=?",
                          (url, s, t))
                deleted += 1
                continue
            c.execute("""UPDATE network_observations
                         SET type=?, label_method=?, confidence=?, evidence=?, rationale=?
                         WHERE url=? AND source=? AND target=?""",
                      (etype, method, lab["confidence"], lab["evidence"],
                       lab.get("rationale", ""), url, s, t))
            updated += 1
        c.commit()
    return {"labelled": updated, "removed": deleted, "escalated": escalated,
            "cost_usd": round(usage.dollars(), 4), "web_fetches": usage.web_fetches}
