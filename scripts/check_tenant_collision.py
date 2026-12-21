"""R-01. Force identical resource IDs in two tenants of a private test database."""

from collections import Counter
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.support import fresh_app, client_for  # noqa: E402
from tests.test_reviews import ROOT as API, plan, sheet, ok, invitation  # noqa: E402


def start(client, samples):
    counter = Counter()

    def local_id(prefix=""):
        counter[prefix] += 1
        return f"{prefix}_repeat_{counter[prefix]}"

    body = plan(
        samples=samples, experts=["expert1", "expert2", "expert3", "expert4", "expert5"]
    )
    d = ok(client.post(API + "/preview", json=body))
    req = {**body, "digest": d["digest"], "operation": "same_operation_both_tenants"}
    with patch("fdg.reviews.uid", side_effect=local_id):
        first = ok(client.post(API + "/campaigns", json=req))
        assert ok(client.post(API + "/campaigns", json=req)) == first
    record = ok(client.get(API + "/campaigns"))["items"][0]
    assert first["id"] == record["id"]
    return record


def audit_collision(app):
    left, right = (client_for(app, tenant=t) for t in ("jc", "hl"))
    a = start(left, ["MC-01", "LC-07", "MC-02"])
    b = start(right, ["MC-01"])
    assert a["id"] == b["id"]
    assert [a["required"], b["required"]] == [5, 2]
    rows = ok(left.get("/api/dashboard"))["portfolio"]
    assert {x["id"]: x["pending"] for x in rows} == {"jc": 5, "hl": 2}
    packets = [
        next(p for p in item["packets"] if p["expert"] == "expert1") for item in [a, b]
    ]
    assert packets[0]["id"] == packets[1]["id"]
    ja, hb = (client_for(app, "expert1", tenant=t) for t in ("jc", "hl"))
    assert all(len(ok(c.get(API + "/tasks"))["items"]) == 1 for c in [ja, hb])
    u, v = [invitation(item) for item in packets]
    assert u != v
    assert ja.get(v).status_code == hb.get(u).status_code == 404
    aq = ok(ja.post(u + "/claim"))
    bq = ok(hb.post(v + "/claim"))
    assert aq["questions"][0]["id"] == bq["questions"][0]["id"]
    ok(hb.put(v + "/draft", json=sheet(bq, "周二")))
    before = ok(hb.get(v))
    ok(ja.post(u + "/submit", json=sheet(aq)))
    assert ok(hb.get(v)) == before
    assert not ok(right.get(API + "/campaigns"))["items"][0]["received"]
    assert ok(left.get(API + "/campaigns"))["items"][0]["received"] == 1
    print(
        "R-01 通过　同样本号、批次号、题号、答卷号和操作号。待收 5 + 2，专家各见 1 份，提交后另一租户的草稿未变。"
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请不要关闭 Python 断言。")
    app = fresh_app()
    try:
        audit_collision(app)
    finally:
        app.state.tmpdir.cleanup()
