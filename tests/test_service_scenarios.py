"""Service-oriented factory data, upgrade safety and replayable demo assets."""

import wave
from io import BytesIO

from fdg.core import dump
from fdg.seed import seed
from tests.support import client_for, fresh_app
from tests.test_voice_contract import DEMO, PROJECTS, body, ok, path


def test_upgrade_only_recognized_factory_identities_and_never_evidence():
    app = fresh_app()
    try:
        client_for(app)
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE tenants SET name='江城血液中心',industry='预约' WHERE id='jc'"
            )
            db.execute(
                "UPDATE tenants SET name='自定义服务团队',industry='预约' WHERE id='hl'"
            )
            db.execute(
                "UPDATE targets SET name='客服系统', config=? WHERE id='service'",
                (dump({"source": "local", "industry": "预约"}),),
            )
            db.execute("UPDATE targets SET name='专用接单平台' WHERE id='booking'")

            def records():
                return [
                    list(map(tuple, db.execute(f"SELECT * FROM {table}")))
                    for table in ("samples", "gold", "memberships", "users")
                ]

            before = records()
            for _ in range(2):
                seed(db, app.state.tmpdir.name, testing=True)
            assert records() == before
            assert tuple(
                db.execute("SELECT name,industry FROM tenants WHERE id='jc'").fetchone()
            ) == ("智能客服运营", "智能客服")
            assert tuple(
                db.execute("SELECT name,industry FROM tenants WHERE id='hl'").fetchone()
            ) == ("自定义服务团队", "预约")
            assert {
                tuple(x) for x in db.execute("SELECT tenant,name FROM targets")
            } == {("jc", "客服平台"), ("jc", "专用接单平台"), ("hl", "客服系统")}
    finally:
        app.state.tmpdir.cleanup()


def test_service_demo_speech_and_initial_rules_are_project_local():
    app = fresh_app()
    try:
        c = client_for(app)
        other = ok(c.post(PROJECTS, json=body()))
        demo = ok(c.post(DEMO, json={}))
        base = path(demo)
        assert demo["name"] == "智能客服 · 综合服务热线"
        assert demo["demo_kind"] == "service"
        assert ok(c.get(base + "/flows"))["items"] == []
        rules = ok(c.get(base + "/intents"))
        assert not rules["history"] and rules["revision"] == 0
        assert [r["intent"] for r in rules["rules"]][-2:] == ["费用咨询", "预约办理"]
        assert ok(c.get(path(other) + "/intents"))["rules"] != rules["rules"]
        rows = ok(c.get(base + "/calls"))["items"]
        assert len(rows) == 6 and all(row["audio_available"] for row in rows)
        assert {row["title"] for row in rows} == {
            "服务申请进度查询",
            "回访预约改期",
            "会员费用咨询",
            "退款未到账",
            "服务投诉转接",
            "故障工单进度查询",
        }
        assert [row["title"] for row in rows if "费用咨询" in row["intents"]] == [
            "会员费用咨询"
        ]
        for row in rows:
            with wave.open(
                BytesIO(c.get("/api/voice/calls/" + row["id"] + "/audio").content)
            ) as wav:
                assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (
                    1,
                    2,
                    16000,
                )
                assert wav.getnframes() == 16 * row["duration_ms"]
        revision = ok(
            c.post(
                PROJECTS + "/" + demo["project_id"] + "/contracts",
                json=body(
                    contract_no="EXAMPLE-REVISED",
                    name="智能客服二期",
                    operation="revise-service-demo",
                    previous=1,
                ),
            )
        )
        assert revision["version"] == 2 and revision["demo_kind"] == "service"
        assert ok(c.post(DEMO, json={})) == revision
        assert ok(c.get(base + "/calls"))["total"] == 6
        assert ok(c.get(path(revision) + "/calls"))["total"] == 0
    finally:
        app.state.tmpdir.cleanup()
