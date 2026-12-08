"""Output check for LLM messages.

The model must (1) cover exactly the actions the rules made, once each,
(2) use no number that isn't in its input, (3) keep each action's target
numbers, (4) keep the summary descriptive, with no advice of its own, and
(5) say nothing about medication, painkillers, or drinking extra water, and (6) use a
confidence word only if the input's insight records carry it (C5), never a stronger one. Medication
lines come only from approved templates (medication/messages.py); painkillers can
interact with some prescriptions, so injuries point to a physio or doctor instead;
and pushing fluids past the day's goal is the main cause of low sodium in exercise.
Any failure means the plain template is used instead.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from healthtracker.stats.records import OVERCLAIM, WORDS

NUMBER = re.compile(r"\d+(?:\.\d+)?")
ADVICE = re.compile(
    r"\b(should|try|avoid|eat|drink|take|skip|make sure|go to bed|consider|aim|limit|add|"
    r"supplement|stretch|hydrate|rest up|cut back|increase|reduce)\b", re.IGNORECASE)
BANNED = re.compile(
    r"\b(medication|medicine|prescri\w*|doses?|dosing|pills?|ibuprofen|naproxen|aspirin|nsaids?|painkillers?|"
    r"pain relievers?|advil|motrin|aleve|acetaminophen|tylenol|paracetamol|"
    r"drink (?:more|plenty|extra|lots)|plenty of (?:water|fluids)|extra (?:water|fluids)|hydrate more)\b",
    re.IGNORECASE)
MAX_SUMMARY = 600
MAX_MESSAGE = 450


@dataclass
class CheckResult:
    passed: bool
    problems: list[str] = field(default_factory=list)


def numbers_in(text: str) -> set[str]:
    return {_canon(m) for m in NUMBER.findall(text or "")}


def _canon(token: str) -> str:
    f = float(token)
    return str(int(f)) if f == int(f) else f"{f:g}"


def allowed_numbers(payload: dict) -> set[str]:
    """Every number in the input, plus its rounding to 0 and 1 decimals."""
    text = json.dumps(payload, ensure_ascii=False)
    out: set[str] = set()
    for tok in NUMBER.findall(text):
        f = float(tok)
        out.add(_canon(tok))
        out.add(str(int(round(f))))
        out.add(f"{round(f, 1):g}")
    return out


def target_tokens(action: dict) -> set[str]:
    """Target numbers that appear verbatim in the action text must survive phrasing."""
    toks = set()
    text_nums = numbers_in(action["action_text"])
    for key in ("target_value", "target_value_high"):
        v = action.get(key)
        if v is None:
            continue
        tok = _canon(str(v))
        if tok in text_nums:
            toks.add(tok)
    return toks


def check_output(output: dict, payload: dict, actions: list[dict]) -> CheckResult:
    problems: list[str] = []
    if not isinstance(output, dict) or "summary" not in output or "items" not in output:
        return CheckResult(False, ["output does not match schema"])
    summary = str(output.get("summary") or "")
    items = output.get("items") or []
    if not isinstance(items, list):
        return CheckResult(False, ["items is not a list"])

    expected = {a["id"] for a in actions}
    got = [i.get("action_id") for i in items if isinstance(i, dict)]
    if len(got) != len(set(got)):
        problems.append("an action is covered more than once")
    if set(got) != expected:
        missing, extra = expected - set(got), set(got) - expected
        if missing:
            problems.append(f"missing actions {sorted(missing)}")
        if extra:
            problems.append(f"actions not made by the rules {sorted(extra)}")

    allowed = allowed_numbers(payload)
    texts = [summary] + [str(i.get("message") or "") for i in items if isinstance(i, dict)]
    stray = sorted({n for t in texts for n in numbers_in(t)} - allowed)
    if stray:
        problems.append(f"numbers not in the input: {stray}")

    by_id = {a["id"]: a for a in actions}
    for i in items:
        if not isinstance(i, dict) or i.get("action_id") not in by_id:
            continue
        msg = str(i.get("message") or "")
        need = target_tokens(by_id[i["action_id"]])
        if need - numbers_in(msg):
            problems.append(f"action {i['action_id']} lost its target {sorted(need - numbers_in(msg))}")
        if len(msg) > MAX_MESSAGE:
            problems.append(f"action {i['action_id']} message too long")
        if not msg.strip():
            problems.append(f"action {i['action_id']} message empty")

    given = json.dumps(payload, ensure_ascii=False).lower()
    for t in texts:
        low = t.lower()
        for w in OVERCLAIM:
            if re.search(rf"\b{re.escape(w)}\b", low):
                problems.append(f"claims more certainty than any record ('{w}')")
        for w in sorted(WORDS, key=len, reverse=True):  # "very likely" before "likely"
            if re.search(rf"\b{re.escape(w)}\b", low):
                if w not in given:
                    problems.append(f"confidence word '{w}' isn't in the input's records")
                low = re.sub(rf"\b{re.escape(w)}\b", " ", low)
    for t in texts:
        if m := BANNED.search(t):
            problems.append(f"mentions '{m.group(0)}', which only code-made templates may cover")
    if ADVICE.search(summary):
        problems.append(f"summary gives advice ('{ADVICE.search(summary).group(0)}')")
    if len(summary) > MAX_SUMMARY:
        problems.append("summary too long")
    return CheckResult(not problems, problems)


# ------------------------------------------------------------------ K2: sectioned briefing
MAX_SENTENCE = 400
# Advice beyond the brief summary's list: briefing sentences are longer and drift into coaching.
SECTION_ADVICE = re.compile(
    ADVICE.pattern[:-3] + r"|keep|maintain|focus on|make|ensure|prioriti[sz]e|remember|be sure|you need|"
    r"it'?s important|plan to|stick to|listen to|take it easy|ease off|back off)\b", re.IGNORECASE)
# Interpretation the input never makes: causes, guesses, and judgments about what a number means.
INTERPRET = re.compile(
    r"\b(indicat\w*|suggest\w*|may|might|could|possibl\w*|potential\w*|probabl\w*|impact\w*|affect\w*|"
    r"due to|because|caus\w*|sign of|signs of|means|meaning|helps?|showing|shows|reflect\w*|"
    r"(?:a )?result of|leads? to|contribut\w*|good|great|excellent|poor|bad|concerning|healthy)\b",
    re.IGNORECASE)


def confidence_words(text: str) -> list[str]:
    """The confidence phrases in a text, longest first ("very likely" is not also "likely")."""
    low, found = text.lower(), []
    for w in sorted(WORDS, key=len, reverse=True):
        pat = rf"\b{re.escape(w)}\b"
        found += [w] * len(re.findall(pat, low))
        low = re.sub(pat, " ", low)
    return found


def _given(items: list[dict]) -> str:
    return json.dumps(items, ensure_ascii=False)


def check_section(output: dict, payload: dict, actions: list[dict]) -> CheckResult:
    """One briefing section: {"sentences": [{"text", "refs"}]}.

    Every sentence cites at least one observation or action from the input, uses only numbers
    found in what it cites, and gives advice only when it cites an action (an advice word copied
    from a cited observation, e.g. a session's purpose, is quoting code and allowed). Every action
    is cited at least once, with its target number kept. The existing bans and confidence-word
    rules apply to each sentence against what it cites.
    """
    if not isinstance(output, dict) or not isinstance(output.get("sentences"), list):
        return CheckResult(False, ["output does not match schema"])
    sentences = output["sentences"]
    items = {o["id"]: o for o in payload.get("observations", [])}
    items.update({a["id"]: a for a in payload.get("actions", [])})
    action_refs = {a["id"] for a in payload.get("actions", [])}
    by_ref = {f"act_{a['id']}": a for a in actions}
    problems: list[str] = []
    if not sentences:
        return CheckResult(False, ["no sentences"])
    if len(sentences) > len(items) + 2:
        problems.append("more sentences than the input supports")
    cited_actions: dict[str, list[str]] = {}
    for k, s in enumerate(sentences, 1):
        if not isinstance(s, dict):
            problems.append(f"sentence {k} is not an object")
            continue
        text, refs = str(s.get("text") or ""), s.get("refs")
        if not text.strip():
            problems.append(f"sentence {k} is empty")
            continue
        if not isinstance(refs, list) or not refs:
            problems.append(f"sentence {k} cites nothing")
            continue
        bad = [r for r in refs if r not in items]
        if bad:
            problems.append(f"sentence {k} cites unknown ids {bad}")
        cited = [items[r] for r in refs if r in items]
        if not cited:
            continue
        given = _given(cited)
        stray = sorted(numbers_in(text) - allowed_numbers({"cited": cited}))
        if stray:
            problems.append(f"sentence {k} uses numbers not in what it cites: {stray}")
        if len(text) > MAX_SENTENCE:
            problems.append(f"sentence {k} too long")
        quoted_advice = {m.lower() for m in SECTION_ADVICE.findall(given)}
        if not any(r in action_refs for r in refs):
            advice = [m for m in SECTION_ADVICE.findall(text) if m.lower() not in quoted_advice]
            if advice:
                problems.append(f"sentence {k} gives advice ('{advice[0]}') without citing an action")
        quoted = {m.lower() for m in INTERPRET.findall(given)}
        guess = [m for m in INTERPRET.findall(text) if m.lower() not in quoted]
        if guess:
            problems.append(f"sentence {k} interprets ('{guess[0]}'); describe only what the input says")
        for r in refs:
            if r in action_refs:
                cited_actions.setdefault(r, []).append(text)
        low, given_low = text.lower(), given.lower()
        for w in OVERCLAIM:
            if re.search(rf"\b{re.escape(w)}\b", low):
                problems.append(f"sentence {k} claims more certainty than any record ('{w}')")
        have = set(confidence_words(given_low))
        used = confidence_words(low)
        for w in used:
            if w not in have:
                problems.append(f"sentence {k}: confidence word '{w}' isn't in what it cites")
        for c in {str((o.get("values") or {}).get("confidence") or "").lower() for o in cited} - {""}:
            if c not in used:
                problems.append(f"sentence {k} drops the finding's confidence word '{c}'")
        if m := BANNED.search(text):
            problems.append(f"sentence {k} mentions '{m.group(0)}', which only code-made templates may cover")
    for ref in sorted(action_refs):
        texts = cited_actions.get(ref)
        if not texts:
            problems.append(f"action {ref} is not cited")
            continue
        need = target_tokens(by_ref[ref]) if ref in by_ref else set()
        have = set().union(*(numbers_in(t) for t in texts))
        if need - have:
            problems.append(f"action {ref} lost its target {sorted(need - have)}")
    return CheckResult(not problems, problems)
