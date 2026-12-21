"""Surface secondary keyword hits without changing the machine or human label."""

from collections import defaultdict

from .core import VISIBLE_RESOURCE, load


def competing_calls(db, u, project_id, version, rule_version, rules):
    from .voice_quality import _original, alternative_intents

    # Read the precomputed index whenever possible. Older installations may not
    # have one yet, so fall back only for affected calls without mutating a GET.
    sql = f"""SELECT c.id,c.title,i.revision,a.alternatives,
        CASE WHEN a.call_id IS NULL THEN coalesce(l.segments,c.segments) END AS source
        FROM voice_calls c JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
        LEFT JOIN voice_alternatives a ON a.tenant=c.tenant AND a.call_id=c.id
          AND a.revision=i.revision AND a.rule_version=:rule_version
        LEFT JOIN voice_labels l ON a.call_id IS NULL AND l.tenant=c.tenant
          AND l.call_id=c.id AND l.revision=i.revision
        WHERE c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:version
          AND {VISIBLE_RESOURCE} AND (a.call_id IS NULL OR a.alternatives<>'[]')
        ORDER BY c.sequence DESC"""
    params = dict(
        tenant=u["tenant"],
        project=project_id,
        version=version,
        rule_version=rule_version,
    )
    groups = defaultdict(lambda: {"alternatives": 0, "alternative_evidence": []})
    for row in db.execute(sql, params):
        if row["alternatives"] is not None:
            names = load(row["alternatives"], [])
        else:
            source = load(row["source"])
            if not row["revision"]:
                source = _original({"segments": source})["segments"]
            names = alternative_intents(source, rules)
        for name in names:
            group = groups[name]
            group["alternatives"] += 1
            if len(group["alternative_evidence"]) < 3:
                group["alternative_evidence"].append(
                    {"id": row["id"], "title": row["title"]}
                )
    return dict(groups)
