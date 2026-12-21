"""Version-bound assertion counts. Unknowns and errors never count as improvements."""

from fastapi import HTTPException
from .core import load, visible_sample


def totals(checks):
    results = [row["result"] for row in checks]
    p, f, u, e = [results.count(k) for k in ("pass", "fail", "unknown", "error")]
    if p + f + u + e != len(checks):
        raise ValueError("检查项结果不完整。")
    return dict(
        passed=p,
        failed=f,
        known=p + f,
        unknown=u,
        errors=e,
        total=len(checks),
        pass_rate=p / (p + f) if p + f else None,
        coverage=(p + f) / len(checks) if checks else None,
        confirmed_rate=p / len(checks) if checks else None,
    )


def paired_reports(db, tenant, left, right):
    def read(ident):
        row = db.execute(
            "SELECT sample_id,revision,gold_id,report FROM evaluations WHERE tenant=? AND id=?",
            (tenant, ident),
        ).fetchone()
        if not row:
            raise HTTPException(404, "找不到该评测记录。")
        visible_sample(db, tenant, row["sample_id"])
        return tuple(row[:3]), load(row["report"])

    a, x = read(left)
    b, y = read(right)
    if (
        left == right
        or a != b
        or x.get("rules") != y.get("rules")
        or x.get("comparator") != y.get("comparator")
    ):
        raise HTTPException(
            409, "请选择同一样本修订、金标版本、断言字段和比较规则的两份不同报告。"
        )

    def by_point(report):
        return {(c["turn"], c["stage"]): c["result"] for c in report["checks"]}

    lres, rres = by_point(x), by_point(y)
    if (
        lres.keys() != rres.keys()
        or len(lres) != len(x["checks"])
        or len(rres) != len(y["checks"])
    ):
        raise HTTPException(409, "检查点清单不匹配，不能合并分母。")
    common = lp = rp = lo = ro = neither = 0
    details = []
    for (turn, stage), lv in lres.items():
        rv = rres[(turn, stage)]
        lk, rk = [v in ("pass", "fail") for v in (lv, rv)]
        if lk and rk:
            common += 1
            lp += int(lv == "pass")
            rp += int(rv == "pass")
            outcome = "same" if lv == rv else "fixed" if rv == "pass" else "regressed"
        elif lk:
            lo += 1
            outcome = "left"
        elif rk:
            ro += 1
            outcome = "right"
        else:
            neither += 1
            outcome = "neither"
        details.append(dict(turn=turn, stage=stage, left=lv, right=rv, outcome=outcome))
    return dict(
        common=common,
        left_pass=lp,
        right_pass=rp,
        left_rate=lp / common if common else None,
        right_rate=rp / common if common else None,
        only_left=lo,
        only_right=ro,
        neither=neither,
        items=details,
    )
