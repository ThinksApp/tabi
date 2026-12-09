"""Reglas determinísticas de antigüedad de deuda.

Mismos cortes que `riesgo_por_dias` del SmartMetrics360 actual (api/main.py):
<=0 Controlado, 1-30 Bajo, 31-60 Medio, 61-90 Alto, >90 Crítico.
"""

BUCKETS = ("AL_DIA", "1-30", "31-60", "61-90", ">90")
RISK_BY_BUCKET = {"AL_DIA": "Controlado", "1-30": "Bajo", "31-60": "Medio", "61-90": "Alto", ">90": "Crítico"}


def bucket_for(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "AL_DIA"
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    if days_overdue <= 90:
        return "61-90"
    return ">90"


# La misma regla en SQL, para calcular en la base sin traer filas a Python.
BUCKET_SQL = """CASE
  WHEN {d} <= 0 THEN 'AL_DIA'
  WHEN {d} <= 30 THEN '1-30'
  WHEN {d} <= 60 THEN '31-60'
  WHEN {d} <= 90 THEN '61-90'
  ELSE '>90' END"""
