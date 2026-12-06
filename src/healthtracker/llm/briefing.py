"""K2-K3: the detailed briefing, one LLM call per section (recovery, training, nutrition, outlook).

Each call sees only its section's observations and visible actions and must return
{"sentences": [{"text", "refs"}]}, every sentence citing what it rests on (guard.check_section).
A section that fails after one retry falls back to its own template alone; the template is the
observations' and actions' own sentences, so an LLM outage still gives a full briefing.
"""

from __future__ import annotations

import json
import logging
from datetime import date

import psycopg
from psycopg.types.json import Jsonb

from healthtracker.db import execute, insert
from healthtracker.jsonutil import to_jsonable
from healthtracker.llm.client import LLMUnavailable, chat_json
from healthtracker.llm.guard import check_section
from healthtracker.recommend.observations import (
    DOMAIN_SECTION,
    SECTION_TITLES,
    SECTIONS,
    Observation,
)

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You write one section of a personal training system's morning briefing.
Code has already worked out every fact and every piece of advice; your only job is wording.

You get JSON with "observations" (facts, each with an id, a sentence, and its numbers) and
"actions" (advice code decided, each with an id and text). Return JSON:
{"sentences": [{"text": str, "refs": [id, ...]}]}

Rules:
- Write 2-6 plain sentences in second person that read as a short paragraph.
- Every sentence lists in "refs" the ids of the observations and actions it is based on.
- Use only numbers that appear in the items a sentence cites. Never calculate, convert, or estimate.
- Give advice (should, try, aim, keep, avoid, ...) only in a sentence that cites an action, and then
  only what that action says, keeping its target numbers exactly. Sentences that cite only
  observations describe; they never advise.
- Cite every action at least once. You may leave out minor observations.
- Describe; don't interpret. No causes, guesses, or judgments the input doesn't make: nothing like
  "indicating fatigue", "which may affect recovery", "showing good consistency", or "well above".
- Keep confidence words ("very likely", "likely", ...) exactly as the observations give them.
- No medical claims or diagnoses. Never mention medication, painkillers, or drinking extra water.
- No emojis, no greetings, no headings.
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}},
                "required": ["text", "refs"],
            },
        },
    },
    "required": ["sentences"],
}


def action_section(domain: str, metric: str) -> str:
    from healthtracker.llm.phrase import group_of

    if group_of(domain, metric) == "nutrition":
        return "nutrition"
    return DOMAIN_SECTION.get(domain, "training")


def section_payloads(rec: dict, observations: list[Observation], actions: list[dict],
                     domains: dict[str, str]) -> dict[str, dict]:
    """Per section: its observations and visible actions, as the LLM sees them."""
    d = rec["date"]
    out: dict[str, dict] = {}
    for sec in SECTIONS:
        obs = [{"id": o.id, "text": o.text, "values": o.values} for o in observations if o.section == sec]
        acts = [{"id": f"act_{a['id']}", "text": a["action_text"]} for a in actions
                if action_section(domains.get(a["rule_id"], ""), a["metric"]) == sec]
        if not obs and not acts:
            continue
        out[sec] = to_jsonable({"date": d, "weekday": f"{d:%A}" if isinstance(d, date) else None,
                                "section": sec, "observations": obs, "actions": acts})
    return out


def template_sentences(payload: dict) -> list[dict]:
    return ([{"text": o["text"], "refs": [o["id"]]} for o in payload["observations"]]
            + [{"text": a["text"].rstrip(".") + ".", "refs": [a["id"]]} for a in payload["actions"]])


def phrase_section(payload: dict, actions: list[dict], attempts: int = 2) -> dict:
    tries: list[dict] = []
    for attempt in range(attempts):
        try:
            out = chat_json(SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False), OUTPUT_SCHEMA,
                            temperature=0.2 if attempt == 0 else 0.0)
        except LLMUnavailable as exc:
            return {"output": None, "guard": {"passed": False, "problems": [str(exc)], "attempts": tries}}
        except ValueError as exc:
            tries.append({"problems": [str(exc)]})
            continue
        result = check_section(out, payload, actions)
        if result.passed:
            return {"output": out, "guard": {"passed": True, "attempts": len(tries) + 1}}
        tries.append({"problems": result.problems, "output": out})
        log.info("briefing section failed check: %s", result.problems)
    return {"output": None, "guard": {"passed": False, "attempts": tries}}


def build_briefing(conn: psycopg.Connection, rec: dict, observations: list[Observation], actions: list[dict],
                   domains: dict[str, str], use_llm: bool, shown: bool) -> dict[str, dict]:
    """Write analytics.briefing_section rows for the recommendation; returns them by section."""
    payloads = section_payloads(rec, observations, actions, domains)
    sections: dict[str, dict] = {}
    for pos, (sec, payload) in enumerate(payloads.items()):
        sec_actions = [a for a in actions if f"act_{a['id']}" in {x["id"] for x in payload["actions"]}]
        source, guard = "template", {"passed": None, "attempts": 0}
        sentences = template_sentences(payload)
        if use_llm:
            res = phrase_section(payload, sec_actions)
            guard = res["guard"]
            if res["output"] is not None:
                sentences, source = [{"text": s["text"].strip(), "refs": list(s["refs"])}
                                     for s in res["output"]["sentences"]], "llm"
            else:
                source = "template_fallback"
        sections[sec] = {"section": sec, "position": pos, "sentences": sentences,
                         "observations": payload["observations"], "actions": payload["actions"],
                         "source": source, "guard": guard, "shown": shown}
    execute(conn, "DELETE FROM analytics.briefing_section WHERE recommendation_id = %s", (rec["id"],))
    for s in sections.values():
        row = to_jsonable({"recommendation_id": rec["id"], **s})
        for k in ("sentences", "observations", "actions", "guard"):
            row[k] = Jsonb(row[k])  # empty lists are JSON too, not Postgres arrays
        insert(conn, "analytics.briefing_section", row, returning=None)
    return sections


def render_briefing(sections: dict[str, dict]) -> str:
    out = []
    for s in sorted(sections.values(), key=lambda s: s["position"]):
        out.append(f"**{SECTION_TITLES[s['section']]}**\n\n" + " ".join(x["text"] for x in s["sentences"]) + "\n")
    return "\n".join(out).strip()
