"""Owner-operated, offline maintenance of one FDG tenant's result-read ceiling."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fdg.result_access import set_access


def main():
    parser = argparse.ArgumentParser(
        description="只修改已存在的 FDG 工作区结果读取权限，不创建库、不启动应用。"
    )
    parser.add_argument("action", choices=["grant", "revoke", "status"])
    parser.add_argument(
        "--db", type=Path, required=True, help="现有 FDG SQLite 数据库的绝对路径"
    )
    parser.add_argument("--tenant", required=True, help="精确租户编号，非租户名称")
    args = parser.parse_args()
    if not args.db.is_absolute() or not args.db.is_file() or args.db.is_symlink():
        parser.error("请指定已存在的数据库文件绝对路径，不能使用软链接。")
    read = args.action == "status"
    uri = args.db.resolve(strict=True).as_uri() + ("?mode=ro" if read else "?mode=rw")
    try:
        with closing(
            sqlite3.connect(uri, uri=True, timeout=15, isolation_level=None)
        ) as db:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
                names = {
                    t[0]
                    for t in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if (
                    not {
                        "tenants",
                        "memberships",
                        "targets",
                        "result_grants",
                        "result_bindings",
                        "events",
                    }
                    <= names
                ):
                    raise ValueError("该文件不是已初始化独立结果权限的 FDG 数据库。")
                tenant = db.execute(
                    "SELECT name,mode FROM tenants WHERE id=?", (args.tenant,)
                ).fetchone()
                if not tenant:
                    raise ValueError("数据库中没有此租户编号。")
                if read:
                    row = db.execute(
                        "SELECT granted,epoch FROM result_grants WHERE tenant=?",
                        (args.tenant,),
                    ).fetchone()
                    state = {
                        "tenant": args.tenant,
                        "granted": bool(row and row[0]),
                        "grant_version": row[1] if row else 0,
                    }
                else:
                    state = set_access(db, args.tenant, args.action == "grant")
                state.update(name=tenant[0], mode=tenant[1])
        print(json.dumps(state, ensure_ascii=False))
    except (sqlite3.Error, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
