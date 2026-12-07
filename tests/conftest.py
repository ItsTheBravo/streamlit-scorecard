from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer
import journey_plan
import sql_source


@pytest.fixture(autouse=True)
def _no_live_sql(monkeypatch, tmp_path):
    """Unit tests never reach Field System SQL or the on-disk extract cache; tests mock the loaders they need."""
    def unavailable(sql, config):
        raise sql_source.SqlSourceError("Field System SQL is disabled in unit tests.")

    monkeypatch.setattr(sql_source, "_query_frame", unavailable)
    monkeypatch.setattr(sql_source, "EXTRACT_CACHE_DIR", tmp_path / "sql-extract-cache")
    sql_source.clear_cache()
    monkeypatch.setattr(data_layer, "_BRANDD_INPUTS", {})
    monkeypatch.setattr(data_layer, "_LEGACY_CARRY", {})
    yield
    sql_source.clear_cache()


REAL_CARRY_FORWARD_CONTEXT = data_layer._carry_forward_context
REAL_STORE_UNIVERSE = data_layer._store_universe
REAL_STORE_UNIVERSE_DIAGNOSTICS = data_layer._store_universe_diagnostics
REAL_COVERAGE_UNIVERSE = data_layer._coverage_universe
REAL_TDR_STORES = data_layer._tdr_stores
REAL_INCOMPLETE_AUDITS_WITHOUT_CARRY = data_layer._incomplete_audits_without_carry


@pytest.fixture(autouse=True)
def _no_legacy_carry_forward(monkeypatch):
    """Model-query fakes do not serve the legacy carry-forward queries; tests of it use ``real_carry_forward``.
    Last PFS audit dates are off too (no 4-week window on carried results) unless a test stubs them, and weeks read
    without the carry-forward skip the incomplete-audit check unless a test uses ``real_incomplete_audits``."""
    monkeypatch.setattr(data_layer, "_carry_forward_context", lambda **_: (None, []))
    monkeypatch.setattr(data_layer, "_legacy_carry_dates", lambda **_: None)
    monkeypatch.setattr(data_layer, "_coverage_universe", lambda config, channel_name: None)
    monkeypatch.setattr(data_layer, "_tdr_stores", lambda config, diagnostics, metric: None)
    monkeypatch.setattr(data_layer, "_incomplete_audits_without_carry", lambda **_: (data_layer._IncompleteAudits(), []))


@pytest.fixture
def real_carry_forward(monkeypatch):
    monkeypatch.setattr(data_layer, "_carry_forward_context", REAL_CARRY_FORWARD_CONTEXT)


@pytest.fixture
def real_incomplete_audits(monkeypatch):
    monkeypatch.setattr(data_layer, "_incomplete_audits_without_carry", REAL_INCOMPLETE_AUDITS_WITHOUT_CARRY)


@pytest.fixture
def real_coverage_universe(monkeypatch):
    monkeypatch.setattr(data_layer, "_coverage_universe", REAL_COVERAGE_UNIVERSE)


@pytest.fixture
def real_tdr_stores(monkeypatch):
    monkeypatch.setattr(data_layer, "_tdr_stores", REAL_TDR_STORES)


@pytest.fixture(autouse=True)
def _no_store_universe(monkeypatch, tmp_path):
    """Tests never read the local journey plan; tests of the fixed store universe use ``real_store_universe``."""
    monkeypatch.setattr(journey_plan, "JOURNEY_PLAN_DIR", tmp_path / "journey-plans")
    monkeypatch.delenv(journey_plan.JOURNEY_PLAN_ENV, raising=False)
    monkeypatch.setattr(data_layer, "_store_universe", lambda config, channel_name: None)
    monkeypatch.setattr(data_layer, "_store_universe_diagnostics", lambda config, channel_name: [])


@pytest.fixture
def real_store_universe(monkeypatch):
    monkeypatch.setattr(data_layer, "_store_universe", REAL_STORE_UNIVERSE)
    monkeypatch.setattr(data_layer, "_store_universe_diagnostics", REAL_STORE_UNIVERSE_DIAGNOSTICS)


# The clean copy has no client assets, reference data or real dataset IDs. Tests that need them are listed in
# needs_private_inputs.txt and skipped here; in the original project all of them run and pass.
collect_ignore = ["test_scorecard_assets.py"]
_NEEDS_PRIVATE = set(
    line.strip()
    for line in (Path(__file__).with_name("needs_private_inputs.txt")).read_text(encoding="utf-8").splitlines()
    if line.strip()
)


def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="needs private client assets, reference data or real dataset IDs (not in this copy)")
    for item in items:
        if item.nodeid in _NEEDS_PRIVATE:
            item.add_marker(skip)
