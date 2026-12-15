import json
import sqlite3
from contextlib import contextmanager
from time import time

from fastapi import HTTPException

from .rules import public


class Store:
    def __init__(self, path, demo):
        self.path = path
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS mode (demo INTEGER);
            CREATE TABLE IF NOT EXISTS tunnels (
                id INTEGER PRIMARY KEY AUTOINCREMENT, rid INTEGER NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE, binding TEXT UNIQUE NOT NULL,
                version INTEGER NOT NULL, data TEXT NOT NULL, UNIQUE (rid,name));
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, rid INTEGER, ts INTEGER, actor TEXT,
                action TEXT, name TEXT, detail TEXT);
            CREATE TABLE IF NOT EXISTS frp_hosts (
                rid INTEGER PRIMARY KEY, version INTEGER NOT NULL,
                server TEXT, server_port INTEGER, secret BLOB);
            CREATE TABLE IF NOT EXISTS agent (
                rid INTEGER PRIMARY KEY, ts INTEGER, data TEXT);
            """)
            mode = db.execute("SELECT demo FROM mode").fetchone()
            if mode is None:
                db.execute("INSERT INTO mode VALUES (?)", (demo,))
            elif bool(mode[0]) != demo:
                raise ValueError("Use separate databases for live and demo")

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()


def unpack(row):
    return dict(**json.loads(row["data"]), id=row["id"], version=row["version"])


def rules(db, rid):
    return [
        unpack(t)
        for t in db.execute(
            "SELECT * FROM tunnels WHERE rid=? ORDER BY id DESC", (rid,)
        )
    ]


def current(db, rid, tid, version):
    row = db.execute(
        "SELECT * FROM tunnels WHERE rid=? AND id=?", (rid, tid)
    ).fetchone()
    if not row:
        raise HTTPException(404, "隧道不存在")
    if version != row["version"]:
        raise HTTPException(409, "隧道已被其他操作修改，请刷新后重试")
    return unpack(row)


def log(db, rid, actor, action, rule, r):
    detail = f"{rule['protocol'].upper()}  {public(r, rule)} → {rule['ip']}:{rule['local_port']}"
    db.execute(
        "INSERT INTO audit(rid,ts,actor,action,name,detail) VALUES (?,?,?,?,?,?)",
        (rid, int(time()), actor, action, rule["name"], detail),
    )


def binding_for(r, row):
    return f"{row['protocol']}://{public(r, row)}"


def rebind(db, router, server):
    """Move existing reservations in the host transaction, including disabled ones."""
    if router["server"] == server:
        return
    updated = {**router, "server": server}
    for rule in rules(db, router["id"]):
        if rule["server"] != router["server"]:
            continue  # Don't reactivate rules invalidated by an external policy change.
        tid = rule.pop("id")
        rule.pop("version")
        rule["server"] = server
        try:
            db.execute(
                "UPDATE tunnels SET binding=?, data=?, version=version+1 WHERE id=?",
                (binding_for(updated, rule), json.dumps(rule), tid),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "目标主机存在重复的公网入口，未更改主机和映射") from None


def save(db, r, row, actor, old=None):
    rid = r["id"]
    binding = binding_for(r, row)
    args = (row["name"], binding, json.dumps(row))
    try:
        if old:
            tid = old["id"]
            db.execute(
                "UPDATE tunnels SET name=?,binding=?,data=?,version=version+1 WHERE id=?",
                (*args, tid),
            )
            action = (
                "编辑"
                if old["enabled"] == row["enabled"]
                else ("启用" if row["enabled"] else "停用")
            )
        else:
            tid = db.execute(
                "INSERT INTO tunnels(name,binding,data,rid,version) VALUES(?,?,?,?,1)",
                (*args, rid),
            ).lastrowid
            action = "新建"
    except sqlite3.IntegrityError:
        raise HTTPException(
            409, "隧道名称或公网入口已被占用，停用的隧道仍保留入口"
        ) from None
    log(db, rid, actor, action, row, r)
    return dict(**row, id=tid, version=old["version"] + 1 if old else 1)
