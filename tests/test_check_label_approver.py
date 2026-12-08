"""Tests for the owner-attribution check on the `governance-approved` label.

The gap these lock down: the label itself is writable by automation, so the
gate must look at *who* set it, and whether it is still set.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from check_label_approver import main, resolve_approval  # noqa: E402

OWNER = "1StepMore"
LABEL = "governance-approved"


def _labeled(actor: str, label: str = LABEL) -> dict:
    return {"event": "labeled", "label": {"name": label}, "actor": {"login": actor}}


def _unlabeled(actor: str, label: str = LABEL) -> dict:
    return {"event": "unlabeled", "label": {"name": label}, "actor": {"login": actor}}


def test_owner_label_counts_as_approval():
    approved, reason = resolve_approval([_labeled(OWNER)], LABEL, OWNER)
    assert approved is True
    assert OWNER in reason


def test_automation_label_does_not_count():
    approved, reason = resolve_approval([_labeled("code-profile[bot]")], LABEL, OWNER)
    assert approved is False
    assert "not by" in reason


def test_removed_label_revokes_approval():
    approved, _ = resolve_approval([_labeled(OWNER), _unlabeled(OWNER)], LABEL, OWNER)
    assert approved is False


def test_re_added_by_bot_after_owner_removal_does_not_count():
    events = [_labeled(OWNER), _unlabeled(OWNER), _labeled("code-profile[bot]")]
    approved, reason = resolve_approval(events, LABEL, OWNER)
    assert approved is False
    assert "code-profile[bot]" in reason


def test_last_event_wins_even_if_earlier_bot_added_it():
    events = [_labeled("code-profile[bot]"), _unlabeled("code-profile[bot]"), _labeled(OWNER)]
    approved, _ = resolve_approval(events, LABEL, OWNER)
    assert approved is True


def test_no_events_is_not_approval():
    approved, reason = resolve_approval([], LABEL, OWNER)
    assert approved is False
    assert "no" in reason


def test_other_labels_are_ignored():
    events = [_labeled("code-profile[bot]", label="governance-reviewed")]
    approved, _ = resolve_approval(events, LABEL, OWNER)
    assert approved is False


def test_cli_writes_github_output_lines_for_owner(tmp_path: Path, capsys):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(json.dumps([_labeled(OWNER)]), encoding="utf-8")
    rc = main(["--repo", "o/r", "--pr", "1", "--owner", OWNER, "--timeline-json", str(timeline)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "approved=true" in out


def test_cli_treats_lookup_error_as_not_approved(tmp_path: Path, capsys):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(json.dumps([_labeled("code-profile[bot]")]), encoding="utf-8")
    rc = main(["--repo", "o/r", "--pr", "1", "--owner", OWNER, "--timeline-json", str(timeline)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "approved=false" in out
