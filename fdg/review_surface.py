"""A2UI inspection for an expert's own saved sheet. No access to hidden answer keys."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException

from .assistant_api import CATALOG, Action, _operation, once, valid_timestamp
from .core import actor, audit, get_db
from .review_forms import check, digest, validate_answer
from .reviews import AnswerSheet, StrictBody, _packet, _packet_view, _store

router = APIRouter(prefix="/api/reviews/invite")
U, DB = Depends(actor), Depends(get_db)


def identifiers(packet, revision):
    stamp = digest([packet["tenant"], packet["expert"], packet["id"], revision])
    return "review_" + stamp[:24], "seal_" + stamp[24:]


def build(sheet, identifiers_for_view):
    """The fixed renderer receives the public projection and two opaque IDs only."""
    surface, op = identifiers_for_view
    values: dict[str, str] = {}
    bindings = {}
    elements = []

    def text(value: str) -> None:
        elements.append(
            {"id": "text" + str(len(elements)), "component": "Text", "text": value}
        )

    for i, q in enumerate(sheet["questions"]):
        a = validate_answer(q["draft"], q, sheet["kind"], final=True)
        text(f"第 {i + 1} 题 · " + q["prompt"])
        for anchor in a["anchors"]:
            text("引用原文 · " + anchor["quote"])
        if a.get("expected"):
            for k, v in a["expected"].items():
                key = "field" + str(len(values))
                values[key] = v
                bindings[key] = (q["id"], k)
                elements.append(
                    dict(
                        id=key,
                        component="TextField",
                        label=k,
                        value={"@path": "/values/" + key},
                    )
                )
        elif a.get("preference"):
            text(
                "匿名评审 · "
                + {
                    "left": "左侧更好",
                    "right": "右侧更好",
                    "tie": "表现相当",
                    "incomparable": "不可比较",
                }[a["preference"]]
            )
            if a.get("scores"):
                text("A / B 评分 · " + "、".join(map(str, a["scores"])))
        else:
            text("材料不足" if a.get("outcome") == "missing" else "不适用")
        text("依据 · " + a["reason"])
    check(len(elements) <= 500, "本卷超出卡片视图容量，请使用原核对页。")
    event = {
        "name": "sealReview",
        "context": {
            "operationId": op,
            "revision": sheet["revision"],
            **{k: {"@path": "/values/" + k} for k in values},
        },
    }
    nodes = [
        dict(
            id="root",
            component="Column",
            children=[x["id"] for x in elements] + ["seal"],
        ),
        *elements,
        dict(
            id="seal",
            component="Button",
            variant="primary",
            child="caption",
            action={"event": event},
        ),
        dict(id="caption", component="Text", text="确认送审并封存"),
    ]
    return {
        "version": "1.0",
        "createSurface": {
            "surfaceId": surface,
            "catalogId": CATALOG,
            "sendDataModel": False,
            "components": nodes,
            "dataModel": {"values": values},
        },
    }, bindings


@router.get("/{token}/surface")
def view(token: str, u=U, db=DB):
    p = _packet(db, u, token)
    sheet = _packet_view(db, u, p)
    if p["status"] == "submitted":
        return {"receipt": sheet}
    check(p["status"] == "started", "请先领取答卷。", 409)
    return {"message": build(sheet, identifiers(p, sheet["revision"]))[0]}


class Rejection(StrictBody):
    code: Literal["catalog", "component", "tree", "path", "event"]


@router.post("/{token}/surface/reject")
def reject(token: str, body: Rejection, u=U, db=DB):
    p = _packet(db, u, token)
    audit(
        db,
        u,
        "reviews.surface.rejected",
        p["id"],
        {"reason": body.code, "origin": "renderer"},
    )
    return {"recorded": True}


def _validated_event(p, body):
    ev = body.action
    context = ev.get("context")
    if (
        set(ev) != {"name", "context", "surfaceId", "timestamp", "sourceComponentId"}
        or not valid_timestamp(ev["timestamp"])
        or ev["name"] != "sealReview"
        or ev["sourceComponentId"] != "seal"
        or not isinstance(context, dict)
        or type(context.get("revision")) is not int
    ):
        raise HTTPException(422, "此动作不在答卷的授权范围内。")
    rev = context["revision"]
    surface, op = identifiers(p, rev)
    check(
        ev["surfaceId"] == surface and context.get("operationId") == op,
        "动作与当前指派不符。",
        409,
    )

    return context, rev, surface, op


@router.post("/{token}/receipt-check")
def receipt_check(token: str, body: AnswerSheet | Action, u=U, db=DB):
    """Read-only recovery. A surface operation ID is shared by tabs at one revision."""
    p = _packet(db, u, token)
    if p["status"] != "submitted":
        _packet_view(db, u, p)
        return {"submission": "missing"}
    if isinstance(body, AnswerSheet):
        matched = p["submit_op"] == body.operation and p["submit_digest"] == digest(
            body.model_dump()
        )
    else:
        context, _, _, op = _validated_event(p, body)
        try:
            _, _, old = _operation(
                db, {**u, "delegate_id": "review:" + u["id"]}, op, context
            )
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            old = None
        matched = p["submit_op"] == op and old is not None
    return {
        "submission": "matched" if matched else "other",
        "receipt": _packet_view(db, u, p),
    }


@router.post("/{token}/surface/actions")
def act(token: str, body: Action, u=U, db=DB):
    p = _packet(db, u, token)
    context, rev, surface, op = _validated_event(p, body)

    def send():
        check(
            p["status"] == "started" and p["revision"] == rev,
            "答卷已更新，请核对最新版本。",
            409,
        )
        sheet = _packet_view(db, u, p)
        _, bindings = build(sheet, (surface, op))
        check(set(context) == {"operationId", "revision", *bindings}, "送审字段不符。")
        answers = {q["id"]: q["draft"] for q in sheet["questions"]}
        for key, (question, field) in bindings.items():
            value = context[key]
            check(
                isinstance(value, str) and 1 <= len(value.strip()) <= 500,
                "请完整填写期望。",
            )
            answers[question]["expected"][field] = value
        doc = AnswerSheet(
            revision=rev, answers=answers, position=sheet["position"], operation=op
        )
        receipt = _store(token, doc, u, db, True)
        audit(
            db, u, "reviews.surface.submit", p["id"], {"revision": receipt["revision"]}
        )
        update = {
            "surfaceId": surface,
            "path": "/receipt",
            "value": {"revision": receipt["revision"], "receipt": receipt["receipt"]},
        }
        return {
            "receipt": receipt,
            "message": {"version": "1.0", "updateDataModel": update},
        }

    return once(db, {**u, "delegate_id": "review:" + u["id"]}, op, context, send)
