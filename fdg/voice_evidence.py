"""Validate local references and identify exact copies of recorded business evidence."""

from hashlib import sha256
from unicodedata import normalize

from fastapi import HTTPException

from .cap_alignment import redact
from .core import digest, dump


def valid_reference(value):
    if not value:
        return False
    normalized = normalize("NFKC", value)
    token = "".join(c for c in normalized.casefold() if c.isalnum())
    return not (
        not token
        or token
        in {
            "无",
            "暂无",
            "无回执",
            "不详",
            "未知",
            "未提供",
            "未填写",
            "未确认",
            "待补",
            "待补充",
            "已确认",
            "已完成",
            "已解决",
            "通过",
            "同意",
            "确认",
            "完成",
            "是",
            "否",
            "有",
            "回执",
            "none",
            "na",
            "null",
            "unknown",
            "true",
            "false",
            "ok",
            "yes",
            "no",
            "tbd",
            "test",
            "placeholder",
            "号码已隐藏",
            "邮箱已隐藏",
        }
        or not token.strip("0")
        or redact(normalized) != normalized
    )


def reference(value):
    if not valid_reference(value):
        raise HTTPException(
            422, "请填写不含个人信息的真实业务凭证编号，不能使用占位值。"
        )
    return value


def register(db):
    db.create_function("voice_valid_receipt", 1, valid_reference, deterministic=True)


# Keep every import available in the source list. Only the first instance of
# an identical business recording is eligible for an independent observation.
def independent(alias):
    return f"""({alias}.audio_available=0 OR {alias}.sequence=(
        SELECT min(k.sequence) FROM voice_recording_keys k
        WHERE k.source_key=(SELECT source_key FROM voice_recording_keys WHERE sequence={alias}.sequence)
    ))"""


_RECORDING_VERSION = 2
_RECORDING_PREFIX = f"v{_RECORDING_VERSION}:"


def check_recording_versions(db):
    """Rebuilding a newer family could turn a duplicate into a passing retest."""
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='voice_recording_keys'"
    ).fetchone():
        return
    if db.execute(
        """SELECT 1 FROM voice_recording_keys
           WHERE source_key GLOB 'v[0-9]*:*'
             AND CAST(substr(source_key,2) AS INTEGER)>? LIMIT 1""",
        (_RECORDING_VERSION,),
    ).fetchone():
        raise RuntimeError(
            "录音来源索引版本高于当前程序，已停止启动。请使用匹配的程序，或在独立目录恢复升级前的备份。"
        )


def index_recording(db, row, audio_hash):
    # A contract version and its transcript describe the contact. Neither
    # establishes that the customer called again. Retain distinct event facts.
    key = _RECORDING_PREFIX + digest(
        dump(
            [
                row[k]
                for k in (
                    "tenant",
                    "project_id",
                    "started_at",
                    "duration_ms",
                    "resolved",
                    "transferred",
                    "receipt",
                )
            ]
            + [audio_hash]
        )
    )
    db.execute(
        """INSERT INTO voice_recording_keys(sequence,source_key) VALUES(?,?)
           ON CONFLICT(sequence) DO UPDATE SET source_key=excluded.source_key""",
        (row["sequence"], key),
    )


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_recording_keys(
            sequence INTEGER PRIMARY KEY REFERENCES voice_calls(sequence) ON DELETE CASCADE,
            source_key TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS voice_recording_origin ON voice_recording_keys(source_key, sequence);
    """)
    # Replace unversioned keys once. Frozen cycle members are rechecked by
    # voice_cycles._read, so obsolete evidence cannot keep a passing verdict.
    with db:
        db.execute("BEGIN IMMEDIATE")
        # A second application could have changed the format since startup.
        check_recording_versions(db)
        for row in db.execute(
            """SELECT c.sequence,c.tenant,c.project_id,c.started_at,c.duration_ms,
                      c.resolved,c.transferred,c.receipt,a.audio
               FROM voice_calls c
               JOIN voice_recordings a ON c.tenant=a.tenant AND c.id=a.call_id
               WHERE c.audio_available=1 AND a.authorized=1 AND NOT EXISTS(
                   SELECT 1 FROM voice_recording_keys k
                   WHERE k.sequence=c.sequence AND k.source_key GLOB ?)""",
            (_RECORDING_PREFIX + "*",),
        ):
            index_recording(db, row, sha256(row["audio"]).hexdigest())
