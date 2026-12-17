"""Plan content digest.

The digest binds a user's approval to the exact plan they reviewed. It must be
recomputable from the plan alone: execution and validation recompute it and
compare, so editing any step after approval invalidates that approval.

Design constraints:
  * Volatile timestamps are excluded, so regenerating the same plan on the
    same host keeps the same digest.
  * `plan_digest` itself is excluded, otherwise recomputing a loaded plan
    would include the stored digest and never match.
  * The digest is computed over a canonical YAML dump, so it is stable across
    PyYAML and the built-in restricted parser.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict

from . import simplyaml

VOLATILE_FIELDS = frozenset({
    "generated_at",
    "persisted_at",
    "inventory_generated_at",
    "bound_at",
    "approved_at",
    "updated_at",
    "created_at",
    "plan_digest",
})


def compute_plan_digest(plan: Dict[str, Any]) -> str:
    """Return the canonical sha256 prefix for a plan's approved content."""
    normalized = _strip_volatile(plan)
    text = simplyaml.dump(normalized)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def verify_plan_digest(plan: Dict[str, Any]) -> bool:
    """True when the plan's stored digest matches its actual content.

    A plan with no digest is not verified (False); callers treat that as stale.
    """
    stored = plan.get("plan_digest")
    if not stored:
        return False
    return compute_plan_digest(plan) == stored


def _strip_volatile(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_volatile(item)
                for key, item in value.items() if key not in VOLATILE_FIELDS}
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value
