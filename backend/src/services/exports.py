import json

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from src.business.profile import PROFILE
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Decision
from src.models.dataset import Dataset
from src.services import reviews, runs
from src.utils.csv_data import render_csv

HANDOFF_EVIDENCE_KEYS = [
    "verdict", "coverage_low", "coverage_high",
    "rounded_count", "uncertain_count", "evidence_json",
]


def result_keys():
    return [column["key"] for column in PROFILE["result_columns"]]


def download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        if not run.artifact:
            raise HTTPException(409, "计算完成后才能导出。")
        path = ARTIFACTS / run.artifact
        if not path.is_file():
            raise HTTPException(409, "找不到导出产物，请创建新的计算单。")
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=f"{run_id}-analysis.csv")


def _frame_evidence_json(run, dataset, card, review):
    """组装该签发架次在签发时点可复算结论的证据（JSON 字符串入 CSV）。"""
    evidence = run.result.get("evidence", {}) if run.result else {}
    uncertainty = card.get("uncertainty") or {}
    bundle = {
        "run_id": run.id,
        "dataset_id": run.dataset_id,
        "dataset_checksum": dataset.checksum if dataset else evidence.get("dataset_checksum"),
        "effective_input_checksum": evidence.get("effective_input_checksum"),
        "dataset_name": dataset.name if dataset else evidence.get("dataset_name"),
        "window_width_deg": run.parameter,
        "algorithm_version": evidence.get("algorithm_version"),
        "reference_fit": evidence.get("reference_fit"),
        "thresholds": evidence.get("thresholds"),
        "rounding_policy": evidence.get("rounding"),
        "versions": evidence.get("versions"),
        "precision_snapshot": evidence.get("precision_snapshot", []),
        "decision_at_signing": {
            "sample_id": card.get("sample_id"),
            "decision": card.get("decision"),
            "verdict": card.get("verdict"),
            "reason": card.get("reason"),
            "windows_detail": card.get("windows_detail"),
            "by_batch": card.get("by_batch"),
            "overall_bounds": uncertainty.get("overall"),
            "gate_checks": uncertainty.get("gate_checks"),
            "observations": uncertainty.get("observations", []),
            "edge_observations": [
                obs for obs in uncertainty.get("observations", [])
                if obs.get("state") == "uncertain"
            ],
        },
        "review": {
            "decision": review.decision,
            "reviewer": review.reviewer,
            "note": review.note,
            "created_at": review.created_at.isoformat() if review.created_at else None,
        },
    }
    return json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def signed_download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        review = reviews.lookup(db, run_id)
        if review is None or review.decision != Decision.APPROVE.value:
            raise HTTPException(409, "复核员签发后才能下载交接单。")
        dataset = db.get(Dataset, run.dataset_id)
        cards = {card["sample_id"]: card for card in run.result.get("cards", [])}
        selected = list(dict.fromkeys(review.samples))
        selected_set = set(selected)
        rows = []
        for row in run.result["rows"]:
            if row["sample_id"] not in selected_set:
                continue
            card = cards.get(row["sample_id"], {})
            rows.append({
                **row,
                "reviewer": review.reviewer,
                "review_note": review.note,
                "verdict": row.get("verdict", ""),
                "coverage_low": row.get("blind_share_low", ""),
                "coverage_high": row.get("blind_share_high", ""),
                "rounded_count": row.get("rounded_count", ""),
                "uncertain_count": row.get("uncertain_count", ""),
                "evidence_json": _frame_evidence_json(run, dataset, card, review),
            })
        keys = list(dict.fromkeys(
            result_keys() + ["reviewer", "review_note"] + HANDOFF_EVIDENCE_KEYS
        ))
        contents = render_csv(rows, keys, protect=True)
        return Response(
            "\ufeff" + contents,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-handoff.csv"'},
        )
