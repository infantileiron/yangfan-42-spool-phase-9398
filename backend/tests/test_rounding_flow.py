"""整度取整不确定性 + 精读补录 + 并发签发/交接证据的端到端测试。"""
import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from random import Random

import pytest

from conftest import csv_text, process_all_runs


def build_rounding_scenario():
    """三台架覆盖三态：

    PH-SAFE  复验角全部远离窗边且在窗内 -> 最坏取值仍 100% 命中 -> 稳过可签；
    PH-FAULT 复验角全部远离窗口         -> 最好取值也 0% 命中   -> 送故障组；
    PH-EDGE  每批 12 条窗内整度 + 12 条压在 79° 窗边的整度 -> 待精读。
    参考批均为带小数的精确角度，照常拟合（窗宽 42 -> 中心 100/200）。
    """
    rng = Random(20261203)
    rows = []

    def add_frame(frame, ref_center, v1_plan, v2_plan):
        for tag in ("R1", "R2"):
            batch = f"{frame}-{tag}"
            for index in range(40):
                phase = round((ref_center + rng.gauss(0, 2.5)) % 360, 3)
                rows.append({
                    "sample_id": f"{batch}-{index + 1:02d}",
                    "frame": frame, "batch": batch, "split": "参考",
                    "phase_deg": phase,
                })
        for tag, plan in (("V1", v1_plan), ("V2", v2_plan)):
            batch = f"{frame}-{tag}"
            for index, value in enumerate(plan):
                rows.append({
                    "sample_id": f"{batch}-{index + 1:02d}",
                    "frame": frame, "batch": batch, "split": "复验",
                    "phase_deg": float(value),
                })

    add_frame("PH-SAFE", 200, [200] * 24, [201] * 24)
    add_frame("PH-FAULT", 200, [50] * 24, [51] * 24)
    edge_plan = [100] * 12 + [79] * 12
    add_frame("PH-EDGE", 100, edge_plan, list(edge_plan))
    return rows


