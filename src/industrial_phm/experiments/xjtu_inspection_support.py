"""Shared XJTU inspection vocabulary and helpers."""

from __future__ import annotations

from collections.abc import Mapping

from industrial_phm.experiments.config import ExperimentParameter

SCORE_SEMANTICS = "higher-is-more-anomalous"
AVAILABLE_CAPABILITIES = (
    "anomaly-scoring",
    "descriptive-score-trajectory-evaluation",
)
UNSUPPORTED_CAPABILITIES = (
    "thresholded-state-detection",
    "health-assessment",
    "fault-diagnostics",
    "prognostics-rul",
)


def format_parameters(parameters: Mapping[str, ExperimentParameter]) -> str:
    """Render a deterministic parameter summary for inspection facts."""
    return ", ".join(f"{name}={value!r}" for name, value in sorted(parameters.items()))
