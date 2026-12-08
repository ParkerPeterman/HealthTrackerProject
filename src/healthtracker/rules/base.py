"""Rule primitives: what a rule sees (RuleContext) and what it returns (RuleResult)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from healthtracker.profile import Profile
from healthtracker.units import Display

COMPARATORS = ("<", "<=", ">", ">=", "=", "between")


@dataclass
class Action:
    """A checkable instruction. The grading job compares `metric` on `evaluate_on`."""

    action_text: str
    metric: str
    comparator: str
    target_value: float | None
    evaluate_on: date
    target_value_high: float | None = None
    outcome_metric: str | None = None  # "<daily_features column>@<lag days>", graded later

    def __post_init__(self) -> None:
        if self.comparator not in COMPARATORS:
            raise ValueError(f"bad comparator {self.comparator}")


@dataclass
class Margin:
    """One threshold condition of a rule, kept so the briefing can say how close it came (K1).

    `value` and `threshold` are in display units (`unit`). The rule fires on this condition when
    `value <fires> threshold`. A rule that didn't fire is a near miss when every unmet condition is
    within `near_frac x scale` of its threshold (ANALYSIS_BRIEFING.near_frac); `scale` is the
    condition's natural step: 1 for z-scores, the threshold itself for percentages and caps.
    """

    label: str
    value: float
    fires: str
    threshold: float
    unit: str = ""
    scale: float = 1.0

    def __post_init__(self) -> None:
        if self.fires not in ("<", "<=", ">", ">="):
            raise ValueError(f"bad margin comparator {self.fires}")
        self.value, self.threshold, self.scale = float(self.value), float(self.threshold), abs(float(self.scale)) or 1.0

    @property
    def met(self) -> bool:
        v, t = self.value, self.threshold
        return {"<": v < t, "<=": v <= t, ">": v > t, ">=": v >= t}[self.fires]

    @property
    def distance(self) -> float:
        """How far the value is from firing, in the threshold's own units (0 when met)."""
        return 0.0 if self.met else abs(self.value - self.threshold)

    def as_dict(self) -> dict:
        return {"label": self.label, "value": round(self.value, 3), "fires": self.fires,
                "threshold": round(self.threshold, 3), "unit": self.unit, "scale": round(self.scale, 3),
                "met": self.met, "distance": round(self.distance, 3)}


def near_miss(margins: list[dict], near_frac: float) -> bool:
    """A rule that didn't fire came close: some condition is unmet, and every unmet one is near."""
    unmet = [m for m in margins if not m["met"]]
    return bool(unmet) and all(m["distance"] <= near_frac * m["scale"] + 1e-9 for m in unmet)


@dataclass
class RuleResult:
    fired: bool
    severity: int | None = None  # 1 info, 2 caution, 3 important
    details: dict = field(default_factory=dict)
    actions: list[Action] = field(default_factory=list)
    status: str = "evaluated"  # evaluated | no_data | dormant | error
    margins: list[Margin] = field(default_factory=list)  # threshold conditions, for near misses (K1)


@dataclass
class RuleContext:
    """Everything a rule may look at for one day. Built from the DB by context.py,
    or by hand in tests."""

    date: date
    features: pd.DataFrame  # index: datetime.date, columns: daily_features
    params: dict[str, dict[str, float]]
    profile: Profile = field(default_factory=Profile)
    planned: list[dict] = field(default_factory=list)  # planned_session rows near date
    workouts: pd.DataFrame = field(default_factory=pd.DataFrame)  # v_workout rows, local `date`, `rpe_eff`
    hard_sets: pd.DataFrame = field(default_factory=pd.DataFrame)  # date, start_ts, muscle_group, set_credit, body_region
    lifted_recently: bool = False
    injuries: list[dict] = field(default_factory=list)  # with "checkins" and "restrictions" lists
    nutrient_targets: list[dict] = field(default_factory=list)
    nutrients_daily: pd.DataFrame = field(default_factory=pd.DataFrame)  # date, nutrient, amount (complete days)
    nutrient_coverage: dict[str, float] | None = None  # share of kcal from foods recording each nutrient
    lift_progress: pd.DataFrame = field(default_factory=pd.DataFrame)  # date, exercise_id, name, best_e1rm_kg
    experiments: list[dict] = field(default_factory=list)
    typical_wake_hour: float | None = None  # median local wake time, last 14 nights
    last_fired: dict[str, date] = field(default_factory=dict)  # rule_id -> last fired, past 14 days
    history_days: int = 0
    metric_status: dict[str, dict] = field(default_factory=dict)  # A2/A3 rows for the day, by metric
    components: dict[str, dict] = field(default_factory=dict)     # COMP_ switches (shadow until active)
    phase: str = "base"                                            # season phase (F1)
    body: dict[str, dict] = field(default_factory=dict)           # F2 per-area state (planning/prehab.py)

    def fired_within(self, rule_id: str, days: int) -> bool:
        last = self.last_fired.get(rule_id)
        return last is not None and (self.date - last).days < days

    @property
    def display(self) -> Display:
        return Display(self.profile.display_units)

    def row(self, d: date) -> dict[str, Any]:
        if self.features.empty or d not in self.features.index:
            return {}
        rec = self.features.loc[d].to_dict()
        return {k: (None if isinstance(v, float) and np.isnan(v) else v) for k, v in rec.items()}

    @property
    def today(self) -> dict[str, Any]:
        return self.row(self.date)

    @property
    def yesterday(self) -> dict[str, Any]:
        return self.row(self.date - timedelta(days=1))

    def window(self, start: date, end: date) -> pd.DataFrame:
        if self.features.empty:
            return self.features
        f = self.features
        return f[(f.index >= start) & (f.index <= end)].sort_index()

    def planned_on(self, d: date) -> list[dict]:
        return [p for p in self.planned if p["date"] == d and p["status"] != "skipped"]


RuleFn = Callable[[RuleContext, dict[str, float]], RuleResult]


@dataclass
class RuleSpec:
    rule_id: str
    fn: RuleFn
    outcome: str | None  # default outcome "<metric>@<lag>"


REGISTRY: dict[str, RuleSpec] = {}


def rule(rule_id: str, outcome: str | None = None) -> Callable[[RuleFn], RuleFn]:
    def deco(fn: RuleFn) -> RuleFn:
        REGISTRY[rule_id] = RuleSpec(rule_id, fn, outcome)
        return fn

    return deco
