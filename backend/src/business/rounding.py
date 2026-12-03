"""Whole-degree rounding uncertainty for recheck phases.

复验班拿到的部分编码器相位被四舍五入到整度（例如记录 ``336``）。按
四舍五入规则，其原始角度可能是区间 ``[r - 0.5, r + 0.5)`` 内的任意值
（恰好落在 ``r + 0.5`` 时进位到 ``r + 1``）。角度一旦贴近复验窗边缘，
单次“命中/未命中”就不能只按记录值判定。

本模块把每条取整测次展开为周期弧段区间，对照参考批拟合出的窗口并集，
给出三种确定程度：

- ``guaranteed_hit``  区间内所有可能取值都在窗内（稳命中）；
- ``guaranteed_miss`` 区间内所有可能取值都在窗外（稳未命中）；
- ``uncertain``        区间跨过窗口边缘，命中与否取决于未补回的精读值。

精确角度（含已补回的精读）退化为单点，沿用窗口既有的包含约定。
"""
from dataclasses import dataclass, field
from math import floor

ROUND_HALF_WIDTH_DEG = 0.5
FULL_CIRCLE_DEG = 360.0
EPS = 1e-9

# 与 src/business/dispatch.py 的“原门槛”保持同一口径。
MIN_HOLDOUT = 0.65
MIN_BATCH_RATE = 0.5
MAX_MASS_GAP = 0.25

STATE_EXACT_HIT = "hit"
STATE_EXACT_MISS = "miss"
STATE_GUARANTEED_HIT = "guaranteed_hit"
STATE_GUARANTEED_MISS = "guaranteed_miss"
STATE_UNCERTAIN = "uncertain"

VERDICT_STABLE_PASS = "stable_pass"
VERDICT_STABLE_FAIL = "stable_fail"
VERDICT_AWAIT_PRECISION = "await_precision"
VERDICT_NO_WINDOWS = "no_windows"

DECISION_SIGN = "待签复验窗口"
DECISION_FAULT = "复验故障组"
DECISION_PENDING = "待精读"
DECISION_REFIT = "重采基准"

ROUNDING_POLICY = {
    "rule": "四舍五入到整度（round half up）",
    "interval": "[r-0.5, r+0.5)",
    "half_width_deg": ROUND_HALF_WIDTH_DEG,
    "circle_deg": FULL_CIRCLE_DEG,
    "thresholds": {
        "min_overall_coverage": MIN_HOLDOUT,
        "min_batch_coverage": MIN_BATCH_RATE,
        "max_vs_model_mass_gap": MAX_MASS_GAP,
    },
    "decision": {
        "stable_pass": "所有可能取值下总体、单批命中率与模型概率差均达原门槛",
        "stable_fail": "所有可能取值下至少一项原门槛都无法达到",
        "await_precision": "存在窗边取整测次，最好/最坏取值结论不一致，等待精读补录",
    },
}


def round_half_up_deg(value):
    """四舍五入到最近整数度（0.5 向上进位），返回整数。"""
    return int(floor(float(value) + 0.5))


def normalize_deg(value):
    """把角度归一到 [0, 360)；360 与 0 同一点。"""
    return float(value) % FULL_CIRCLE_DEG


def rounding_arcs(rounded_deg):
    """返回取整记录值对应的全部可能原始角度弧段。

    每个弧段为 ``(start_deg, length_deg)``，坐标落在 ``[0, 360)`` 内、
    沿角度增大方向。零位附近（记录 0 或 360）会拆成两段。
    """
    r = int(round_half_up_deg(float(rounded_deg))) % int(FULL_CIRCLE_DEG)
    low = r - ROUND_HALF_WIDTH_DEG
    high = r + ROUND_HALF_WIDTH_DEG
    if low < 0:
        return [(FULL_CIRCLE_DEG + low, -low), (0.0, high)]
    if high > FULL_CIRCLE_DEG:
        return [(low, FULL_CIRCLE_DEG - low), (0.0, high - FULL_CIRCLE_DEG)]
    return [(low, high - low)]


def arcs_to_intervals(arcs):
    """把 ``(start, length)`` 弧段转成线性区间 ``(a, b)``。"""
    return [(start, start + length) for start, length in arcs]


def _window_copy_intervals(windows):
    """把周期窗口展开为实数轴上 ±360 平移的线性区间集合。"""
    intervals = []
    for window in windows:
        start = float(window.start)
        end = start + float(window.width)
        for shift in (-FULL_CIRCLE_DEG, 0.0, FULL_CIRCLE_DEG):
            intervals.append((start + shift, end + shift))
    return intervals


