"""Separate customer orders without returning identifiers to the work list."""

import re
from bisect import bisect_right
from itertools import groupby
from unicodedata import normalize

from fastapi import HTTPException

from .core import digest, dump, load
from .voice_evidence import valid_reference
from .voice_progress import _turn_numbers
from .voice_quality import _original

# A bare amount, an agent's ticket number, or the mere repetition of a
# customer turn does not establish a new order.
# Map only digit-by-digit readings in an identifier position. Do not turn
# quantities, dates or general speech into IDs. Keep significant leading zeros.
_SPOKEN = str.maketrans("零〇幺一二三四五六七八九", "001123456789")
_SERIAL_DIGITS = "0-9零〇幺一二三四五六七八九"
_NUMBER = (
    rf"(?:[A-Za-z]*[{_SERIAL_DIGITS}]{{3,}}(?![-_A-Za-z{_SERIAL_DIGITS}十百千万亿笔个共])"
    r"|[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*)"
)
_UNITS = ("元", "块", "天", "小时", "%", "年", "月", "日")
_ORDER = re.compile(
    rf"(?:订单(?:编号|号码|号|编码)?|另一单|(?<![工运账保清])单号|\border(?:\s*(?:id|no\.?))?)"
    rf"\s*(?:是|为)?\s*[:#]?\s*({_NUMBER})",
    re.IGNORECASE,
)
_MORE = re.compile(rf"\s*(?:和|及|与|、|,|/|还有)\s*#?\s*({_NUMBER})")
# A relative reference needs a preceding request. A quantity is a lower
# bound, not an instruction to create more entries on every repetition.
_UNIT = r"(?:[笔个]订单|单(?![号位元])|笔退款)"
_ADDITIONAL = re.compile(rf"(?:另(?:外)?一|还有一|第[二2]){_UNIT}")
_NUMERALS = {ch: i for i, ch in enumerate("零一二三四五六七八九十")}
_NUMERALS["两"] = 2
_DIGITS = r"零一二三四五六七八九十两百千万亿\d"
_COUNT = re.compile(rf"(?<![第{_DIGITS}a-zA-Z])([{_DIGITS}]+){_UNIT}")
_TENS = re.compile(r"([二三四五六七八九]?)十([一二三四五六七八九]?)")
_CHECK_COUNT = "订单数量较大或表述不明确，请核对原话和业务明细，不能按整通回执核验。"
_CHECK_CHANGE = "订单号更正相互矛盾，请核对原话和业务记录，确认正确的订单号后保存修订。"
_CHECK_INTENT = (
    "通话涉及多笔订单，部分订单的诉求尚未明确。请先核对原话并标注意图，再逐笔核验。"
)
_FIRST = re.compile(rf"(?:这(?:一)?|第一|上一){_UNIT}")
_NEGATION = r"(?:不是|并非|没有|不涉及|不要|别算|不用|无需)\s*"
_NEGATED = re.compile(_NEGATION + "$")
_RETRACTED = re.compile(r"(?:的说法)?(?:有误|不对|说错|搞错|不用退|不需要退)")
_MENTION = rf"(?:{_ADDITIONAL.pattern}|{_COUNT.pattern})"
_QUALIFIED = re.compile(
    rf"[工运账保清]单号|{_NEGATION}{_MENTION}|{_MENTION}\s*{_RETRACTED.pattern}"
)


# An explicit replacement is distinct from a second request. Do not
# infer a replacement from a bare new number, a ticket or an agent's turn.
_ORDER_LABEL = r"订单(?:编号|号码|号|编码)?\s*(?:是|为)?\s*[:#]?\s*"
_CORRECTION = re.compile(
    rf"(?:(?:不是|并非)\s*{_ORDER_LABEL}(?P<denied>{_NUMBER})"
    rf"|{_ORDER_LABEL}(?P<wrong>{_NUMBER})?\s*(?:报错|说错|记错|写错)了?)"
    rf"\s*[,。]?\s*(?:应该是|应为|是|正确的是|正确的)\s*"
    rf"(?:{_ORDER_LABEL})?(?P<new>{_NUMBER})(?![-_A-Za-z0-9]|\s*(?:元|块|天|小时|%|年|月|日))"
)


