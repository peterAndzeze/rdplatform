"""Local operator commands for pausing new work on a managed client."""

import argparse
import json
import sqlite3
from contextlib import closing, contextmanager
from os.path import samestat
from pathlib import Path
from stat import S_ISREG


MAX_CLIENTS = 4
CLIENT_IDS = tuple(f"local-worker-{number}" for number in range(1, MAX_CLIENTS + 1))
DATABASE_NAME = "platform.sqlite3"


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS local_dispatch_clients (
            id TEXT PRIMARY KEY,
            configured INTEGER NOT NULL CHECK (configured IN (0, 1)),
            paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1))
        )
    """)


def configure(db, workers):
    """Record the supervisor configuration while retaining saved pause choices."""
    if workers is not None and (type(workers) is not int or not 1 <= workers <= MAX_CLIENTS):
        raise ValueError(f"本机独立执行客户端数量须为 1 至 {MAX_CLIENTS}")
    db.executemany("""
        INSERT INTO local_dispatch_clients(id, configured) VALUES (?, ?)
        ON CONFLICT(id) DO UPDATE SET configured=excluded.configured
        WHERE configured != excluded.configured
    """, ((identifier, index < (workers or 0)) for index, identifier in enumerate(CLIENT_IDS)))


def paused(db, identifier):
    return db.execute("SELECT 1 FROM local_dispatch_clients WHERE id=? AND paused=1", (identifier,)).fetchone() is not None


def paused_clients(db):
    return {row[0] for row in db.execute("SELECT id FROM local_dispatch_clients WHERE paused=1")}


@contextmanager
def _operator_db(data_dir, *, write):
    path = data_dir / DATABASE_NAME
    initial = path.lstat()
    if not S_ISREG(initial.st_mode):
        raise ValueError(f"{DATABASE_NAME} 须为已存在的普通文件")
    database = path.resolve(strict=True)
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(database.as_uri() + f"?mode={mode}", uri=True, timeout=20, isolation_level=None)) as db:
        if not samestat(initial, path.lstat()) or not samestat(initial, database.lstat()):
            raise ValueError(f"{DATABASE_NAME} 在打开时已变化")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        with db:
            yield db


def _status(db):
    return {"clients": [{"id": identifier, "paused": bool(stopped)} for identifier, stopped in db.execute(
        "SELECT id, paused FROM local_dispatch_clients WHERE configured=1 ORDER BY id")]}


def _change(db, identifier, stop):
    target = db.execute("SELECT paused FROM local_dispatch_clients WHERE id=? AND configured=1", (identifier,)).fetchone()
    if target is None:
        raise ValueError("指定客户端未登记在当前平台配置中")
    changed = bool(target[0]) != stop
    if changed:
        db.execute("UPDATE local_dispatch_clients SET paused=? WHERE id=?", (stop, identifier))
    return {"id": identifier, "paused": stop, "changed": changed}


def main(argv=None):
    parser = argparse.ArgumentParser(description="管理本机独立执行客户端的接单状态")
    parser.add_argument("--data-dir", type=Path, default=Path(".data"))
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="读取上一次平台启动时登记的客户端配置")
    for action, help_text in (("pause", "停止接新任务"), ("resume", "恢复接单")):
        command = commands.add_parser(action, help=help_text)
        command.add_argument("client", choices=CLIENT_IDS)
    args = parser.parse_args(argv)
    write = args.action != "status"
    try:
        with _operator_db(args.data_dir, write=write) as db:
            result = _change(db, args.client, args.action == "pause") if write else _status(db)
    except (OSError, sqlite3.Error):
        parser.error(f"无法打开已初始化的 {DATABASE_NAME}，请核对数据目录和本机账号权限")
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
