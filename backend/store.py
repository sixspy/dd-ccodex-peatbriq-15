"""SQLite 存储：建表、连接、种子。泥炭压砖原创表结构。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "peatbriq.db"
SEED = ROOT / "fixtures" / "seed.json"


def resolve_db() -> Path:
    env = os.environ.get("PEATBRIQ_DB")
    return Path(env) if env else DEFAULT_DB


def open_db(path: Path | None = None) -> sqlite3.Connection:
    p = path or resolve_db()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    # 争用双开时允许短暂排队，避免直接抛出 database is locked。
    c.execute("PRAGMA busy_timeout = 5000")
    return c


DDL = """
CREATE TABLE IF NOT EXISTS staff_accounts (
  id INTEGER PRIMARY KEY,
  login_name TEXT NOT NULL UNIQUE,
  pass_hash TEXT NOT NULL,
  display TEXT NOT NULL,
  role_code TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cut_pits (
  id INTEGER PRIMARY KEY,
  pit_code TEXT NOT NULL UNIQUE,
  zone_name TEXT NOT NULL,
  wet_reserve_t REAL NOT NULL DEFAULT 0,
  cleared INTEGER NOT NULL DEFAULT 0,
  cleared_at TEXT DEFAULT '',
  operator TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cut_ledgers (
  id INTEGER PRIMARY KEY,
  ledger_code TEXT NOT NULL UNIQUE,
  pit_id INTEGER NOT NULL REFERENCES cut_pits(id),
  wet_tons REAL NOT NULL,
  fibre_grade TEXT NOT NULL DEFAULT '混合',
  status TEXT NOT NULL DEFAULT '在塘',
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dry_racks (
  id INTEGER PRIMARY KEY,
  rack_code TEXT NOT NULL UNIQUE,
  drying_mode TEXT NOT NULL DEFAULT '露天条架',
  target_moisture REAL NOT NULL DEFAULT 35,
  closed INTEGER NOT NULL DEFAULT 0,
  closed_at TEXT DEFAULT '',
  avg_moisture REAL,
  operator TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rack_ledger_links (
  id INTEGER PRIMARY KEY,
  rack_id INTEGER NOT NULL REFERENCES dry_racks(id),
  ledger_id INTEGER NOT NULL REFERENCES cut_ledgers(id),
  wet_tons REAL NOT NULL,
  UNIQUE(rack_id, ledger_id)
);

CREATE TABLE IF NOT EXISTS dry_readings (
  id INTEGER PRIMARY KEY,
  rack_id INTEGER NOT NULL REFERENCES dry_racks(id),
  seq INTEGER NOT NULL,
  moisture_pct REAL NOT NULL,
  source TEXT NOT NULL DEFAULT '手工',
  captured_at TEXT NOT NULL,
  UNIQUE(rack_id, seq)
);

CREATE TABLE IF NOT EXISTS press_machines (
  id INTEGER PRIMARY KEY,
  machine_code TEXT NOT NULL UNIQUE,
  profile_name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '空闲',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS press_shifts (
  id INTEGER PRIMARY KEY,
  shift_code TEXT NOT NULL UNIQUE,
  machine_id INTEGER NOT NULL REFERENCES press_machines(id),
  batched INTEGER NOT NULL DEFAULT 0,
  batch_token TEXT DEFAULT '',
  batched_at TEXT DEFAULT '',
  brick_count INTEGER NOT NULL DEFAULT 0,
  feed_tons REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '进行中',
  operator TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shift_rack_links (
  id INTEGER PRIMARY KEY,
  shift_id INTEGER NOT NULL REFERENCES press_shifts(id),
  rack_id INTEGER NOT NULL REFERENCES dry_racks(id),
  dry_tons REAL NOT NULL,
  UNIQUE(shift_id, rack_id)
);

CREATE TABLE IF NOT EXISTS calorific_samples (
  id INTEGER PRIMARY KEY,
  shift_id INTEGER NOT NULL REFERENCES press_shifts(id),
  seq INTEGER NOT NULL,
  mj_per_kg REAL NOT NULL,
  moisture_pct REAL NOT NULL,
  source TEXT NOT NULL DEFAULT '手工',
  captured_at TEXT NOT NULL,
  UNIQUE(shift_id, seq)
);

CREATE TABLE IF NOT EXISTS calorific_certs (
  id INTEGER PRIMARY KEY,
  cert_code TEXT NOT NULL UNIQUE,
  shift_id INTEGER NOT NULL REFERENCES press_shifts(id),
  grade TEXT NOT NULL,
  mj_per_kg REAL NOT NULL,
  moisture_pct REAL NOT NULL,
  is_shadow INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '正式',
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stack_pallets (
  id INTEGER PRIMARY KEY,
  stack_code TEXT NOT NULL UNIQUE,
  yard_slot TEXT NOT NULL,
  cap_tons REAL NOT NULL,
  remain_tons REAL NOT NULL,
  status TEXT NOT NULL DEFAULT '空垛',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stack_intakes (
  id INTEGER PRIMARY KEY,
  intake_code TEXT NOT NULL UNIQUE,
  stack_id INTEGER NOT NULL REFERENCES stack_pallets(id),
  cert_id INTEGER NOT NULL REFERENCES calorific_certs(id),
  tons_in REAL NOT NULL,
  is_shadow INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '正式',
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ship_dispatches (
  id INTEGER PRIMARY KEY,
  dispatch_code TEXT NOT NULL UNIQUE,
  stack_id INTEGER NOT NULL REFERENCES stack_pallets(id),
  cert_id INTEGER NOT NULL REFERENCES calorific_certs(id),
  tons_out REAL NOT NULL,
  berth TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mutex_holders (
  lock_name TEXT PRIMARY KEY,
  holder TEXT NOT NULL,
  generation INTEGER NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mutex_traces (
  id INTEGER PRIMARY KEY,
  lock_name TEXT NOT NULL,
  actor TEXT NOT NULL,
  outcome TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_journal (
  id INTEGER PRIMARY KEY,
  actor TEXT NOT NULL,
  verb TEXT NOT NULL,
  subject TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stub_calorimeter (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  linked INTEGER NOT NULL DEFAULT 0,
  last_mj_kg REAL,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS stub_moisture_meter (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  linked INTEGER NOT NULL DEFAULT 0,
  last_pct REAL,
  updated_at TEXT
);

-- 停机检修牌：挂在机台上，未摘牌禁止开启该机台正式压砖机次。
CREATE TABLE IF NOT EXISTS maint_plates (
  id INTEGER PRIMARY KEY,
  plate_code TEXT NOT NULL UNIQUE,
  machine_id INTEGER NOT NULL REFERENCES press_machines(id),
  reason TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT '挂牌',
  hung_by TEXT DEFAULT '',
  hung_at TEXT NOT NULL,
  pulled_by TEXT DEFAULT '',
  pulled_at TEXT DEFAULT ''
);

-- 机修台账：每一次挂牌 / 摘牌都作为不可变流水落账。
CREATE TABLE IF NOT EXISTS maint_log (
  id INTEGER PRIMARY KEY,
  plate_id INTEGER NOT NULL REFERENCES maint_plates(id),
  machine_id INTEGER NOT NULL REFERENCES press_machines(id),
  action TEXT NOT NULL,
  actor TEXT DEFAULT '',
  detail TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
"""


def as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None


def fetchall(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def fetchone(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> dict[str, Any] | None:
    return as_dict(conn.execute(sql, args).fetchone())


def write_journal(
    conn: sqlite3.Connection,
    actor: str,
    verb: str,
    subject: str,
    payload: dict[str, Any] | None = None,
) -> None:
    from datetime import datetime, timezone

    conn.execute(
        "INSERT INTO event_journal(actor, verb, subject, payload, created_at) VALUES (?,?,?,?,?)",
        (
            actor,
            verb,
            subject,
            json.dumps(payload or {}, ensure_ascii=False),
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    conn.commit()


def load_seed(conn: sqlite3.Connection) -> None:
    if fetchone(conn, "SELECT id FROM cut_pits LIMIT 1"):
        return
    if not SEED.is_file():
        return
    data = json.loads(SEED.read_text(encoding="utf-8"))
    for u in data.get("staff", []):
        conn.execute(
            "INSERT INTO staff_accounts(login_name, pass_hash, display, role_code) VALUES (?,?,?,?)",
            (u["login_name"], u["pass_hash"], u["display"], u["role_code"]),
        )
    for p in data.get("pits", []):
        conn.execute(
            """INSERT INTO cut_pits(pit_code, zone_name, wet_reserve_t, cleared, cleared_at, operator, note, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                p["pit_code"],
                p["zone_name"],
                p.get("wet_reserve_t", 0),
                p.get("cleared", 0),
                p.get("cleared_at", ""),
                p.get("operator", ""),
                p.get("note", ""),
                p["created_at"],
            ),
        )
    for led in data.get("ledgers", []):
        conn.execute(
            """INSERT INTO cut_ledgers(ledger_code, pit_id, wet_tons, fibre_grade, status, operator, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                led["ledger_code"],
                led["pit_id"],
                led["wet_tons"],
                led.get("fibre_grade", "混合"),
                led.get("status", "在塘"),
                led.get("operator", ""),
                led["created_at"],
            ),
        )
    for m in data.get("machines", []):
        conn.execute(
            """INSERT INTO press_machines(machine_code, profile_name, status, updated_at)
               VALUES (?,?,?,?)""",
            (
                m["machine_code"],
                m["profile_name"],
                m.get("status", "空闲"),
                m["updated_at"],
            ),
        )
    for s in data.get("stacks", []):
        conn.execute(
            """INSERT INTO stack_pallets(stack_code, yard_slot, cap_tons, remain_tons, status, updated_at)
               VALUES (?,?,?,?,?,?)""",
            (
                s["stack_code"],
                s["yard_slot"],
                s["cap_tons"],
                s.get("remain_tons", 0),
                s.get("status", "空垛"),
                s["updated_at"],
            ),
        )
    for r in data.get("racks", []):
        conn.execute(
            """INSERT INTO dry_racks(rack_code, drying_mode, target_moisture, closed, closed_at, avg_moisture,
                 operator, note, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                r["rack_code"],
                r.get("drying_mode", "露天条架"),
                r.get("target_moisture", 35),
                r.get("closed", 0),
                r.get("closed_at", ""),
                r.get("avg_moisture"),
                r.get("operator", ""),
                r.get("note", ""),
                r["created_at"],
            ),
        )
    for pl in data.get("plates", []):
        conn.execute(
            """INSERT INTO maint_plates(plate_code, machine_id, reason, status, hung_by, hung_at,
                 pulled_by, pulled_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                pl["plate_code"],
                pl["machine_id"],
                pl.get("reason", ""),
                pl.get("status", "挂牌"),
                pl.get("hung_by", ""),
                pl["hung_at"],
                pl.get("pulled_by", ""),
                pl.get("pulled_at", ""),
            ),
        )
    for lg in data.get("maint_log", []):
        conn.execute(
            """INSERT INTO maint_log(plate_id, machine_id, action, actor, detail, created_at)
               VALUES (?,?,?,?,?,?)""",
            (
                lg["plate_id"],
                lg["machine_id"],
                lg["action"],
                lg.get("actor", ""),
                lg.get("detail", ""),
                lg["created_at"],
            ),
        )
    conn.execute(
        "INSERT OR IGNORE INTO stub_calorimeter(id, linked, last_mj_kg, updated_at) VALUES (1,0,NULL,NULL)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO stub_moisture_meter(id, linked, last_pct, updated_at) VALUES (1,0,NULL,NULL)"
    )
    conn.commit()


def ensure_incident_plate(conn: sqlite3.Connection) -> None:
    """把 peatbriq-15 事故现场作为数据钉住：BRK-03 的停机检修牌保持未摘。

    对已播种过的库也生效（load_seed 会早退），保证现场不会被「洗白」。
    """
    if not SEED.is_file():
        return
    data = json.loads(SEED.read_text(encoding="utf-8"))
    incident = next(
        (pl for pl in data.get("plates", []) if pl.get("status") == "挂牌"),
        None,
    )
    if not incident:
        return
    exists = fetchone(
        conn,
        "SELECT id FROM maint_plates WHERE plate_code=?",
        (incident["plate_code"],),
    )
    if exists:
        return
    machine = fetchone(
        conn,
        "SELECT id FROM press_machines WHERE machine_code=?",
        ("BRK-03",),
    )
    machine_id = machine["id"] if machine else 1
    conn.execute(
        """INSERT INTO maint_plates(plate_code, machine_id, reason, status, hung_by, hung_at,
             pulled_by, pulled_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            incident["plate_code"],
            machine_id,
            incident.get("reason", ""),
            "挂牌",
            incident.get("hung_by", ""),
            incident.get("hung_at", ""),
            "",
            "",
        ),
    )
    conn.execute(
        """INSERT INTO maint_log(plate_id, machine_id, action, actor, detail, created_at)
           SELECT id, machine_id, '挂牌', ?, ?, ? FROM maint_plates WHERE plate_code=?""",
        (
            incident.get("hung_by", ""),
            "peatbriq-15 停机检修挂牌，未摘",
            incident.get("hung_at", ""),
            incident["plate_code"],
        ),
    )
    conn.commit()


def bootstrap(path: Path | None = None) -> sqlite3.Connection:
    conn = open_db(path)
    init_schema(conn)
    load_seed(conn)
    ensure_incident_plate(conn)
    return conn