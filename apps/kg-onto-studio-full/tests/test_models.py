"""Calibrated relex decoding defaults (Refs #119/#149).

The values below are pinned from the measured Drammar + Baskerville grid on
the real relex checkpoint: entity 0.40 filters fragment endpoints that would
otherwise poison admitted edges, relation 0.35 matches the observed
0.4-0.76 score band for supported edges, and distance 2 recovers
cross-sentence narrative relations without the extra noise of 3.
"""

from __future__ import annotations

from kg_onto_studio_full import models


def test_relex_defaults_match_measured_calibration() -> None:
    options = models.RelexOptions()
    assert options.threshold == 0.40
    assert options.relation_threshold == 0.35
    assert options.adjacency_threshold is None  # follows the entity gate
    assert options.max_sentence_distance == 2
    assert options.enforce_schema_endpoints is True
