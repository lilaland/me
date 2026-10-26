from vinyl.provenance import Provenance, display_marker, may_sync_out


def test_only_matched_data_leaves_the_app():
    assert may_sync_out(Provenance.MATCHED)
    for p in (Provenance.OBSERVED, Provenance.EXTERNAL, Provenance.USER, Provenance.INFERRED):
        assert not may_sync_out(p), p


def test_markers():
    assert display_marker(Provenance.EXTERNAL) == "unverified"
    assert display_marker(Provenance.USER) == "unverified"
    assert display_marker(Provenance.INFERRED) == "inferred"
    assert display_marker(Provenance.MATCHED) is None
    assert display_marker(Provenance.OBSERVED) is None


def test_values_are_the_database_strings():
    assert Provenance.OBSERVED == "observed"
    assert {p.value for p in Provenance} == {"observed", "matched", "external", "user", "inferred"}
