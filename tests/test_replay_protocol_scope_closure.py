"""Browser role denials are audited without granting any browser access to tools."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_summary_role import REDUCE, SCOPE, ok


@pytest.mark.parametrize("protocol", ["mcp", "a2a"])
def test_summary_scope_denial_precedes_agent_challenge_without_granting_access(
    protocol,
):
    app = fresh_app()
    url = "/api/agent/replay/" + protocol
    try:
        with client_for(app, "admin", "hl") as admin:
            ok(admin.post(SCOPE, json=REDUCE))
        with client_for(app, "fde", "hl") as summary:
            response = summary.post(url, json={})
            assert response.status_code == 403 and "仅获" in response.json()["detail"]
        with client_for(app, "fde", "jc") as full:
            response = full.post(url, json={})
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
        with app.state.connect() as db:
            assert (
                db.execute(
                    """SELECT count(*) FROM events WHERE tenant='hl' AND actor='fde'
                AND action='access.denied' AND json_extract(detail,'$.route')=?
                AND json_extract(detail,'$.reason')='summary_only'""",
                    (url,),
                ).fetchone()[0]
                == 1
            )
    finally:
        app.state.tmpdir.cleanup()
