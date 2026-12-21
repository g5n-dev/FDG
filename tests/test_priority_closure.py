"""End-to-end score provenance from imported conversations to independent reviews."""

from uuid import uuid4

import pytest

from tests.support import client_for, fresh_app
from tests.test_capabilities import ROOT as CAP
from tests.test_capabilities import commit, preview, request_body
from tests.test_review_extra import long_sample
from tests.test_reviews import ROOT, ok, plan, publish


@pytest.fixture()
def fde():
    app = fresh_app()
    try:
        with client_for(app) as client:
            yield client
    finally:
        app.state.tmpdir.cleanup()


def source(**scores):
    record = long_sample()
    del record["score"], record["uncertainty"]
    record.update(scores)
    return dict(request_body(record), format="dialogue")


@pytest.mark.parametrize(
    "values,missing",
    [
        ({"uncertainty": 0.91}, ["score"]),
        ({"score": 97}, ["uncertainty"]),
        ({}, ["score", "uncertainty"]),
        ({"score": None, "uncertainty": None}, ["score", "uncertainty"]),
    ],
)
def test_missing_dialogue_scores_require_evidence_before_dispatch(fde, values, missing):
    sid = commit(fde, source(**values))["first_sample"]
    path = ROOT + "/samples/" + sid
    row = ok(fde.get(path))
    assert row["score"] == values.get("score")
    assert row["uncertainty"] == values.get("uncertainty")
    assert row["blocked"] == missing and row["count"] == 0
    body = plan(samples=[sid], threshold=0)
    assert fde.post(ROOT + "/preview", json=body).status_code == 422
    forged = dict(body, digest="0" * 64, operation=str(uuid4()))
    assert fde.post(ROOT + "/campaigns", json=forged).status_code == 422
    assert not ok(fde.get(ROOT + "/campaigns"))["items"]

    patch = {key: {"score": 80, "uncertainty": 0.599}[key] for key in missing}
    fix = dict(patch, revision=row["revision"], reason="核对本次复核业务记录")
    selection = {"corrections": {sid: fix}}
    corrected = ok(fde.post(path + "/check-score", json={"selection": selection}))
    assert not corrected["blocked"]
    campaign = publish(fde, samples=[sid], selection=selection)
    assert campaign["required"] == (2 if values.get("uncertainty") == 0.91 else 1)
    assert campaign["items"][0]["selection"]["correction"]["reason"] == fix["reason"]
    assert ok(fde.get(path))["blocked"] == missing


@pytest.mark.parametrize(
    "score,uncertainty,threshold,required",
    [(79.99, 0.9, 80, 0), (80, 0.599, 80, 1), (80, 0.6, 80, 2), (0, 0, 0, 1)],
)
def test_explicit_dialogue_priority_boundaries(
    fde, score, uncertainty, threshold, required
):
    sid = commit(fde, source(score=score, uncertainty=uncertainty))["first_sample"]
    row = ok(fde.get(ROOT + "/samples/" + sid))
    assert not row["blocked"]
    assert (row["score"], row["uncertainty"]) == (score, uncertainty)
    if required:
        assert publish(fde, samples=[sid], threshold=threshold)["required"] == required
    else:
        assert fde.post(ROOT + "/preview", json=plan(samples=[sid])).status_code == 422


def test_missing_priority_is_not_interchangeable_with_explicit_thresholds(fde):
    absent = source(score=80)
    actual = source(score=80, uncertainty=0.6)
    fingerprint = preview(fde, absent)["preview_digest"]
    stale = dict(actual, preview_digest=fingerprint, confirmed_mapping=True)
    assert fde.post(CAP + "/imports/commit", json=stale).status_code == 409
    first = commit(fde, absent)
    assert commit(fde, absent)["duplicate"]
    assert commit(fde, actual)["first_sample"] != first["first_sample"]


def test_unscored_dialogue_in_agent_review_is_marked_unknown(fde):
    sid = commit(fde, source())["first_sample"]
    proposal = {
        "tool": "surface.propose",
        "arguments": {"sample_id": sid, "fields": ["/sample/score"]},
        "operation_id": str(uuid4()),
    }
    card = ok(fde.post("/api/agent/invoke", json=proposal))
    view = ok(fde.get("/api/surfaces/" + card["id"]))["message"]["createSurface"]
    assert view["dataModel"]["sample"]["score"] == "优先分 · 待补录"