def _merged_covered_length(piece, window_intervals):
    """计算线性区间 piece 被窗口区间并集覆盖的长度，以及是否贴住窗口边缘。"""
    a, b = piece
    overlaps = []
    touches_edge = False
    for lo, hi in window_intervals:
        left = max(a, lo)
        right = min(b, hi)
        if right - left > EPS:
            overlaps.append((left, right))
        if (a - EPS <= lo <= b + EPS) or (a - EPS <= hi <= b + EPS):
            touches_edge = True
    if not overlaps:
        return 0.0, touches_edge
    overlaps.sort()
    total = 0.0
    cur_l, cur_r = overlaps[0]
    for left, right in overlaps[1:]:
        if left <= cur_r + EPS:
            cur_r = max(cur_r, right)
        else:
            total += cur_r - cur_l
            cur_l, cur_r = left, right
    total += cur_r - cur_l
    return total, touches_edge


def classify_rounded(rounded_deg, windows):
    """判定一条取整测次相对窗口并集的确定状态。

    返回 ``(state, arcs, crossed_edges)``；``crossed_edges`` 给出区间内
    遇到的窗口边缘角度（归一到 [0,360)，去重排序），便于证据复算。
    """
    arcs = rounding_arcs(rounded_deg)
    pieces = arcs_to_intervals(arcs)
    window_intervals = _window_copy_intervals(windows)
    total_length = sum(b - a for a, b in pieces)
    covered = 0.0
    edge_points = set()
    for window in windows:
        edge_points.add(round(normalize_deg(window.start), 6))
        edge_points.add(round(normalize_deg(window.end), 6))
    boundary_inside = False
    for piece in pieces:
        covered_len, touches = _merged_covered_length(piece, window_intervals)
        covered += covered_len
        boundary_inside = boundary_inside or touches
        a, b = piece
        for edge in edge_points:
            # 边缘在该弧段的闭区间内（含端点相切）。
            if a - EPS <= edge <= b + EPS or a - EPS <= edge + 360 <= b + EPS \
                    or a - EPS <= edge - 360 <= b + EPS:
                boundary_inside = True
    crossed = sorted(
        edge for edge in edge_points
        if any(a - EPS <= edge <= b + EPS for a, b in pieces)
    )
    if covered >= total_length - EPS:
        state = STATE_GUARANTEED_HIT
    elif covered <= EPS:
        # 仅在包含约定的边缘点相切时，按“窗边拿不准”处理。
        state = STATE_UNCERTAIN if boundary_inside else STATE_GUARANTEED_MISS
    else:
        state = STATE_UNCERTAIN
    return state, [{"start_deg": round(s, 6), "length_deg": round(length, 6)}
                   for s, length in arcs], crossed


def classify_exact(angle, windows):
    """精确角度（未取整或已补精读）的命中状态，沿用窗口包含约定。"""
    return STATE_EXACT_HIT if any(window.contains(float(angle)) for window in windows) else STATE_EXACT_MISS


@dataclass
class ObservationEval:
    sample_id: str
    batch: str
    frame: str
    recorded_deg: float
    effective_deg: float
    rounded: bool
    precision_applied: bool
    state: str
    hit_low: int
    hit_high: int
    nominal_hit: int = 0
    interval: list = field(default_factory=list)
    crossed_edges: list = field(default_factory=list)

    def evidence(self):
        return {
            "sample_id": self.sample_id,
            "batch": self.batch,
            "recorded_deg": round(float(self.recorded_deg), 6),
            "effective_deg": round(float(self.effective_deg), 6),
            "rounded": self.rounded,
            "precision_applied": self.precision_applied,
            "state": self.state,
            "nominal_hit": self.nominal_hit,
            "hit_low": self.hit_low,
            "hit_high": self.hit_high,
            "rounding_interval": self.interval,
            "crossed_edges_deg": self.crossed_edges,
        }


