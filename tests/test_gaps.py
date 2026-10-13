"""Gap loop: missing keywords become questions; potential score decides hold vs weaker fit."""
from resumebot.engine import gaps


def test_potential_score_counts_askable_terms_as_covered():
    assert gaps.potential_score(matched=10, missing=10, askable=10) == 100
    assert gaps.potential_score(matched=12, missing=8, askable=4) == 86   # 30 + 70 * 16/20
    assert gaps.potential_score(matched=0, missing=0, askable=0) == 100


def test_known_terms_are_matched_against_profile_evidence():
    ev = gaps.ats.normalize("Microsoft Sentinel detections; vulnerability management program; NIST CSF")
    assert gaps.known("Vulnerability Management", ev)
    assert gaps.known("Sentinel", ev)
    assert not gaps.known("CyberArk", ev)


def test_declined_terms_are_remembered(monkeypatch):
    store = {}
    monkeypatch.setattr(gaps.db, "kv_get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(gaps.db, "kv_set", lambda k, v: store.__setitem__(k, v))
    assert not gaps.declined("Archer")
    store[gaps.KV_NO] = [gaps.norm("Archer")]
    assert gaps.declined("Archer")


def test_digest_text_runs():
    assert isinstance(gaps.digest_text(), str)