def _quantity(token):
    # Expand only unambiguous one- or two-digit counts. A larger spoken
    # number requires review, never an unbounded allocation or silent cap.
    if token in _NUMERALS:
        return _NUMERALS[token]
    if token.isdecimal():
        digits = token.lstrip("0") or "0"
        return int(digits) if len(digits) <= 2 else None
    if tens := _TENS.fullmatch(token):
        return _NUMERALS.get(tens[1], 1) * 10 + _NUMERALS.get(tens[2], 0)
    return None


def _ids(text):
    for match in _ORDER.finditer(text):
        while match:
            key = match[1].translate(_SPOKEN)
            if not any(c.isdigit() for c in key):
                break
            if text.startswith(_UNITS, _skip_space(text, match.end())):
                break
            yield key
            match = _MORE.match(text, match.end())


def _affirmed(text, match):
    return not (
        _NEGATED.search(text[: match.start()])
        or _RETRACTED.match(text[match.end() :].lstrip())
    )


def _customer_fragments(parts):
    # Scan the complete run once per expression. Pairwise joins lose the
    # start of a correction or order number when it spans three ASR pieces.
    texts = [normalize("NFKC", p["text"]) for p in parts]
    if len(texts) == 1:
        yield parts[0]["turn"], texts[0]
        return
    text = "".join(texts)
    boundaries = [0]
    for piece in texts:
        boundaries.append(boundaries[-1] + len(piece))
    cuts = boundaries.copy()
    for pattern in (_ORDER, _ADDITIONAL, _COUNT, _QUALIFIED, _CORRECTION):
        for match in pattern.finditer(text):
            start, end = match.span()
            if pattern is _ORDER:
                # A following amount in its own segment is not an ID suffix.
                if text.startswith(_UNITS, _skip_space(text, end)):
                    continue
                while more := _MORE.match(text, end):
                    if text.startswith(_UNITS, _skip_space(text, more.end())):
                        break
                    end = more.end()
            i = bisect_right(boundaries, start)
            while boundaries[i] < end:
                cuts[i] = min(cuts[i], start)
                i += 1
    # Keep overlapping spans (e.g. a denial plus its ID) on the turn
    # completing the expression, without moving other text across turns.
    for i in range(len(parts) - 1, 0, -1):
        cuts[i] = min(cuts[i], cuts[i + 1])
    for i, part in enumerate(parts):
        if cuts[i] < cuts[i + 1]:
            yield part["turn"], text[cuts[i] : cuts[i + 1]]


def _skip_space(text, pos):
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def _fragments(parts):
    """An agent reply always ends a customer's uninterrupted expression."""
    run = []
    for part in parts:
        if part["speaker"] == "customer":
            run.append(part)
        elif run:
            yield from _customer_fragments(run)
            run = []
    if run:
        yield from _customer_fragments(run)


