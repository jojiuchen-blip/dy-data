"""Clue round de-duplication and date filtering on real PostgreSQL."""

from test_dashboard_publication_clues import assert_clue_parity, prepare_clues
from test_dashboard_publication_sales_postgres import publication_postgres_session


def test_clue_projection_on_postgresql(publication_postgres_session):
    prepare_clues(publication_postgres_session)
    assert_clue_parity(publication_postgres_session)


def test_management_verification_across_stores_on_postgresql(publication_postgres_session):
    from test_dydata156_metrics import test_jurisdiction_credit_uses_both_endpoints_time_and_effective_events

    test_jurisdiction_credit_uses_both_endpoints_time_and_effective_events(publication_postgres_session)
