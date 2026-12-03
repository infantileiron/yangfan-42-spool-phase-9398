"""精读补录台账：把精确角度归到原测次，并保证重试幂等。"""
import math

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.business.rounding import rounding_arcs, round_half_up_deg
from src.config.settings import Session
from src.models.precision import PrecisionReading
from src.services import datasets
from src.services.audit import record
from src.utils.csv_data import parse_precision_csv


def view(item: PrecisionReading) -> dict:
    return {
        "id": item.id,
        "dataset_id": item.dataset_id,
        "sample_id": item.sample_id,
        "phase_deg": item.phase_deg,
        "recorded_deg": item.recorded_deg,
        "source": item.source,
        "actor": item.actor,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def list_readings(db, dataset_id: str):
    return list(db.scalars(
        select(PrecisionReading)
        .where(PrecisionReading.dataset_id == dataset_id)
        .order_by(PrecisionReading.created_at, PrecisionReading.id)
    ))


def overlay_map(db, dataset_id: str) -> dict:
    """供计算执行器把精读覆盖到原复验行上（不改动登记的原始 CSV）。"""
    return {item.sample_id: item.phase_deg for item in list_readings(db, dataset_id)}


def _interval_text(recorded_deg: float) -> str:
    arcs = rounding_arcs(recorded_deg)
    parts = [f"{start:g}°–{start + length:g}°" for start, length in arcs]
    return "、".join(parts)


def validate_reading(dataset_rows, sample_id: str, phase_deg: float):
    """校验精读属于原数据版本且落在原整度记录的取整范围内。

    返回对应的原始行；越界一律 422 拒收。
    """
    if not isinstance(phase_deg, (int, float)) or not math.isfinite(phase_deg) \
            or phase_deg < 0 or phase_deg > 360:
        raise HTTPException(422, f"测次 {sample_id} 的精读相位应为 0–360 之间的数字。")
    original = next((row for row in dataset_rows if row["sample_id"] == sample_id), None)
    if original is None:
        raise HTTPException(422, f"测次编号 {sample_id} 不属于该数据版本；精读必须归到原测次，不能新建测次。")
    recorded = float(original["phase_deg"])
    if abs(recorded - round(recorded)) <= 1e-9:
        rounded = int(round(recorded)) % 360
        if round_half_up_deg(phase_deg) % 360 != rounded:
            raise HTTPException(422, (
                f"测次 {sample_id} 原记录为整度 {recorded:g}°（取整可能范围 {_interval_text(recorded)}），"
                f"补回精读 {phase_deg:g}° 超出取整范围，按规则拒收。"
            ))
    return original


def coerce_payload(payload) -> list[dict]:
    """兼容多种补录请求体形如：

    - ``[{"sample_id": ..., "phase_deg": ...}]``
    - ``{"readings": [...]}`` / ``{"items": [...]}`` / ``{"records": [...]}``
    - 单条 ``{"sample_id": ..., "phase_deg": ...}``
    - ``{"csv": "sample_id,phase_deg\\n..."}``
    """
    if payload is None:
        raise HTTPException(422, "请求体需要包含精读记录。")
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("csv"), str):
            return parse_precision_csv(payload["csv"])
        for key in ("readings", "items", "records", "entries", "precision_readings"):
            if isinstance(payload.get(key), list):
                raw_items = payload[key]
                break
        else:
            if "sample_id" in payload or "sample" in payload:
                raw_items = [payload]
            else:
                raise HTTPException(422, "无法识别的精读补录请求体。")
    else:
        raise HTTPException(422, "精读补录请求体格式不正确。")

    readings = []
    for index, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise HTTPException(422, f"第 {index} 条精读记录应为对象。")
        sample_id = item.get("sample_id") or item.get("sample") or item.get("测次编号") or item.get("编号")
        phase = (
            item.get("phase_deg")
            if item.get("phase_deg") is not None
            else item.get("phase") if item.get("phase") is not None
            else item.get("precise_phase_deg")
            if item.get("precise_phase_deg") is not None
            else item.get("precision_deg")
            if item.get("precision_deg") is not None
            else item.get("phase_value")
            if item.get("phase_value") is not None
            else item.get("精读相位") or item.get("精确相位") or item.get("相位")
        )
        if not sample_id or not str(sample_id).strip():
            raise HTTPException(422, f"第 {index} 条精读记录缺少 sample_id。")
        try:
            phase_value = float(phase)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, f"第 {index} 条精读记录的相位不是数字。") from exc
        readings.append({"sample_id": str(sample_id).strip(), "phase_deg": phase_value})
    if not readings:
        raise HTTPException(422, "精读补录至少需要一条记录。")
    return readings


def ingest(dataset_id: str, readings: list[dict], actor: str, source: str = "api") -> dict:
    """校验并幂等写入精读台账；同一测次重试不重复计数。"""
    with Session.begin() as db:
        dataset = datasets.require(db, dataset_id)
        summary = {"created": 0, "updated": 0, "unchanged": 0}
        views = []
        for reading in readings:
            sample_id = reading["sample_id"]
            phase = reading["phase_deg"]
            original = validate_reading(dataset.rows, sample_id, phase)
            recorded = float(original["phase_deg"])
            existing = db.scalar(select(PrecisionReading).where(
                PrecisionReading.dataset_id == dataset_id,
                PrecisionReading.sample_id == sample_id,
            ))
            if existing is None:
                record_row = PrecisionReading(
                    dataset_id=dataset_id, sample_id=sample_id, phase_deg=phase,
                    recorded_deg=recorded, source=source, actor=actor,
                )
                try:
                    with db.begin_nested():
                        db.add(record_row)
                        db.flush()
                except IntegrityError:
                    existing = db.scalar(select(PrecisionReading).where(
                        PrecisionReading.dataset_id == dataset_id,
                        PrecisionReading.sample_id == sample_id,
                    ).with_for_update())
                    if existing is None:
                        raise
                if existing is None:
                    summary["created"] += 1
                    record(db, actor, "precision_recorded", record_row.id)
                    views.append(view(record_row))
                    continue
            if abs(existing.phase_deg - phase) <= 1e-12:
                # 补录重试（相同内容）：幂等返回，不新增、不重复计数。
                summary["unchanged"] += 1
                views.append(view(existing))
                continue
            existing.phase_deg = phase
            existing.recorded_deg = recorded
            existing.source = source
            existing.actor = actor
            summary["updated"] += 1
            record(db, actor, "precision_updated", existing.id)
            views.append(view(existing))
        return {
            "dataset_id": dataset_id,
            "received": len(readings),
            **summary,
            "count": len(list_readings(db, dataset_id)),
            "readings": views,
        }
