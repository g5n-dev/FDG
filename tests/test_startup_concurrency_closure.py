"""A second worker can finish a business write while an existing workspace reopens."""

import pytest

from fdg import cap_models, capabilities
from fdg.core import audit
from fdg.main import create_app


@pytest.mark.parametrize("module", [cap_models, capabilities], ids=["models", "tools"])
def test_reopen_while_another_worker_commits_between_tenant_scan_and_seed(
    tmp_path, monkeypatch, module
):
    path = tmp_path / "shared.sqlite3"
    first = create_app(path, testing=True)
    original = module.seed
    observed = []

    def interleave(db, tenant):
        if not observed:
            with first.state.connect(write=True) as writer:
                audit(
                    writer,
                    dict(id="fde", tenant=tenant, role="fde"),
                    "synthetic.received",
                    "R17-boot",
                )
            observed.append(tenant)
        return original(db, tenant)

    monkeypatch.setattr(module, "seed", interleave)
    second = create_app(path, testing=True)
    assert len(observed) == 1
    with second.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE resource='R17-boot' AND tenant=?",
                observed,
            ).fetchone()[0]
            == 1
        )
        tenants = {r[0] for r in db.execute("SELECT id FROM tenants")}
        assert len(tenants) > 1
        assert sorted(
            r[0]
            for r in db.execute("SELECT tenant FROM cap_models WHERE id='local-rules'")
        ) == sorted(tenants)
        assert sorted(
            r[0] for r in db.execute("SELECT tenant FROM cap_registry WHERE id='turns'")
        ) == sorted(tenants)
