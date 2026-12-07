from dataclasses import replace

import pytest

from scripts.ops.post_reviewed_november_bills import (
    BatchReviewError, ReviewedSource, batch_source_digest, select_batch_sources,
    validate_captured_sources,
)


def source(source_id, store_id, amount, *, direction=1, source_type=1):
    return ReviewedSource(source_type, source_id, store_id, "2026-11", direction,
                          "order", 10000, amount, "version", "0.100000")


def test_exact_batch_omits_existing_and_zero_net_slots():
    reviewed = source("new-fee", "new-store", 1000)
    rows = (
        reviewed, source("prior-fee", "prior-store", 1000),
        source("refunded", "zero-net", 750), source("refund", "zero-net", -750, source_type=2),
    )
    assert select_batch_sources(rows, {"prior-store"}) == (reviewed,)


def test_batch_rejects_duplicate_source_even_across_stores():
    fee = source("same", "store-a", 1000)
    with pytest.raises(BatchReviewError, match="duplicate"):
        select_batch_sources((fee, replace(fee, store_id="store-b")), set())


def test_same_total_cannot_hide_changed_store_or_source():
    first = source("promotion", "store-a", 1000)
    second = source("management", "store-b", 1000, direction=2)
    assert batch_source_digest((first, second)) == batch_source_digest((second, first))
    assert batch_source_digest((first, second)) != batch_source_digest((replace(first, store_id="store-c"), second))
    with pytest.raises(BatchReviewError, match="source drift"):
        validate_captured_sources((first, second), (replace(first, source_id="different-fee"), second))
