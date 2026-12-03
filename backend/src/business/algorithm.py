from platform import python_version

import numpy
import scipy

from .density import CONCENTRATION, CircularDensity
from .dispatch import frame_card
from .observations import group_angles
from .rounding import (
    DECISION_FAULT,
    DECISION_PENDING,
    DECISION_SIGN,
    ROUNDING_POLICY,
    VERDICT_AWAIT_PRECISION,
    VERDICT_NO_WINDOWS,
    VERDICT_STABLE_FAIL,
    VERDICT_STABLE_PASS,
)
from .windows import find_windows
from src.utils.csv_data import digest

ALGORITHM_VERSION = "spool-phase-v2-rounding"


def build_evidence(rows, parameter, dataset_checksum=None):
    """构造可复算当时结论的证据包：口径、参数、版本与输入指纹。"""
    return {
        "schema": "spool-phase-evidence/v2",
        "algorithm_version": ALGORITHM_VERSION,
        "window_width_deg": parameter,
        "reference_fit": {
            "model": "equal-weight circular von Mises kernels",
            "concentration": CONCENTRATION,
            "normalizer": "2*pi*I0(64)",
            "grid_step_deg": 1,
            "min_window_mass": 0.12,
            "max_windows": 3,
            "center_search": "0..359 integer centers; arc width equals window_width",
        },
        "thresholds": dict(ROUNDING_POLICY["thresholds"]),
        "rounding": {
            key: value for key, value in ROUNDING_POLICY.items()
            if key in ("rule", "interval", "half_width_deg", "circle_deg", "decision")
        },
        "versions": {
            "python": python_version(),
            "numpy": numpy.__version__,
            "scipy": scipy.__version__,
        },
        "dataset_checksum": dataset_checksum,
        "effective_input_checksum": digest(rows),
        "note": "结果为计算完成时刻的不可变快照；补录精读写入原数据版本的精读台账，"
                "不改动本快照。凭本证据中的窗口、区间界与门槛可复算每台架当时结论。",
    }


def analyze(rows, parameter, dataset_checksum=None):
    output = []
    cards = []
    for frame, groups in sorted(group_angles(rows).items()):
        training = [angle for batch in groups["参考"] for angle in batch.angles]
        model = CircularDensity(training)
        windows = find_windows(model, parameter)
        recheck_rows = [row for row in rows if row["frame"] == frame and row["split"] == "复验"]
        row, card = frame_card(frame, groups["复验"], windows, model, recheck_rows=recheck_rows)
        output.append(row)
        cards.append(card)

    counts = {
        VERDICT_STABLE_PASS: sum(row["verdict"] == VERDICT_STABLE_PASS for row in output),
        VERDICT_STABLE_FAIL: sum(row["verdict"] == VERDICT_STABLE_FAIL for row in output),
        VERDICT_AWAIT_PRECISION: sum(row["verdict"] == VERDICT_AWAIT_PRECISION for row in output),
        VERDICT_NO_WINDOWS: sum(row["verdict"] == VERDICT_NO_WINDOWS for row in output),
    }
    pending = counts[VERDICT_AWAIT_PRECISION]
    fault = counts[VERDICT_STABLE_FAIL]
    passed = counts[VERDICT_STABLE_PASS]
    uncertain_readings = sum(row["uncertain_count"] for row in output)
    rounded_readings = sum(row["rounded_count"] for row in output)

    return {
        "summary": f"{len(output)} 台绕线架，{passed} 台进入复验窗口签发。",
        "triage_summary": (
            f"稳过可签 {passed} 台；送故障组 {fault} 台；待精读 {pending} 台；"
            f"取整测次 {rounded_readings} 条，其中窗边不确定 {uncertain_readings} 条。"
        ),
        "rows": output,
        "metrics": [
            {"label": "von Mises 核浓度", "value": CONCENTRATION},
            {"label": "绕线架", "value": len(output)},
            {"label": "待签绕线架", "value": passed},
            {"label": "首选窗口跨零的绕线架", "value": sum(row["primary_wraps"] for row in output)},
            {"label": "待精读绕线架", "value": pending},
            {"label": "送故障组绕线架", "value": fault},
            {"label": "窗边不确定测次", "value": uncertain_readings},
        ],
        "notes": [
            "角度根据编码器原点计量；0° 与 360° 代表同一相位。",
            "窗口供复验班安排测次，模型来自模拟试验，不能作为绕线架控制器的运行参数。",
            "整度记录按四舍五入区间 [r-0.5, r+0.5) 展开；所有可能取值都达门槛才签发，"
            "所有取值都不达送故障组，其余补回精读后归原测次判定。",
        ],
        "cards": cards,
        "window_width": parameter,
        "triage": {
            "decisions": {
                DECISION_SIGN: passed,
                DECISION_FAULT: fault,
                DECISION_PENDING: pending,
            },
            "verdicts": counts,
            "rounded_readings": rounded_readings,
            "uncertain_readings": uncertain_readings,
        },
        "evidence": build_evidence(rows, parameter, dataset_checksum),
    }