def _customer_orders(parts, eligible):
    orders: dict[str, set[int]] = {}
    previous = None
    replacements = []
    separate: set[str] = set()
    count = 0
    counted_at = None
    review = {}
    for turn, text in _fragments(parts):
        for change in _CORRECTION.finditer(text):
            old = change["denied"] or change["wrong"]
            old = old.translate(_SPOKEN) if old else None
            new = change["new"].translate(_SPOKEN)
            if not old:
                # An omitted old ID refers to the last correction, not
                # repeatedly to the first number spoken in the call.
                if replacements:
                    old = replacements[-1][1]
                else:
                    prior = orders.keys() | set(_ids(text[: change.start()]))
                    if len(prior) == 1:
                        old = next(iter(prior))
            if old != new and any(c.isdigit() for c in new):
                if new in orders and not (
                    replacements and replacements[-1][:2] == (old, new)
                ):
                    separate.add(new)
                replacements.append((old, new, turn))
        for mention in _COUNT.finditer(text):
            if not _affirmed(text, mention):
                continue
            number = _quantity(mention[1])
            if number is None:
                review[turn] = _CHECK_COUNT
            elif number > max(1, count):
                count, counted_at = number, turn
        # A numbered reference following “另一笔订单” belongs to that very
        # request. Split only at explicit transitions between orders.
        starts = [m.start() for m in _ADDITIONAL.finditer(text) if _affirmed(text, m)]
        bounds = [0, *starts, len(text)]
        for i, start in enumerate(bounds[:-1]):
            chunk = text[start : bounds[i + 1]]
            keys = list(_ids(chunk))
            if i and not orders and _FIRST.search(text[:start]):
                orders["@first"] = {turn}
            if i and (orders or previous is not None):
                if not orders:
                    orders["@first"] = {previous}
                if not keys:
                    # Internal keys cannot collide with a spoken identifier.
                    # A repeated ordinal refers back to the same position.
                    if chunk.startswith("第") and len(orders) >= 2:
                        keys = [list(orders)[1]]
                    else:
                        keys = [f"@additional-{len(orders)}"]
            if i:
                separate.update(keys)
            for key in keys:
                orders.setdefault(key, set()).add(turn)
        if turn in eligible:
            previous = turn
    if counted_at is not None:
        for index in range(len(orders), count):
            orders[f"@quantity-{index}"] = {counted_at}
    if not replacements:
        return orders, False, review
    # A sequence A → B → C can only replace a single request. Repeating
    # the same correction is harmless, but a cycle or fork requires review.
    first = replacements[0][0]
    chain = {first} if first else set()
    current = first
    linked = not count and first is not None and not first.startswith("@")
    replaced = {}
    for old, new, _ in replacements:
        if replaced.get(old) == new and current == new:
            continue
        if new in chain or old in replaced:
            review.update((n, _CHECK_CHANGE) for _, _, n in replacements)
            return orders, True, review
        replaced[old] = new
        if old != current:
            linked = False
        chain.add(new)
        current = new
    if linked and first in orders and not (chain & separate):
        # Preserve the position of the first request and never absorb an
        # additional order into the correction, even in the same utterance.
        turns = {turn for _, _, turn in replacements}
        result = {}
        for key, numbers in orders.items():
            if key in chain:
                result[current] = turns
                turns.update(numbers)
            else:
                result[key] = numbers
        return result, True, review
    # An ambiguous correction must never silently reinstate the original
    # whole-call proof, even if its replacement ID lacked an order prefix.
    for _, new, turn in replacements:
        orders.setdefault(new, set()).add(turn)
    return orders, True, review


def _parts(row):
    return (
        load(row["edited"])
        if row["revision"]
        else _original({"segments": load(row["original"])})["segments"]
    )


def corrected(row):
    return _customer_orders(_parts(row), set())[1]


def groups(row, turns, intent):
    """Keep the chronological order within this immutable revision, even after regrouping."""
    eligible = set(turns)
    by_order, _, review = _customer_orders(_parts(row), eligible)
    if review:
        return [], review
    if len(by_order) < 2:
        return [], {}
    # Another order can be named without a new intent keyword. Do not
    # automatically assign it to this flow, or use this call to settle it.
    machine, labels = load(row["machine"]), load(row["labels"])
    other = {
        n
        for n, label, predicted in zip(
            _turn_numbers(row, len(machine)), labels, machine, strict=True
        )
        if (label or predicted) and (label or predicted) != intent
    }
    unresolved = {
        n
        for numbers in by_order.values()
        if not numbers & (eligible | other)
        for n in numbers
    }
    if unresolved:
        return [], dict.fromkeys(unresolved, _CHECK_INTENT)
    selected = [
        (key, numbers & eligible)
        for key, numbers in by_order.items()
        if numbers & eligible
    ]
    if len(selected) < 2:
        return [], {}
    return [
        (digest(row["id"] + "\0" + key), sorted(numbers)) for key, numbers in selected
    ], {}


