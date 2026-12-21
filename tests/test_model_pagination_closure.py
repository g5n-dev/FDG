"""Read a moving quota ledger by tenant-bound reservation, never mutable position."""

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_model_recovery_closure import API
from tests.test_optimization import ok


def hold(c, i):
    q = dict(model_id="local-rules", samples=1, operation_id=f"hold-{i}")
    return ok(c.post(API + "/reserve", json=q))["reservation"]


def ids(data):
    return [r["id"] for r in data["ledger"]]


@pytest.mark.parametrize("only_open", [True, False])
def test_model_ledger_cursor_survives_mutation_restart_and_tenant_change(
    tmp_path, only_open
):
    path = tmp_path / "ledger.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as c:
        initial = [hold(c, i) for i in range(123)][::-1]
        first = ok(c.get(API, params={"open_only": only_open}))
        assert ids(first) == initial[:60] and first["has_more"]
        top = hold(c, 200)
        for rid in [initial[4], initial[59], initial[69]]:
            ok(c.post(API + "/settle", json=dict(reservation=rid, actual=1)))
    resumed = create_app(path, testing=True)
    with client_for(resumed, "admin") as admin:

        def read(before=None, *, after=None):
            bound = dict(after=after) if after is not None else dict(before=before)
            return ok(admin.get(API, params=dict(open_only=only_open, **bound)))

        second = read(initial[59])
        tail = [rid for rid in initial[60:] if not only_open or rid != initial[69]]
        assert ids(second) == tail[:60]
        assert first["next_before"] == initial[59]
        third = read(second["next_before"])
        assert ids(third) == tail[60:]
        assert not third["has_more"] and third["next_before"] is None
        assert third["previous_after"] == tail[60]
        assert ids(read(after=third["previous_after"])) == ids(second)
        if only_open:
            assert ids(read(after=second["previous_after"])) == [
                top,
                *initial[:4],
                *initial[5:59],
            ]
        else:
            assert ids(read(after=second["previous_after"])) == initial[:60]
            assert ids(read(top)) == initial[:60]
        assert ids(ok(admin.get(API, params=dict(offset=60)))) == initial[59:119]
        assert admin.get(API, params=dict(before=top, offset=1)).status_code == 422
        assert admin.get(API, params=dict(before="")).status_code == 422
        assert admin.get(API, params=dict(before=top, after=top)).status_code == 422
    with client_for(app, tenant="hl") as other:
        hold(other, 200)
        assert other.get(API, params=dict(before=top)).status_code == 404
    with client_for(app, "expert1") as expert:
        assert expert.get(API, params=dict(before=top)).status_code == 403
