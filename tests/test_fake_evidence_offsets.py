"""A test fake still must preserve original matched byte coordinates."""

import pytest

from synirmos.extraction.fakes import CapitalizedMentionFake
from tests.test_extraction import operation_for, schema


@pytest.mark.parametrize(
    "body,quote",
    [
        ("Annabel met Ann", "Annabel met Ann"),
        ("Ann met Annabel", "Ann met Annabel"),
        ("é Annabel met Ann", "Annabel met Ann"),
        ("\ufeffAnnabel met Ann", "Annabel met Ann"),
        ("Annabel\r\nmet Ann", "Annabel\r\nmet Ann"),
        ("Annabel met Ann; Ann came later", "Annabel met Ann"),
    ],
)
def test_relation_uses_saved_match_coordinates_for_overlapping_names(body, quote):
    operation, capture = operation_for(text=body)
    result = CapitalizedMentionFake(schema()).propose(operation, run_id="test")
    evidence = result.relations[0].evidence[0]
    assert evidence.quote == quote
    evidence.verify(capture.data)
    first, second = result.entities[:2]
    assert evidence.span.start == first.evidence[0].span.start
    assert evidence.span.end == second.evidence[0].span.end
    assert result.status == "proposed"  # This is not semantic support/approval.