def init(db):
    # Legacy unscoped facts cannot safely be attributed to any one order.
    db.execute("""CREATE TABLE IF NOT EXISTS voice_order_work(
        tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
        intent TEXT NOT NULL, active_version INTEGER NOT NULL, rule_version INTEGER NOT NULL,
        call_id TEXT NOT NULL, revision INTEGER NOT NULL, order_key TEXT NOT NULL,
        step TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
        actor TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(tenant,project_id,contract_version,intent,active_version,rule_version,call_id,revision,order_key,step),
        UNIQUE(tenant,project_id,contract_version,intent,active_version,rule_version,call_id,revision,order_key,field),
        FOREIGN KEY(tenant,call_id) REFERENCES voice_calls(tenant,id)
    ) WITHOUT ROWID""")
    _init_bindings(db)


def facts(db, params, row):
    output = {}
    for fact in db.execute(
        """SELECT order_key,field,value FROM voice_order_work
        WHERE tenant=:tenant AND project_id=:project AND contract_version=:version
        AND intent=:intent AND active_version=:active AND rule_version=:rule
        AND call_id=:call AND revision=:revision""",
        {**params, "call": row["id"], "revision": row["revision"]},
    ):
        output.setdefault(fact["order_key"], {})[fact["field"]] = fact["value"]
    return output


def same_reference(a, b):
    return (
        normalize("NFKC", a).strip().casefold()
        == normalize("NFKC", b).strip().casefold()
    )


def _explicit_order(row, order_key, *, original=False):
    # The position of an unnumbered request is local to a single call.
    # Only a spoken ID establishes a shared identity across calls.
    parts = _parts(row)
    orders, replaced, review = _customer_orders(
        parts, {p["turn"] for p in parts if p["speaker"] == "customer"}
    )
    if review or (original and replaced) or (not order_key and len(orders) != 1):
        return None
    for key in orders:
        if not key.startswith("@") and (
            not order_key or digest(row["id"] + "\0" + key) == order_key
        ):
            return digest(key)
    return None


def _order_request(row):
    # A generic shipping update can reuse a delivery note. Only a customer's
    # own order or refund request makes an unnumbered import an order claim.
    for speaker, parts in groupby(_parts(row), key=lambda p: p["speaker"]):
        if speaker != "customer":
            continue
        text = normalize("NFKC", "".join(p["text"] for p in parts))
        if re.search(r"订单|退款|退费|退货|退钱|没到账|未到账", text) or any(
            pattern.search(text) for pattern in (_ORDER, _FIRST, _ADDITIONAL, _COUNT)
        ):
            return True
    return False


def _proof_owner(row, order_key, *, original=False):
    """Only an explicit order can share a proof across independent calls."""
    explicit = _explicit_order(row, order_key, original=original)
    if explicit:
        return explicit, False
    # External IDs, transcripts, recordings and ordinal positions are not an
    # order identity. A split slot is valid only in its own label revision.
    slot = [row["revision"], order_key] if order_key else None
    return digest(dump(["local-call", row["id"], slot])), True


def _proof_key(value):
    return digest(normalize("NFKC", value).strip().casefold())


def _other_owner(db, args):
    return (
        db.execute(
            """SELECT 1 FROM voice_proof_bindings
           WHERE tenant=? AND project_id=? AND proof=? AND owner<>? LIMIT 1""",
            args,
        ).fetchone()
        is not None
    )


def bind(
    db, tenant, project, row, order_key, value, *, historical=False, original=False
):
    if (
        not historical
        and not original
        and row["receipt"]
        and same_reference(row["receipt"], value)
        and corrected(row)
    ):
        raise HTTPException(409, "客户已更正订单号，请登记独立于整通回执的凭证。")
    identity, local = _proof_owner(row, order_key, original=original)
    if original and local and not _order_request(row):
        return
    args = tenant, project, _proof_key(value), identity
    if not (historical or original) and _other_owner(db, args):
        raise HTTPException(409, "该回执已登记到其他订单，请核对原始证据。")
    db.execute(
        """INSERT OR IGNORE INTO voice_proof_bindings
           (tenant,project_id,proof,owner,parser_version,call_local) VALUES(?,?,?,?,3,?)""",
        (*args, local),
    )