def upload_scenario(client, headers, name="取整复验三态场景"):
    response = client.post(
        "/api/datasets",
        json={"name": name, "csv": csv_text(build_rounding_scenario())},
        headers=headers["analyst"],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # 相同内容按 SHA-256 去重；不同测试复用同一场景数据时返回已登记版本。
    return body["id"], body["checksum"], body.get("created", False)


def submit_run(client, headers, dataset_id, label="取整三态计算", parameter=42):
    response = client.post(
        "/api/runs",
        json={"dataset_id": dataset_id, "label": label, "parameter": parameter},
        headers=headers["analyst"],
    )
    assert response.status_code == 202, response.text
    return response.json()["id"]


def get_run(client, headers, run_id):
    response = client.get(f"/api/runs/{run_id}", headers=headers["analyst"])
    assert response.status_code == 200, response.text
    return response.json()


def test_rounding_interval_geometry():
    from src.business.rounding import classify_rounded, rounding_arcs
    from src.business.windows import Window

    # PH-R03 同款跨零窗：[336,360)∪[0,18]，另有 [91,133]。
    windows = [Window(357, 42, 0.718), Window(112, 42, 0.2725)]
    state, arcs, edges = classify_rounded(336, windows)
    assert state == "uncertain" and edges == [336.0]
    assert arcs == [{"start_deg": 335.5, "length_deg": 1.0}]

    assert classify_rounded(350, windows)[0] == "guaranteed_hit"
    assert classify_rounded(10, windows)[0] == "guaranteed_hit"
    assert classify_rounded(100, windows)[0] == "guaranteed_hit"
    assert classify_rounded(30, windows)[0] == "guaranteed_miss"
    assert classify_rounded(18, windows)[0] == "uncertain"  # 压在窗末端
    # 零位取整在跨零窗内：[359.5,360] 与 [0,0.5] 全部被覆盖。
    assert classify_rounded(0, windows)[0] == "guaranteed_hit"
    assert classify_rounded(360, windows)[0] == "guaranteed_hit"

    arcs0 = rounding_arcs(0)
    assert arcs0 == [(359.5, 0.5), (0.0, 0.5)]


def test_three_way_triage_precision_and_handoff_evidence(client, headers):
    dataset_id, checksum, created = upload_scenario(client, headers)
    assert created is True
    run_id = submit_run(client, headers, dataset_id)
    assert process_all_runs() == 1

    run = get_run(client, headers, run_id)
    assert run["status"] == "succeeded", run.get("error")
    result = run["result"]
    rows = {row["sample_id"]: row for row in result["rows"]}

    assert rows["PH-SAFE"]["decision"] == "待签复验窗口"
    assert rows["PH-SAFE"]["verdict"] == "stable_pass"
    assert rows["PH-SAFE"]["blind_share_low"] == 1.0
    assert rows["PH-SAFE"]["blind_share_high"] == 1.0

    assert rows["PH-FAULT"]["decision"] == "复验故障组"
    assert rows["PH-FAULT"]["verdict"] == "stable_fail"
    assert rows["PH-FAULT"]["blind_share_high"] == 0.0

    edge = rows["PH-EDGE"]
    assert edge["decision"] == "待精读"
    assert edge["verdict"] == "await_precision"
    assert edge["blind_share_low"] == 0.5
    assert edge["blind_share_high"] == 1.0
    assert edge["rounded_count"] == 48
    assert edge["uncertain_count"] == 24
    assert result["triage"]["verdicts"] == {
        "stable_pass": 1, "stable_fail": 1, "await_precision": 1, "no_windows": 0,
    }

    # 下游结构化接口同样给出三态与可签发标记。
    domain = client.get(f"/api/domain/spool-recheck/{run_id}", headers=headers["viewer"])
    assert domain.status_code == 200, domain.text
    cards = {card["sample_id"]: card for card in domain.json()["frame_cards"]}
    assert cards["PH-SAFE"]["signable"] is True
    assert cards["PH-SAFE"]["released"] is False  # 尚未签发
    edge_card = cards["PH-EDGE"]
    assert edge_card["uncertainty"]["overall"]["coverage_low"] == 0.5
    assert len(edge_card["uncertainty"]["observations"]) == 48
    uncertain_samples = {
        obs["sample_id"]
        for obs in edge_card["uncertainty"]["observations"]
        if obs["state"] == "uncertain"
    }
    assert len(uncertain_samples) == 24
    assert {"PH-EDGE-V1-13", "PH-EDGE-V2-24"} <= uncertain_samples

    # 观察员无权补录精读。
    forbidden = client.post(
        f"/api/datasets/{dataset_id}/precision",
        json={"readings": [{"sample_id": "PH-EDGE-V1-13", "phase_deg": 79.3}]},
        headers=headers["viewer"],
    )
    assert forbidden.status_code == 403

    # 并发场景的前半段：稳过架次先行签发，不等精读。
    review = client.post(
        f"/api/runs/{run_id}/review",
        json={
            "decision": "approve",
            "samples": ["PH-SAFE"],
            "note": "PH-SAFE 在所有取整取值下均达标，先行签发；PH-EDGE 精读补录并行进行。",
        },
        headers=headers["reviewer"],
    )
    assert review.status_code == 201, review.text

    # 超出取整范围的精读一律拒收，且不写入台账。
    rejected = client.post(
        f"/api/runs/{run_id}/precision",
        json={"readings": [{"sample_id": "PH-EDGE-V1-13", "phase_deg": 80.6}]},
        headers=headers["analyst"],
    )
    assert rejected.status_code == 422
    assert "超出取整范围" in rejected.json()["detail"]
    listing = client.get(f"/api/datasets/{dataset_id}/precision", headers=headers["analyst"])
    assert listing.json()["count"] == 0

    # 合法精读归到原测次（run 入口），24 条窗边测次补回 79.3°（窗内侧）。
    readings = [
        {"sample_id": f"PH-EDGE-{batch}-{index:02d}", "phase_deg": 79.3}
        for batch in ("V1", "V2") for index in range(13, 25)
    ]
    recorded = client.post(
        f"/api/runs/{run_id}/precision", json={"readings": readings},
        headers=headers["analyst"],
    )
    assert recorded.status_code == 200, recorded.text
    body = recorded.json()
    assert body["created"] == 24 and body["updated"] == 0 and body["unchanged"] == 0
    assert body["count"] == 24

    # 补录重试：相同内容重复提交不新增、不重复计数。
    retry = client.post(
        f"/api/datasets/{dataset_id}/readings",
        json={"readings": readings}, headers=headers["analyst"],
    )
    assert retry.status_code == 200, retry.text
    retry_body = retry.json()
    assert retry_body["created"] == 0 and retry_body["unchanged"] == 24
    assert retry_body["count"] == 24

    # 旧计算单是签发时点快照：PH-EDGE 仍是待精读，待补清单仍为 24 条。
    old_precision = client.get(f"/api/runs/{run_id}/precision", headers=headers["analyst"])
    assert len(old_precision.json()["pending_precision"]) == 24
    old_run = get_run(client, headers, run_id)
    assert {r["sample_id"]: r["verdict"] for r in old_run["result"]["rows"]}["PH-EDGE"] == "await_precision"

    # 签发后的交接 CSV 必须带可复算当时结论的证据列。
    handoff = client.get(f"/api/runs/{run_id}/handoff.csv", headers=headers["reviewer"])
    assert handoff.status_code == 200, handoff.text
    reader = csv.DictReader(io.StringIO(handoff.text.lstrip("﻿")))
    assert "evidence_json" in reader.fieldnames
    assert "coverage_low" in reader.fieldnames and "uncertain_count" in reader.fieldnames
    handoff_rows = list(reader)
    assert len(handoff_rows) == 1
    signed = handoff_rows[0]
    assert signed["sample_id"] == "PH-SAFE"
    assert signed["decision"] == "待签复验窗口" and signed["verdict"] == "stable_pass"
    evidence = json.loads(signed["evidence_json"])
    assert evidence["dataset_checksum"] == checksum
    assert evidence["window_width_deg"] == 42
    assert evidence["thresholds"]["min_overall_coverage"] == 0.65
    assert evidence["thresholds"]["min_batch_coverage"] == 0.5
    assert evidence["thresholds"]["max_vs_model_mass_gap"] == 0.25
    assert evidence["rounding_policy"]["half_width_deg"] == 0.5
    signing = evidence["decision_at_signing"]
    assert signing["overall_bounds"]["coverage_low"] == 1.0
    assert signing["overall_bounds"]["coverage_high"] == 1.0
    assert signing["windows_detail"][0]["start_deg"] == 179.0
    assert evidence["review"]["reviewer"] == "reviewer@test.local"

    # 仅凭交接 CSV 中的证据独立复算当时结论：重建窗口与逐条状态。
    from src.business.rounding import classify_exact, classify_rounded
    from src.business.windows import Window

    recomputed_windows = [
        Window(center=w["center_deg"], width=evidence["window_width_deg"], mass=w["mass"])
        for w in signing["windows_detail"]
    ]
    for obs in signing["observations"]:
        if obs["rounded"] and not obs["precision_applied"]:
            state, _arcs, _edges = classify_rounded(obs["recorded_deg"], recomputed_windows)
        else:
            state = classify_exact(obs["effective_deg"], recomputed_windows)
        assert state == obs["state"], (obs["sample_id"], state, obs["state"])
    recomputed_mass = sum(w["mass"] for w in signing["windows_detail"])
    bounds = signing["overall_bounds"]
    assert bounds["coverage_low"] >= 0.65 - 1e-9
    assert all(b["coverage_low"] >= 0.5 - 1e-9 for b in signing["by_batch"])
    assert bounds["coverage_low"] >= recomputed_mass - 0.25 - 1e-9
    assert bounds["coverage_high"] <= recomputed_mass + 0.25 + 1e-9
    assert signed["verdict"] == "stable_pass"

    # 领域接口中 PH-SAFE 已 released；并行补录不影响该签发状态。
    domain_after = client.get(f"/api/domain/spool-recheck/{run_id}", headers=headers["viewer"])
    cards_after = {c["sample_id"]: c for c in domain_after.json()["frame_cards"]}
    assert cards_after["PH-SAFE"]["released"] is True
    assert cards_after["PH-EDGE"]["released"] is False

    # 基于精读台账提交复算单（等价于补录后重新计算）。
    recompute = client.post(f"/api/runs/{run_id}/recompute", headers=headers["analyst"])
    assert recompute.status_code == 202, recompute.text
    new_run_id = recompute.json()["id"]
    assert process_all_runs() == 1
    new_run = get_run(client, headers, new_run_id)
    assert new_run["status"] == "succeeded", new_run.get("error")
    new_rows = {r["sample_id"]: r for r in new_run["result"]["rows"]}
    assert new_rows["PH-EDGE"]["verdict"] == "stable_pass"
    assert new_rows["PH-EDGE"]["decision"] == "待签复验窗口"
    assert new_rows["PH-EDGE"]["uncertain_count"] == 0
    assert new_rows["PH-EDGE"]["precision_applied_count"] == 24
    assert new_rows["PH-SAFE"]["verdict"] == "stable_pass"

    # 证据接口给出含精读快照的完整复算包。
    evidence_resp = client.get(f"/api/runs/{new_run_id}/evidence", headers=headers["viewer"])
    assert evidence_resp.status_code == 200, evidence_resp.text
    bundle = evidence_resp.json()
    assert bundle["dataset_checksum"] == checksum
    assert len(bundle["evidence"]["precision_snapshot"]) == 24
    frame_evidence = {f["sample_id"]: f for f in bundle["frame_evidence"]}
    assert frame_evidence["PH-EDGE"]["verdict"] == "stable_pass"
    assert frame_evidence["PH-EDGE"]["uncertainty"]["overall"]["precision_applied"] == 24

    # 新计算单签发 PH-EDGE，交接单同样可导出且证据自洽。
    review2 = client.post(
        f"/api/runs/{new_run_id}/review",
        json={"decision": "approve", "samples": ["PH-EDGE", "PH-SAFE"], "note": "精读补齐后复算稳过。"},
        headers=headers["reviewer"],
    )
    assert review2.status_code == 201, review2.text
    handoff2 = client.get(f"/api/runs/{new_run_id}/handoff.csv", headers=headers["reviewer"])
    assert handoff2.status_code == 200
    rows2 = list(csv.DictReader(io.StringIO(handoff2.text.lstrip("﻿"))))
    assert {row["sample_id"] for row in rows2} == {"PH-EDGE", "PH-SAFE"}
    edge_handoff = next(row for row in rows2 if row["sample_id"] == "PH-EDGE")
    edge_ev = json.loads(edge_handoff["evidence_json"])
    assert edge_ev["decision_at_signing"]["overall_bounds"]["coverage_low"] == 1.0
    assert edge_ev["decision_at_signing"]["edge_observations"] == []

    # 审计记录包含导入、计算、签发与补录。
    from src.config.settings import Session
    from src.models.audit import Event
    with Session() as db:
        actions = {event.action for event in db.query(Event).all()}
    assert {"dataset_imported", "run_queued", "run_succeeded",
            "review_approve", "precision_recorded"} <= actions


def test_review_guardrails_and_role_matrix(client, headers):
    dataset_id, _checksum, _created = upload_scenario(client, headers, name="签发权限场景")
    run_id = submit_run(client, headers, dataset_id, label="权限")
    process_all_runs()

    # 分析员不能签发。
    forbidden = client.post(
        f"/api/runs/{run_id}/review",
        json={"decision": "approve", "samples": ["PH-SAFE"], "note": "分析员尝试签发"},
        headers=headers["analyst"],
    )
    assert forbidden.status_code == 403

    # 签不属于本计算单的样本 -> 422。
    bad_sample = client.post(
        f"/api/runs/{run_id}/review",
        json={"decision": "approve", "samples": ["PH-NOPE"], "note": "越界样本"},
        headers=headers["reviewer"],
    )
    assert bad_sample.status_code == 422

    # 批准但不勾选样本 -> 422。
    empty = client.post(
        f"/api/runs/{run_id}/review",
        json={"decision": "approve", "samples": [], "note": "空签发"},
        headers=headers["reviewer"],
    )
    assert empty.status_code == 422

    # 重复签发 -> 409。
    ok = client.post(
        f"/api/runs/{run_id}/review",
        json={"decision": "approve", "samples": ["PH-SAFE"], "note": "正常签发"},
        headers=headers["reviewer"],
    )
    assert ok.status_code == 201
    duplicate = client.post(
        f"/api/runs/{run_id}/review",
        json={"decision": "hold", "samples": [], "note": "重复决定"},
        headers=headers["reviewer"],
    )
    assert duplicate.status_code == 409

    # 未签发的计算单不能下载交接 CSV。
    dataset_id2, _checksum2, _created2 = upload_scenario(client, headers, name="未签发场景")
    run_id2 = submit_run(client, headers, dataset_id2, label="未签发")
    process_all_runs()
    blocked = client.get(f"/api/runs/{run_id2}/handoff.csv", headers=headers["reviewer"])
    assert blocked.status_code == 409
    # 证据接口在计算成功后即可读（观察员也可）。
    evidence = client.get(f"/api/runs/{run_id2}/evidence", headers=headers["viewer"])
    assert evidence.status_code == 200


def test_precision_csv_endpoint_and_top_level_alias(client, headers):
    rows = [{
        "sample_id": "MINI-1", "frame": "PH-MINI", "batch": "PH-MINI-V1",
        "split": "复验", "phase_deg": 336.0,
    }]
    uploaded = client.post(
        "/api/datasets", json={"name": "精读CSV场景", "csv": csv_text(rows)},
        headers=headers["analyst"],
    )
    assert uploaded.status_code == 200, uploaded.text
    dataset_id = uploaded.json()["id"]

    # CSV 文本补录入口。
    csv_payload = {"csv": "sample_id,phase_deg\nMINI-1,336.4\n"}
    response = client.post(
        f"/api/datasets/{dataset_id}/precision/csv", json=csv_payload,
        headers=headers["analyst"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["created"] == 1

    # 顶层别名 + 不同的合法精读值 -> 更新同一条台账（不新增测次）。
    top = client.post(
        "/api/precision-readings",
        json={"dataset_id": dataset_id, "readings": [{"sample_id": "MINI-1", "phase_deg": 335.6}]},
        headers=headers["reviewer"],
    )
    assert top.status_code == 200, top.text
    top_body = top.json()
    assert top_body["updated"] == 1 and top_body["count"] == 1
    listing = client.get(f"/api/datasets/{dataset_id}/precision", headers=headers["viewer"])
    readings = listing.json()["readings"]
    assert len(readings) == 1 and readings[0]["phase_deg"] == 335.6

    # 不属于该数据版本的测次被拒收。
    alien = client.post(
        f"/api/datasets/{dataset_id}/precision",
        json={"sample_id": "GHOST-9", "phase_deg": 10.0},
        headers=headers["analyst"],
    )
    assert alien.status_code == 422


def test_concurrent_precision_retries_keep_one_record(client, headers):
    """并发重复补录同一测次：唯一约束 + 幂等 upsert 保证只留一条。"""
    rows = [{
        "sample_id": "RACE-1", "frame": "PH-RACE", "batch": "PH-RACE-V1",
        "split": "复验", "phase_deg": 100.0,
    }]
    uploaded = client.post(
        "/api/datasets", json={"name": "并发补录场景", "csv": csv_text(rows)},
        headers=headers["analyst"],
    )
    dataset_id = uploaded.json()["id"]

    from src.config.settings import Session
    from src.services import precision

    def write(index):
        return precision.ingest(
            dataset_id, [{"sample_id": "RACE-1", "phase_deg": 100.1}],
            actor=f"race-{index}", source="race-thread",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(8)))
    assert all("count" in item for item in results)

    with Session() as db:
        items = precision.list_readings(db, dataset_id)
        assert len(items) == 1
        assert items[0].sample_id == "RACE-1"


def test_seed_demo_profile_assertions_unchanged():
    """演示种子（全部精确角度）的既有验收断言必须保持不变。"""
    from src.business.algorithm import analyze
    from src.business.demo import demo_rows

    result = analyze(demo_rows(), 42)
    rows = {row["sample_id"]: row for row in result["rows"]}
    assert rows["PH-R03"]["decision"] == "待签复验窗口"
    assert rows["PH-R03"]["primary_wraps"] is True
    assert 355 <= rows["PH-R03"]["primary_center"] <= 359
    assert 0.98 <= rows["PH-R03"]["mass"] <= 1.0
    assert rows["PH-R07"]["decision"] == "复验故障组"
    assert rows["PH-R07"]["blind_share"] == 0.5
    assert rows["PH-R11"]["windows"] == 2
    assert rows["PH-R11"]["decision"] == "待签复验窗口"
