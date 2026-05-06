"""Prometheus collectors for the autoscaler.

All metric names are prefixed ``ci_fleet_autoscaler_*`` per the
Phase 7 namespacing rule. Constructed against a private registry so
tests can hold one instance per app and the production app holds
its own registry per ``create_app`` call.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge


class AutoscalerMetrics:
    def __init__(self, registry: CollectorRegistry) -> None:
        self.decisions = Counter(
            "ci_fleet_autoscaler_decisions_total",
            "Decisions made by the autoscaler loop, by action and reason.",
            ["action", "reason"],
            registry=registry,
        )
        self.runner_creations = Counter(
            "ci_fleet_autoscaler_runner_creations_total",
            "Scale-up subprocess outcomes, by result.",
            ["result"],
            registry=registry,
        )
        self.runner_deletions = Counter(
            "ci_fleet_autoscaler_runner_deletions_total",
            "Scale-down subprocess outcomes, by result.",
            ["result"],
            registry=registry,
        )
        self.current_light_count = Gauge(
            "ci_fleet_autoscaler_current_light_count",
            "Number of light runners observed in the latest poll.",
            registry=registry,
        )
        self.target_light_count = Gauge(
            "ci_fleet_autoscaler_target_light_count",
            "What the autoscaler thinks the light runner count should be after the next action.",
            registry=registry,
        )
        self.idle_light_count = Gauge(
            "ci_fleet_autoscaler_idle_light_count",
            "Number of online + non-busy light runners in the latest poll.",
            registry=registry,
        )
        self.busy_light_count = Gauge(
            "ci_fleet_autoscaler_busy_light_count",
            "Number of busy light runners in the latest poll.",
            registry=registry,
        )
        self.last_scale_event = Gauge(
            "ci_fleet_autoscaler_last_scale_event_timestamp_seconds",
            "Unix timestamp of the most recent successful scale event (any direction).",
            registry=registry,
        )
        self.in_flight = Gauge(
            "ci_fleet_autoscaler_in_flight_operation",
            "1 while a scale-up or scale-down subprocess is running, 0 otherwise.",
            registry=registry,
        )