def index_original(db, tenant, project, call_id, original, receipt):
    """Keep both original observations, but never infer which one is correct."""
    if not valid_reference(receipt):
        return
    row = {"id": call_id, "revision": 0, "original": original}
    bind(db, tenant, project, row, None, receipt, original=True)


def source_conflict(db, params, row):
    identity, _ = _proof_owner(row, None)
    return _other_owner(
        db, (params["tenant"], params["project"], _proof_key(row["receipt"]), identity)
    )


def _init_bindings(db):
    # Build the derived index atomically. An upgrade can find conflicting
    # historical claims, so keep both and require a fresh review on read.
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {
            column[1]
            for column in db.execute("PRAGMA table_info(voice_proof_bindings)")
        }
        if "call_local" in columns:
            return
        if columns and "parser_version" not in columns:
            # Preserve old owners. A previous binding to a truncated ID must
            # conflict rather than silently transfer to a different order.
            db.execute("""ALTER TABLE voice_proof_bindings
                ADD COLUMN parser_version INTEGER NOT NULL DEFAULT 1""")
        if columns:
            # Existing bindings were all explicit. Adding the marker and
            # indexing the previously omitted local receipts commit together.
            db.execute("""ALTER TABLE voice_proof_bindings
                ADD COLUMN call_local INTEGER NOT NULL DEFAULT 0""")
        else:
            db.execute("""CREATE TABLE voice_proof_bindings(
                tenant TEXT NOT NULL, project_id TEXT NOT NULL,
                proof TEXT NOT NULL, owner TEXT NOT NULL, parser_version INTEGER NOT NULL,
                call_local INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(tenant,project_id,proof,owner)
            ) WITHOUT ROWID""")
        for call in db.execute(
            "SELECT tenant,project_id,id,segments,receipt FROM voice_calls WHERE receipt<>''"
        ):
            index_original(db, *call)
        for table, key in (("voice_work", "NULL"), ("voice_order_work", "w.order_key")):
            for old in db.execute(f"""
                SELECT w.tenant,w.project_id,w.call_id AS id,w.revision,w.value,{key} AS order_key,
                       c.segments AS original,l.segments AS edited
                FROM {table} w
                JOIN voice_calls c ON c.tenant=w.tenant AND c.id=w.call_id
                LEFT JOIN voice_labels l ON l.tenant=w.tenant AND l.call_id=w.call_id AND l.revision=w.revision
                JOIN voice_flow_versions v ON v.tenant=w.tenant AND v.project_id=w.project_id
                    AND v.contract_version=w.contract_version AND v.intent=w.intent AND v.version=w.active_version
                JOIN json_each(v.definition,'$.steps') s ON json_extract(s.value,'$.id')=w.step
                WHERE json_extract(s.value,'$.kind')='receipt'
                  AND (w.revision=0 OR l.segments IS NOT NULL)"""):
                bind(
                    db,
                    old["tenant"],
                    old["project_id"],
                    old,
                    old["order_key"],
                    old["value"],
                    historical=True,
                )


def conflicting(db, params, definition, rows, *, row):
    fields = {s.field for s in definition.steps if s.kind == "receipt"}
    # An older parser may have attached this same revision's manual proof
    # to the superseded order. Do not transfer it to the newly identified one.
    for order_key, facts in rows.items():
        for name, value in facts.items():
            if name not in fields:
                continue
            if (
                row["receipt"]
                and same_reference(row["receipt"], value)
                and corrected(row)
            ):
                return True
            key = params["tenant"], params["project"], _proof_key(value)
            identity, _ = _proof_owner(row, order_key)
            if _other_owner(db, (*key, identity)):
                return True
    return False
