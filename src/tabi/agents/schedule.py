"""Programación diaria simple. Formato admitido de schedule_cron: "M H * * *" (hora local del tenant)."""

import re
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

DAILY = re.compile(r"^(\d{1,2}) (\d{1,2}) \* \* \*$")


def parse_daily(cron: str) -> time:
    m = DAILY.fullmatch(cron.strip())
    if not m or int(m.group(1)) > 59 or int(m.group(2)) > 23:
        raise ValueError(f"schedule_cron no admitido (solo 'M H * * *'): {cron!r}")
    return time(int(m.group(2)), int(m.group(1)))


def is_due(conn: Connection, agent_code: str, now: datetime | None = None) -> bool:
    """True si ya pasó la hora programada de hoy (hora local) y hoy no hubo ejecución programada."""
    now = now or datetime.now(timezone.utc)
    row = conn.execute(text("""
        SELECT i.agent_instance_id, i.schedule_cron, t.timezone
          FROM tabi.agent_instances i JOIN tabi.tenants t USING (tenant_id)
         WHERE i.agent_code = :c AND i.status = 'active'
    """), {"c": agent_code}).mappings().first()
    if row is None:
        return False
    tz = ZoneInfo(row["timezone"])
    local = now.astimezone(tz)
    if local.time() < parse_daily(row["schedule_cron"]):
        return False
    day_start = datetime.combine(local.date(), time(0), tzinfo=tz)
    done = conn.execute(text("""
        SELECT 1 FROM tabi.agent_runs
         WHERE agent_instance_id = :i AND trigger = 'schedule' AND queued_at >= :d LIMIT 1
    """), {"i": row["agent_instance_id"], "d": day_start}).first()
    return done is None


def has_queued(conn: Connection, agent_code: str) -> bool:
    return conn.execute(text("""
        SELECT 1 FROM tabi.agent_runs r JOIN tabi.agent_instances i USING (agent_instance_id)
         WHERE i.agent_code = :c AND r.status = 'queued' LIMIT 1
    """), {"c": agent_code}).first() is not None
