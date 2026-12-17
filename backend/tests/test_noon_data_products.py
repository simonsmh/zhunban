"""Noon verification runs outside the app, and cannot create a workspace or trigger pulls."""
from datetime import datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import json
from unittest.mock import Mock

import pytest

SPEC = spec_from_file_location("noon_data_products", Path(__file__).parents[2] / "tools/noon_data_products.py")
noon = module_from_spec(SPEC)
SPEC.loader.exec_module(noon)
NOW = datetime(2026, 12, 17, 12, tzinfo=noon.SH)
DAY = NOW.date().isoformat()
CLOSE = (NOW - timedelta(days=1)).date().isoformat()
SHA, PRICES = "a" * 64, "b" * 64


def fixture():
    return {
        "health": {"status": "ok", "market_cache": "ready", "timestamp": NOW.isoformat(), "data_feeds": {"market_breadth": {}}},
        "market": {"trade_date": DAY, "entry_status": "closed", "private_account": False,
                   "risk": {"total_pos_cap": 0, "single_pos_cap": 0}, "breadth_summary": {"status": "stale"}},
        "etf": {"date": DAY, "previous_date": CLOSE, "slot": "11:29", "items": [{"thscode": "ignored"}], "covered": 1, "stale": False},
        "annual": {"report": {"as_of": CLOSE, "hash": SHA}, "expected_date": CLOSE, "error": None},
        "lab": {"study": {"through": CLOSE, "data_hash": SHA, "prices_hash": PRICES}, "error": None},
    }


def test_exact_public_routes_with_no_private_or_live_claims():
    data = fixture()
    hit = []
    def get(path):
        hit.append(path)
        name = next(key for key, value in noon.PUBLIC.items() if value == path)
        return data[name]
    pre = noon.once(NOW, read=get)
    assert set(hit) == set(noon.PUBLIC.values()) and len(hit) == 5
    assert pre["result"] == "noon_checks_passed" and pre["pairing"] == "same_cutoff"
    assert pre["market"]["caps"] == [0, 0]
    assert "ignored" not in json.dumps(pre)
    assert noon.once(NOW + timedelta(seconds=2), read=get, baseline=pre)["checks"]["same_pin_as_pre_release"] is True


def test_older_paired_edition_needs_its_prefix_not_the_new_full_hash():
    data = fixture()
    data["lab"]["study"].update(through="2026-12-14", data_hash="c" * 64)
    result = noon.grade(NOW, data, {})
    assert result["pairing"] == "older_pair_prefix_not_public"
    assert "same_cutoff_same_data_hash" not in result["checks"]
    assert result["pinned"]["lab_hash"] != result["pinned"]["annual_hash"]


def test_lunch_rejects_out_of_window_and_reveals_open_or_private_drift():
    read = Mock()
    with pytest.raises(ValueError):
        noon.once(NOW.replace(hour=10), read=read)
    with pytest.raises(ValueError):
        noon.once(NOW + timedelta(days=2), read=read)
    read.assert_not_called()
    data = fixture()
    data["market"].update(entry_status="open", account="must not leak")
    data["market"]["breadth_summary"]["status"] = "fresh"
    summary = noon.grade(NOW, data, {})
    assert summary["result"] == "noon_checks_incomplete"
    assert not summary["checks"]["lunch_entries_closed"]
    assert not summary["checks"]["no_account_fields"]
    assert not summary["checks"]["breadth_not_live_at_lunch"]
    assert "must not leak" not in json.dumps(summary)


def test_same_date_different_hash_or_unpaired_through_can_never_confirm_upgrade():
    before = noon.grade(NOW, fixture(), {})
    data = fixture()
    data["lab"]["study"]["data_hash"] = "c" * 64
    after = noon.grade(NOW + timedelta(seconds=2), data, {}, baseline=before)
    assert after["result"] == "noon_checks_incomplete"
    assert after["checks"]["same_pin_as_pre_release"] is False
    assert after["checks"]["same_cutoff_same_data_hash"] is False
    data["lab"]["study"]["through"] = "2026-12-14"
    assert noon.grade(NOW + timedelta(seconds=2), data, {}, baseline=before)["checks"]["same_pin_as_pre_release"] is None


def test_public_read_rejects_other_routes_before_opening(monkeypatch):
    open_public = Mock()
    monkeypatch.setattr(noon, "build_opener", open_public)
    with pytest.raises(ValueError, match="approved public route"):
        noon.read_public("/api/watchlist")
    open_public.assert_not_called()


def test_malformed_edition_or_private_snapshot_does_not_count_as_verified():
    data = fixture()
    data["annual"]["report"]["as_of"] = 3
    data["market"]["breadth_summary"] = "unexpected shape"
    data["health"]["data_feeds"] = None
    out = noon.grade(NOW, data, {"example": "fixture"})
    assert out["result"] == "noon_checks_incomplete" and not out["checks"]["pinned_identities_present"]
    data["market"]["auction_valid_count"] = 1
    assert not noon.anonymous_market(data["market"])


