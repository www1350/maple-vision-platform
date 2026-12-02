"""Manual BOSS/channel timestamps in the active workbench workspace."""

from collections.abc import Callable
from time import time
from typing import Annotated, Any
from unicodedata import category

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .workbench import Workbench


class BossTimerInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    boss: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    channel: Annotated[int, Field(ge=1, le=9999)]
    interval_seconds: Annotated[int, Field(ge=1, le=31_536_000)] | None = None

    @field_validator("boss")
    @classmethod
    def printable_name(cls, value: str) -> str:
        if any(
            category(character).startswith("C") or category(character) in {"Zl", "Zp"}
            for character in value
        ):
            raise ValueError("BOSS 名称中含有不可显示的字符")
        return value


def register_boss_timer(api: FastAPI, manager: Callable[[], Workbench]) -> None:
    @api.get("/api/player-tools/boss-timer")
    def history(before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None) -> dict[str, Any]:
        with manager().db() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='boss_timer_records'"
            ).fetchone():
                return {"records": [], "next_before": None}
            rows = db.execute(
                "SELECT rowid AS sequence,* FROM boss_timer_records "
                "WHERE (? IS NULL OR rowid < ?) ORDER BY rowid DESC LIMIT 31",
                (before, before),
            ).fetchall()
        return {
            "records": [dict(row) for row in rows[:30]],
            "next_before": rows[29]["sequence"] if len(rows) > 30 else None,
        }

    @api.post("/api/player-tools/boss-timer")
    def record(data: BossTimerInput) -> dict[str, Any]:
        with manager().db() as db:
            db.execute("BEGIN IMMEDIATE")
            # Existing unopened workspaces keep their original schema. The
            # manager also recognizes this optional table when preserving snapshots.
            db.execute(
                "CREATE TABLE IF NOT EXISTS boss_timer_records (id TEXT PRIMARY KEY, "
                "boss TEXT NOT NULL, channel INTEGER NOT NULL, recorded_at INTEGER NOT NULL, "
                "interval_seconds INTEGER)"
            )
            query = "SELECT rowid AS sequence,* FROM boss_timer_records WHERE id=?"
            row = db.execute(query, (data.id,)).fetchone()
            values = (data.boss, data.channel, data.interval_seconds)
            if row is not None:
                if (row["boss"], row["channel"], row["interval_seconds"]) != values:
                    raise HTTPException(409, "该登记编号已用于另一条记录")
            else:
                db.execute(
                    "INSERT INTO boss_timer_records (id,boss,channel,interval_seconds,recorded_at)"
                    " VALUES (?,?,?,?,?)",
                    (data.id, *values, int(time())),
                )
                row = db.execute(query, (data.id,)).fetchone()
        return dict(row)