def evaluate_observation(row, windows):
    """把一条 CSV 行评估为 :class:`ObservationEval`。

    行内约定：``phase_deg`` 为当前生效角度（补录精读后已替换为精确值，
    原值保留在 ``recorded_phase_deg``）；``rounded`` 显式标记或整度值
    自动识别为取整。
    """
    sample_id = row["sample_id"]
    batch = row["batch"]
    frame = row["frame"]
    recorded = float(row.get("recorded_phase_deg", row["phase_deg"]))
    effective = float(row["phase_deg"])
    precision_applied = bool(row.get("precision_applied"))
    explicit_rounded = row.get("_rounded")
    if explicit_rounded is None:
        rounded = is_rounded_reading(row)
    else:
        rounded = bool(explicit_rounded)

    nominal = 1 if any(window.contains(recorded) for window in windows) else 0

    if precision_applied or not rounded:
        state = classify_exact(effective, windows)
        hit = 1 if state == STATE_EXACT_HIT else 0
        return ObservationEval(sample_id, batch, frame, recorded, effective,
                               False, precision_applied, state, hit, hit, nominal)

    state, interval, crossed = classify_rounded(recorded, windows)
    if state == STATE_GUARANTEED_HIT:
        low = high = 1
    elif state == STATE_GUARANTEED_MISS:
        low = high = 0
    else:
        low, high = 0, 1
    return ObservationEval(sample_id, batch, frame, recorded, effective,
                           True, False, state, low, high, nominal, interval, crossed)