def test_public_http_never_sends_account_credentials_or_follows_a_redirect(monkeypatch):
    from unittest.mock import MagicMock
    response = MagicMock(status=200, headers={"Content-Type": "application/json"})
    response.__enter__.return_value = response
    response.read.return_value = b'{"status":"ok"}'
    dispatch = Mock(return_value=response)
    handler = Mock(open=dispatch)
    client = Mock(return_value=handler)
    monkeypatch.setattr(noon, "build_opener", client)
    assert noon.read_public(noon.PUBLIC["health"]) == {"status": "ok"}
    get = dispatch.call_args.args[0]
    assert get.get_method() == "GET" and get.full_url == noon.HOST + "/api/health"
    assert get.get_header("Cookie") is None and get.get_header("Authorization") is None
    assert client.call_args.args[0].redirect_request() is None
    response.headers["Set-Cookie"] = "fixture"
    with pytest.raises(ValueError, match="anonymous"):
        noon.read_public(noon.PUBLIC["health"])

@pytest.mark.parametrize("patch", [
    {"stale": True}, {"covered": 0}, {"date": CLOSE}, {"slot": "11:20"}, {"slot": "12:15"},
    {"covered": True}, {"stale": None},
])
def test_static_etf_catalog_never_proves_a_valid_lunch_snapshot(patch):
    data = fixture()
    data["etf"].update(patch)
    result = noon.grade(NOW, data, {})
    assert result["checks"]["etf_catalog_available"] is True
    assert result["checks"]["etf_last_morning_snapshot"] is False
    assert result["result"] == "noon_checks_incomplete"


@pytest.mark.parametrize("stamp", [
    NOW.replace(hour=9).isoformat(), (NOW + timedelta(seconds=1)).isoformat(),
    NOW.replace(tzinfo=None).isoformat(), DAY + " nonsense", DAY,
])
def test_health_clock_requires_aware_response_time_close_to_the_actual_sample(stamp):
    data = fixture()
    data["health"]["timestamp"] = stamp
    assert noon.grade(NOW, data, {})["checks"]["health_current_for_this_sample"] is False


def test_health_response_during_requests_uses_real_completion_time_not_start():
    data = fixture()
    data["health"]["timestamp"] = (NOW + timedelta(seconds=3)).isoformat()
    report = noon.grade(NOW, data, {}, finished=NOW + timedelta(seconds=7))
    assert report["checks"]["health_current_for_this_sample"] is True


@pytest.mark.parametrize("baseline_at", [
    NOW - timedelta(days=1), NOW.replace(hour=10), NOW, NOW + timedelta(seconds=2),
])
def test_compare_requires_an_earlier_same_day_real_lunch_summary(baseline_at):
    baseline = noon.grade(NOW, fixture(), {})
    baseline["checked_at"] = baseline_at.isoformat()
    result = noon.grade(NOW, fixture(), {}, baseline=baseline)
    assert result["checks"]["same_pin_as_pre_release"] is None
    assert result["result"] == "noon_checks_incomplete"


def test_unavailable_breadth_and_unexpected_older_lab_error_not_counted_as_evidence():
    data = fixture()
    data["market"]["breadth_summary"] = None
    data["lab"]["study"]["through"] = "2026-12-14"
    data["lab"]["error"] = "联动不可用"
    result = noon.grade(NOW, data, {})
    assert result["market"]["breadth_status"] == "unknown"
    assert result["checks"]["breadth_not_live_at_lunch"] is None
    assert result["checks"]["lab_ready"] is False
    assert result["result"] == "noon_checks_incomplete"

def test_old_report_matching_its_own_old_archive_is_not_current_research():
    data = fixture()
    older = (NOW - timedelta(days=2)).date().isoformat()
    data["annual"]["report"]["as_of"] = data["annual"]["expected_date"] = older
    data["lab"]["study"]["through"] = older
    result = noon.grade(NOW, data, {})
    assert result["checks"]["annual_matches_its_archive"]
    assert not result["checks"]["annual_matches_last_closed_session"]
    assert result["result"] == "noon_checks_incomplete"
    data["etf"]["stale"] = True
    assert noon.grade(NOW, data, {})["checks"]["annual_matches_last_closed_session"] is None


def test_future_reports_or_previous_sessions_are_never_qualified_as_closed():
    data = fixture()
    future = (NOW + timedelta(days=1)).date().isoformat()
    data["annual"]["report"]["as_of"] = data["annual"]["expected_date"] = future
    data["lab"]["study"]["through"] = future
    assert not noon.grade(NOW, data, {})["checks"]["pinned_identities_present"]
    data["etf"]["previous_date"] = future
    assert noon.grade(NOW, data, {})["checks"]["annual_matches_last_closed_session"] is None


def test_sample_longer_than_its_outer_budget_is_not_verified():
    data = fixture()
    end = NOW + timedelta(seconds=56)
    assert not noon.grade(NOW, data, {}, finished=end)["checks"]["observed_lunch_window"]
