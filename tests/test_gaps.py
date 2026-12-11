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


def test_ambiguous_answer_does_not_add_skill_or_close_question():
    from resumebot import db
    from resumebot.engine import review
    from resumebot.models import ReviewItem
    q = db.save(ReviewItem(kind="question", context=gaps.PREFIX+"sample tool", question="Have you used Sample Tool?"))
    for answer in ("only studied it", "yes", "yes, only studied the tool"):
        assert "Kept the question open" in review.resolve(q.id, "answer", answer)
        with db.session() as session:
            assert session.get(ReviewItem, q.id).status == "pending"
    assert "Added" in review.resolve(q.id, "answer", "yes, assisted with testing at Acme in 2022")


def test_study_only_answer_retains_its_level():
    from resumebot import db
    from resumebot.engine import review
    from resumebot.models import ReviewItem
    q = db.save(ReviewItem(kind="question", context=gaps.PREFIX+"widget cad", question="Used Widget CAD?"))
    assert "study only" in review.resolve(q.id,"answer","studied, 2024 course project")
    from resumebot.profile import master
    assert "widget cad (study only)" in master.all_skills() and "widget cad" not in master.all_skills()
