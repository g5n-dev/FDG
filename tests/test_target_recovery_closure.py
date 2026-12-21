"""Registration operations use the same name limits through both entry points."""

import subprocess
from pathlib import Path

import pytest

from tests.support import client_for, fresh_app
from tests.test_reviews import ok
from tests.test_target_binding_closure import BIND, KEY, TARGET


@pytest.mark.parametrize("name", ["甲", "名" * 60, "名" * 61])
def test_keyed_registration_has_one_name_contract_and_preserves_legacy_limits(name):
    app = fresh_app()
    try:
        with client_for(app, "admin") as admin:
            payload = dict(KEY, name=name, kind="service")
            a = admin.post(TARGET, json=dict(payload, mode="io"))
            b = admin.post(BIND, json=payload)
            if len(name) > 60:
                assert a.status_code == b.status_code == 422
            else:
                assert ok(a)["id"] == ok(b)["id"]
            legacy = admin.post(
                TARGET, json={"name": name, "kind": "service", "mode": "io"}
            )
            assert legacy.status_code == (422 if len(name) == 1 else 200)
    finally:
        app.state.tmpdir.cleanup()


def test_a_late_response_cannot_clear_a_later_target_operation():
    root = Path(__file__).resolve().parents[1]
    script = """
    import assert from 'node:assert/strict'
    import {targetBinding} from './web/target-binding.js'
    const entries = new Map()
    globalThis.sessionStorage = {
      getItem: key => entries.get(key), removeItem:key=>entries.delete(key),
      setItem:(k,v)=>entries.set(k,v),
    }
    const user={tenant:'jc',id:'admin'}
    const request={name:'A',kind:'service'}
    const first=targetBinding(user)
    let release
    const original=first.submit((_,{body})=>new Promise(resolve=>{
      release=()=>resolve({...body,tenant:'jc',actor:'admin',status:'recorded',id:'target_A',mode:'io'})
    }),request)
    const second=targetBinding(user)
    const read=await second.submit(async (path,{body})=>{
      assert.equal(path,'/api/targets/receipt')
      return {...body,...request,tenant:'jc',actor:'admin',status:'recorded',id:'target_A',mode:'io'}
    },{})
    assert.equal(read.receipt.id,'target_A')
    let operation
    await second.submit(async (_, {body})=>{operation=body.operation_id;throw Error('offline')},{...request,name:'B'})
    assert.equal([...entries.values()][0],operation)
    release()
    assert.equal((await original).receipt.id,'target_A')
    assert.equal([...entries.values()][0],operation)
    assert.equal(targetBinding(user).label,'核对绑定结果')
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=12,
    )
    assert result.returncode == 0, result.stderr
