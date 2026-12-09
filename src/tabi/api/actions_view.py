"""Representación de una acción según contracts/action.v1.schema.json."""

from sqlalchemy import Connection, text

PRIORITY = {"CRITICAL": "ALTA", "HIGH": "ALTA", "MEDIUM": "MEDIA", "LOW": "BAJA"}

SELECT_ACTIONS = """
SELECT a.action_id, a.action_key, a.tenant_id, a.finding_id, a.action_template, a.kind, a.external_effect,
       a.status, a.autonomy_level, a.requires_approval, a.owner_email, a.due_date, a.payload,
       a.external_system, a.external_task_id, a.external_project_id, a.version, a.updated_at,
       f.severity, f.impact_potential, f.impact_estimated, f.currency
  FROM tabi.actions a JOIN tabi.findings f USING (finding_id)
"""


def to_contract(r, base_url: str) -> dict:
    p = r["payload"]
    return {
        "action_id": str(r["action_id"]), "action_key": r["action_key"], "tenant_id": r["tenant_id"],
        "finding_id": str(r["finding_id"]), "action_template": r["action_template"], "kind": r["kind"],
        "external_effect": r["external_effect"], "title": p["title"][:150], "description": p["description"][:4000],
        "priority": PRIORITY[p.get("severity", r["severity"])], "status": r["status"],
        "autonomy_level": r["autonomy_level"], "requires_approval": r["requires_approval"],
        "owner": {"name": r["owner_email"].split("@")[0], "email": r["owner_email"]},
        "due_date": r["due_date"].isoformat(),
        "impact": {"potential": float(r["impact_potential"] or 0), "estimated": float(r["impact_estimated"] or 0),
                   "currency": r["currency"]},
        "links": {"finding_explain_url": f"{base_url.rstrip('/')}/v1/admin/findings/{r['finding_id']}/explain",
                  "evidence_summary": list(p.get("evidence_refs", []))[:20]},
        "external_ref": ({"system": r["external_system"], "task_id": r["external_task_id"],
                          "project_id": r["external_project_id"]} if r["external_task_id"] else None),
        "version": r["version"], "updated_at": r["updated_at"].isoformat(),
    }


def load_action(conn: Connection, action_id: str, for_update: bool = False):
    sql = SELECT_ACTIONS + " WHERE a.action_id = :a" + (" FOR UPDATE OF a" if for_update else "")
    return conn.execute(text(sql), {"a": action_id}).mappings().first()
