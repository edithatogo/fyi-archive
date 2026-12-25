"""Tests for unattended historical backfill dispatch planning."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).parents[1] / "scripts" / "plan_auto_backfill.py"
SPEC = importlib.util.spec_from_file_location("plan_auto_backfill", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Could not load plan_auto_backfill.py")
plan_auto_backfill = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plan_auto_backfill)


def test_plan_dispatches_starts_from_lower_bound() -> None:
    plan = plan_auto_backfill.plan_dispatches(
        id_from=1,
        id_to=100,
        batch_span=25,
        max_batches=3,
    )

    assert plan["batches"] == [
        {"id_from": "1", "id_to": "25", "label": "1-25"},
        {"id_from": "26", "id_to": "50", "label": "26-50"},
        {"id_from": "51", "id_to": "75", "label": "51-75"},
    ]
    assert plan["next_id"] == 76
    assert plan["complete"] is False


def test_plan_dispatches_continues_from_state() -> None:
    plan = plan_auto_backfill.plan_dispatches(
        id_from=1,
        id_to=100,
        batch_span=25,
        max_batches=2,
        state={"next_id": 76},
    )

    assert plan["batches"] == [{"id_from": "76", "id_to": "100", "label": "76-100"}]
    assert plan["next_id"] == 101
    assert plan["complete"] is True


def test_plan_dispatches_clamps_stale_state_to_lower_bound() -> None:
    plan = plan_auto_backfill.plan_dispatches(
        id_from=50,
        id_to=60,
        batch_span=10,
        max_batches=1,
        state={"next_id": 1},
    )

    assert plan["batches"] == [{"id_from": "50", "id_to": "59", "label": "50-59"}]
    assert plan["next_id"] == 60
    assert plan["complete"] is False


def test_plan_dispatches_noops_after_completion() -> None:
    plan = plan_auto_backfill.plan_dispatches(
        id_from=1,
        id_to=10,
        batch_span=5,
        max_batches=2,
        state={"next_id": 11},
    )

    assert plan["batches"] == []
    assert plan["next_id"] == 11
    assert plan["complete"] is True


def test_plan_dispatches_advances_past_pending_batches() -> None:
    plan = plan_auto_backfill.plan_dispatches(
        id_from=1,
        id_to=200,
        batch_span=25,
        max_batches=2,
        state={
            "next_id": 1,
            "batches": [
                {"id_from": "1", "id_to": "25", "label": "1-25", "status": "pending"},
                {"id_from": "26", "id_to": "50", "label": "26-50", "status": "merged"},
            ],
        },
    )

    assert plan["batches"] == [
        {"id_from": "51", "id_to": "75", "label": "51-75"},
        {"id_from": "76", "id_to": "100", "label": "76-100"},
    ]
    assert plan["blocked_by_pending"] is False
    assert plan["next_id"] == 101
    assert plan["complete"] is False


def test_plan_pending_requeues_only_pending_batches() -> None:
    plan = plan_auto_backfill.plan_pending_requeues(
        state={
            "next_id": 101,
            "batches": [
                {"id_from": "51", "id_to": "100", "label": "51-100", "status": "merged"},
                {"id_from": "101", "id_to": "150", "label": "101-150", "status": "pending"},
            ],
        },
        max_batches=1,
    )

    assert plan["batches"] == [
        {"id_from": "101", "id_to": "150", "label": "101-150", "status": "pending"}
    ]
    assert plan["requeue_only"] is True
    assert plan["blocked_by_pending"] is True


def test_plan_pending_requeues_is_complete_without_pending_batches() -> None:
    plan = plan_auto_backfill.plan_pending_requeues(state={"batches": []}, max_batches=1)

    assert plan["batches"] == []
    assert plan["complete"] is True
    assert plan["requeue_only"] is True


def test_no_dispatch_plan_distinguishes_closed_window_from_workers() -> None:
    state = {"next_id": 250001, "batches": []}
    day = plan_auto_backfill.no_dispatch_plan(state=state, id_from=1, id_to=250000, cap=0, active=0)
    assert day["dispatch_disposition"] == "window_closed"
    assert day["blocked_by_active_workers"] is False
    assert day["legacy_range_exhausted"] is True
    assert day["complete"] is False
    busy = plan_auto_backfill.no_dispatch_plan(
        state={"next_id": 2}, id_from=1, id_to=10, cap=2, active=2
    )
    assert busy["dispatch_disposition"] == "worker_capacity"
    assert busy["blocked_by_active_workers"] is True
    assert busy["legacy_range_exhausted"] is False


def test_no_dispatch_plan_rejects_inconsistent_capacity() -> None:
    with pytest.raises(ValueError, match="zero available slots"):
        plan_auto_backfill.no_dispatch_plan(
            state={"next_id": 1}, id_from=1, id_to=10, cap=1, active=0
        )
