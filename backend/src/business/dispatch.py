"""Select distinct high-mass operating windows and validate recorded phase hits.

复验判定在原门槛（总体 ≥65%、每批 ≥50%、与模型概率差 ≤25pp）之上，
对四舍五入到整度的角度按其原始角度的全部可能取值做区间复算，产出
“稳过可签 / 稳不达送故障组 / 待精读”三态结论。
"""
from src.business.rounding import (
    ROUNDING_POLICY,
    evaluate_observation,
    triage_frame,
)

# 旧口径常量保留导出，供算法与测试引用（门槛的权威实现见 rounding.gate_checks）。
MIN_HOLDOUT = 0.65
MAX_COVERAGE_SHIFT = 0.25
MIN_BATCH_RATE = 0.5


def frame_card(frame, batches, windows, model, recheck_rows=None):
    """构造一台绕线架的结果行与下游卡片。

    ``batches`` 为该架复验 :class:`ReelRun` 列表（决定批号顺序与样本数）；
    ``recheck_rows`` 为带 ``sample_id`` 的原始 CSV 行（含取整/精读标记）。
    缺省时按批内角度构造精确观测，保持旧调用方式可用。
    """
    mass = sum(window.mass for window in windows)
    batch_names = [batch.batch for batch in batches]
    total = sum(len(batch.angles) for batch in batches)

    observations = []
    if recheck_rows is not None:
        rows_by_batch = {}
        for row in recheck_rows:
            rows_by_batch.setdefault(row["batch"], []).append(row)
        for batch in batches:
            for row in sorted(rows_by_batch.get(batch.batch, []), key=lambda item: item["sample_id"]):
                observations.append(evaluate_observation(row, windows))
    else:
        from src.business.rounding import classify_exact, ObservationEval

        for batch in batches:
            for index, angle in enumerate(batch.angles):
                state = classify_exact(angle, windows)
                hit = 1 if state == "hit" else 0
                observations.append(ObservationEval(
                    sample_id=f"{batch.batch}-{index + 1:02d}", batch=batch.batch,
                    frame=frame, recorded_deg=angle, effective_deg=angle,
                    rounded=False, precision_applied=False, state=state,
                    hit_low=hit, hit_high=hit, nominal_hit=hit,
                ))

    triage = triage_frame(
        windows=windows, mass=mass, observations=observations, batch_names=batch_names
    )
    primary = windows[0] if windows else None
    row = {
        "sample_id": frame,
        "windows": len(windows),
        "mass": round(mass, 6),
        "blind_share": triage["blind_share"],
        "blind_count": total,
        "primary_center": primary.center if primary else None,
        "primary_wraps": primary.wraps if primary else False,
        "decision": triage["decision"],
        "reason": triage["reason"],
        # —— 取整区间复验新增的可复算字段 ——
        "verdict": triage["verdict"],
        "stable_pass": triage["verdict"] == "stable_pass",
        "blind_share_low": triage["blind_share_low"],
        "blind_share_high": triage["blind_share_high"],
        "blind_hits_low": triage["blind_hits_low"],
        "blind_hits_high": triage["blind_hits_high"],
        "rounded_count": triage["rounded_count"],
        "uncertain_count": triage["uncertain_count"],
        "precision_applied_count": triage["precision_applied_count"],
    }
    card = {
        **row,
        "windows_detail": [window.report() for window in windows],
        "by_batch": triage["by_batch"],
        "phase_grid": [
            {"phase_deg": angle, "density_per_radian": round(float(model.pdf(angle)), 6)}
            for angle in range(0, 360, 10)
        ],
        "rounding_policy": ROUNDING_POLICY,
        "uncertainty": {
            "rule": ROUNDING_POLICY["rule"],
            "interval": ROUNDING_POLICY["interval"],
            "half_width_deg": ROUNDING_POLICY["half_width_deg"],
            "thresholds": ROUNDING_POLICY["thresholds"],
            "model_mass": round(mass, 6),
            "overall": {
                "size": triage["total"],
                "nominal_coverage": triage["blind_share"],
                "coverage_low": triage["blind_share_low"],
                "coverage_high": triage["blind_share_high"],
                "nominal_hits": triage["blind_hits_nominal"],
                "guaranteed_hits": triage["blind_hits_low"],
                "possible_hits": triage["blind_hits_high"],
                "rounded": triage["rounded_count"],
                "uncertain": triage["uncertain_count"],
                "precision_applied": triage["precision_applied_count"],
            },
            "batches": triage["by_batch"],
            "observations": triage["observations"],
            "gate_checks": triage["gate_detail"],
        },
    }
    return row, card
