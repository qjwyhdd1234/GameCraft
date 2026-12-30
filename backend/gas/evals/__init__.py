"""Repeatable Golden Eval harness and before/after benchmark comparator for GameCraft Agent Runtime."""

from .golden_benchmark import (
    GOLDEN_CASE_IDS,
    compare_reports,
    format_comparison_markdown,
    measure_aci_and_cache_profile,
    run_offline_golden_suite,
)
from .marathon_harness import (
    run_ten_turn_marathon,
    run_ten_turn_marathon_async,
)

__all__ = [
    "GOLDEN_CASE_IDS",
    "compare_reports",
    "format_comparison_markdown",
    "measure_aci_and_cache_profile",
    "run_offline_golden_suite",
    "run_ten_turn_marathon",
    "run_ten_turn_marathon_async",
]
