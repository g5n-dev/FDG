"""临时库核对 LC-07 跨版本补证、汇总权限、回执与重启。无外部服务。"""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fdg.core import dump, load  # noqa: E402
from fdg.main import create_app  # noqa: E402
from tests.support import client_for  # noqa: E402
from tests.test_dashboard_review_closure import work  # noqa: E402
from tests.test_review_evidence_closure import (  # noqa: E402
    decision,
    detail,
    item,
    reconcile,
)
from tests.test_reviews import ROOT, invitation, ok, publish, sheet  # noqa: E402
from tests.test_summary_role import REDUCE, RESTORE, SCOPE, TOTALS  # noqa: E402


def collect(app, campaign):
    receipts = []
    for packet in campaign["packets"]:
        with client_for(app, packet["expert"]) as expert:
            path = invitation(packet)
            doc = ok(expert.post(path + "/claim"))
            question = doc["questions"][0]
            assert max(m["turn"] for m in question["messages"]) == 91
            body = sheet(doc, "滨江店")
            answer = body["answers"][item(campaign)]
            answer["reason"] = "第三轮指定滨江店上午九点，第九十一轮仅改周次。"
            source = next(m for m in question["messages"] if m["turn"] == 3)
            start = source["text"].index("滨江店")
            answer["anchors"].append(
                dict(key=source["key"], quote="滨江店", start=start, end=start + 3)
            )
            result = ok(expert.post(path + "/submit", json=body))
            assert result["status"] == "submitted" and result["receipt"]
            assert ok(expert.post(path + "/submit", json=body)) == result
            receipts.append(result["receipt"])
    return receipts


def trace(path):
    if path.exists():
        raise ValueError("仅允许在全新的临时库运行。")
    app = create_app(path, testing=True)
    out = {"sample": "LC-07", "tenant": "jc", "scope": "合成 126 轮，独立临时库"}
    with client_for(app) as manager:
        old = publish(manager, samples=["LC-07"])
        receipts = collect(app, old)
        assert detail(manager, old)["state"] == "needs_evidence"
        out["partial"] = work(manager)
        assert out["partial"]["missing_evidence"] == 1
    # Materialize the previous schema on this newly seeded fixture only.
    # The old, sealed campaign and receipts have to survive initialization.
    with app.state.connect(write=True) as db:
        assert db.execute("SELECT count(*) FROM rev_evidence_links").fetchone()[0] == 0
        db.execute("DROP TABLE rev_evidence_links")
    app = create_app(path, testing=True)
    with client_for(app) as manager:
        assert work(manager) == out["partial"]
        with app.state.connect() as db:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            saved = {
                r[0]
                for r in db.execute(
                    "SELECT receipt FROM rev_packets WHERE tenant='jc' AND campaign=?",
                    (old["id"],),
                )
            }
            assert saved == set(receipts)
            out["upgraded_sealed_receipts"] = len(saved)
        with app.state.connect(write=True) as db:
            raw = load(
                db.execute(
                    "SELECT chat FROM samples WHERE tenant='jc' AND id='LC-07'"
                ).fetchone()[0]
            )
            known = {m["turn"]: m for m in raw}
            full = [
                known.get(
                    i,
                    dict(
                        role="user" if i % 2 else "assistant",
                        turn=i,
                        text=f"合成核对第{i}轮，原门店与时间保留。",
                    ),
                )
                for i in range(1, 127)
            ]
            db.execute(
                """UPDATE samples SET revision=revision+1,chat=?,meta=json_set(meta,'$.complete',json('true'))
                          WHERE tenant='jc' AND id='LC-07'""",
                (dump(full),),
            )
        new = publish(
            manager,
            samples=["LC-07"],
            evidence_for=item(old),
            experts=["expert3", "expert4"],
        )
        receipts.extend(collect(app, new))
        assert len(set(receipts)) == 4
        out["unique_receipts"] = len(set(receipts))
        assert "evidence" not in detail(manager, old)
        out["before_owner"] = work(manager)
        with client_for(app, "owner") as owner:
            assert ok(owner.post(decision(new), json={"action": "freeze"})) == {
                "state": "frozen"
            }
        proof = detail(manager, old)["evidence"]
        assert not proof["confirmed"] and proof["item"] == item(new)
        out["eligible"] = proof
        target = reconcile(old)
        body = {"successor": item(new)}
        with client_for(app, "admin") as admin:
            ok(admin.post(SCOPE, json=REDUCE))
            assert manager.post(target, json=body).status_code == 401
            out["old_session_after_reduction"] = 401
            with client_for(app) as limited:
                out["summary"] = ok(limited.get(TOTALS))
                assert out["summary"] == dict(
                    campaigns=2, submitted=4, pending=0, conflicts=0
                )
                assert limited.get(ROOT + "/campaigns").status_code == 403
                assert limited.post(target, json=body).status_code == 403
                out["summary_cannot_reconcile"] = 403
                ok(admin.post(SCOPE, json=RESTORE))
                assert limited.get(TOTALS).status_code == 401
    with client_for(app) as resumed:
        result = ok(resumed.post(target, json=body))
        assert result["confirmed"]
    app = create_app(path, testing=True)
    with client_for(app) as resumed:
        assert ok(resumed.post(target, json=body)) == result
        out["restarted"] = work(resumed)
        assert out["restarted"]["focus"] is None
        with app.state.connect(write=True) as db:
            out["audits"] = db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reconcile'"
            ).fetchone()[0]
            assert out["audits"] == 1
            out["persisted"] = [
                dict(r)
                for r in db.execute("""SELECT revision,state,required,gold_id IS NOT NULL AS has_gold
                FROM rev_items WHERE tenant='jc' AND sample='LC-07' ORDER BY revision""")
            ]
            assert [(r["state"], r["has_gold"]) for r in out["persisted"]] == [
                ("needs_evidence", 0),
                ("frozen", 1),
            ]
            db.execute("""UPDATE samples SET revision=revision+1,meta=json_set(meta,'$.complete',json('false'))
                          WHERE tenant='jc' AND id='LC-07'""")
        out["withdrawn"] = work(resumed)
        assert (
            out["withdrawn"]["focus"] == old["id"]
            and out["withdrawn"]["missing_evidence"] == 1
        )
        assert resumed.post(target, json=body).status_code == 409
    return dict(out, status="verified")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请启用断言执行。")
    with TemporaryDirectory() as tmp:
        print(
            json.dumps(
                trace(Path(tmp) / "review.sqlite3"), ensure_ascii=False, indent=2
            )
        )