def _truthy_marker(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y", "是", "对", "取整", "rounded", "round", "integer", "整度", "四舍五入"):
        return True
    if text in ("0", "false", "no", "n", "否", "精确", "精准", "精读", "exact", "precise", "precision"):
        return False
    if "取整" in text or "rounded" in text or text == "round":
        return True
    if "精确" in text or "精读" in text or "exact" in text or "precise" in text:
        return False
    return None


def is_rounded_reading(row):
    """识别一条复验记录是否为整度取整值。

    优先看显式标记列（解析时保存在 ``markers`` 或 ``_rounded``）；否则
    按“复验组中恰好为整数度的记录”自动识别——演示种子的精确角度均带
    小数，不受影响。
    """
    for key in ("_rounded", "rounded", "is_rounded", "angle_rounded", "phase_rounded"):
        if key in row:
            flag = _truthy_marker(row[key])
            if flag is not None:
                return flag
    markers = row.get("markers")
    if isinstance(markers, dict):
        for key, value in markers.items():
            norm = str(key).strip().lower()
            if norm in ("rounded", "is_rounded", "rounding", "angle_rounded",
                        "phase_rounded", "round", "是否取整", "取整", "角度取整"):
                flag = _truthy_marker(value)
                if flag is not None:
                    return flag
            if norm in ("angle_precision", "phase_precision", "precision",
                        "角度精度", "相位精度", "精度"):
                flag = _truthy_marker(value)
                if flag is not None:
                    return flag
    if row.get("split") != "复验":
        return False
    value = float(row["phase_deg"])
    return abs(value - round(value)) <= EPS


def rate(hits, total):
    return hits / total if total else 0.0


def gate_checks(overall_low, overall_high, batch_bounds, mass):
    """按原门槛对最坏/最好取值做判定。

    ``batch_bounds`` 为每个复验批的 ``(low, high, size)`` 列表。返回
    ``(conservative_passes, optimistic_passes, detail)``：

    - 保守口径取各指标下界；概率差门槛要求整个可能区间都落在
      ``[mass-0.25, mass+0.25]`` 内；
    - 乐观口径取各指标上界；概率差只要存在某个可能值落在容差带内即可。
    """
    cons_overall_ok = overall_low >= MIN_HOLDOUT - EPS
    cons_batch_ok = all(low >= MIN_BATCH_RATE - EPS for low, _high, _size in batch_bounds)
    cons_pd_ok = (
        overall_low >= mass - MAX_MASS_GAP - EPS
        and overall_high <= mass + MAX_MASS_GAP + EPS
    )
    if not cons_overall_ok:
        cons_reason = "最坏取值下总体命中率低于 65%"
    elif not cons_batch_ok:
        cons_reason = "最坏取值下存在复验批命中率低于 50%"
    elif not cons_pd_ok:
        cons_reason = "所有可能取值中存在命中率与模型概率之差超过 25 个百分点"
    else:
        cons_reason = ""
    cons_ok = cons_overall_ok and cons_batch_ok and cons_pd_ok

    opt_overall_ok = overall_high >= MIN_HOLDOUT - EPS
    opt_batch_ok = all(high >= MIN_BATCH_RATE - EPS for _low, high, _size in batch_bounds)
    opt_pd_ok = (
        overall_high >= mass - MAX_MASS_GAP - EPS
        and overall_low <= mass + MAX_MASS_GAP + EPS
    )
    if not opt_overall_ok:
        opt_reason = "即使取最有利原值，总体命中率仍低于 65%"
    elif not opt_batch_ok:
        opt_reason = "即使取最有利原值，仍有复验批命中率低于 50%"
    elif not opt_pd_ok:
        opt_reason = "即使取最有利原值，命中率与模型概率之差仍超过 25 个百分点"
    else:
        opt_reason = ""
    opt_ok = opt_overall_ok and opt_batch_ok and opt_pd_ok
    return cons_ok, opt_ok, {
        "conservative_reason": cons_reason,
        "optimistic_reason": opt_reason,
        "probability_band": [round(mass - MAX_MASS_GAP, 6), round(mass + MAX_MASS_GAP, 6)],
    }


def triage_frame(*, windows, mass, observations, batch_names):
    """汇总一台绕线架的全部复验测次并给出三态结论。

    参数 ``observations`` 为 :class:`ObservationEval` 列表（仅限该架复验），
    ``batch_names`` 为期望的批号顺序。返回可直接入结果的字典。
    """
    total = len(observations)
    guaranteed_hits = sum(o.hit_low for o in observations)
    possible_hits = sum(o.hit_high for o in observations)
    rounded_count = sum(1 for o in observations if o.rounded)
    uncertain_count = sum(1 for o in observations if o.state == STATE_UNCERTAIN)
    precise_count = sum(1 for o in observations if o.precision_applied)

    by_batch = []
    batch_bounds = []
    for batch in batch_names:
        items = [o for o in observations if o.batch == batch]
        size = len(items)
        low_hits = sum(o.hit_low for o in items)
        high_hits = sum(o.hit_high for o in items)
        nominal_hits = sum(o.nominal_hit for o in items)
        low = rate(low_hits, size)
        high = rate(high_hits, size)
        nominal = rate(nominal_hits, size)
        by_batch.append({
            "batch": batch,
            "size": size,
            "coverage": round(nominal, 6),
            "coverage_low": round(low, 6),
            "coverage_high": round(high, 6),
            "guaranteed_hits": low_hits,
            "possible_hits": high_hits,
            "nominal_hits": nominal_hits,
            "rounded": sum(1 for o in items if o.rounded),
            "uncertain": sum(1 for o in items if o.state == STATE_UNCERTAIN),
            "precision_applied": sum(1 for o in items if o.precision_applied),
        })
        batch_bounds.append((low, high, size))

    overall_low = rate(guaranteed_hits, total)
    overall_high = rate(possible_hits, total)
    nominal_hits_total = sum(o.nominal_hit for o in observations)
    overall_nominal = rate(nominal_hits_total, total)

    if not windows:
        verdict = VERDICT_NO_WINDOWS
        decision = DECISION_REFIT
        reason = "参考组未发现达标相位窗口"
    else:
        cons_ok, opt_ok, gate_detail = gate_checks(
            overall_low, overall_high, batch_bounds, mass
        )
        if cons_ok:
            verdict = VERDICT_STABLE_PASS
            decision = DECISION_SIGN
            reason = (
                f"按取整区间所有可能原值复算，最坏命中率 {overall_low:.3f} "
                f"仍达总体≥{MIN_HOLDOUT:.0%}、单批≥{MIN_BATCH_RATE:.0%}、"
                f"概率差≤{MAX_MASS_GAP:.0%}，稳过可签。"
            )
        elif not opt_ok:
            verdict = VERDICT_STABLE_FAIL
            decision = DECISION_FAULT
            reason = (
                f"按取整区间所有可能原值复算，最好命中率也仅 {overall_high:.3f}："
                f"{gate_detail['optimistic_reason'] or gate_detail['conservative_reason']}，"
                "送故障组复验。"
            )
        else:
            verdict = VERDICT_AWAIT_PRECISION
            decision = DECISION_PENDING
            reason = (
                f"最坏命中率 {overall_low:.3f} 不达门槛而最好 {overall_high:.3f} 可达，"
                f"{uncertain_count} 条取整测次贴近窗边，补回精读后归原测次判定。"
            )

    return {
        "verdict": verdict,
        "decision": decision,
        "reason": reason,
        "total": total,
        "blind_share": round(overall_nominal, 6),
        "blind_share_low": round(overall_low, 6),
        "blind_share_high": round(overall_high, 6),
        "blind_hits_nominal": nominal_hits_total,
        "blind_hits_low": guaranteed_hits,
        "blind_hits_high": possible_hits,
        "rounded_count": rounded_count,
        "uncertain_count": uncertain_count,
        "precision_applied_count": precise_count,
        "by_batch": by_batch,
        "observations": [o.evidence() for o in observations],
        "gate_detail": gate_detail if windows else {},
    }
