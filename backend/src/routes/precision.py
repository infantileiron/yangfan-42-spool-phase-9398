"""精读补录台账与复算证据接口。

路径同时提供数据版本与计算单两个入口，并保留 ``readings`` 别名，
便于补录流程按“原测次（sample_id）”归账。
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder

from src.config.settings import Session
from src.constants.workflow import Stage
from src.models.dataset import Dataset
from src.schemas.resources import review_view
from src.routes.dependencies import analyst_or_reviewer, current_account
from src.services import precision, reviews, runs
from src.services.precision import coerce_payload

router = APIRouter(dependencies=[Depends(current_account)])


async def _payload(request: Request):
    try:
        return await request.json()
    except Exception as exc:  # 空体或非 JSON
        raise HTTPException(422, "请求体应为 JSON。") from exc


# ---------------------------------------------------------------- datasets

@router.post("/datasets/{dataset_id}/precision")
async def add_dataset_precision(dataset_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    readings = coerce_payload(await _payload(request))
    return precision.ingest(dataset_id, readings, account.email, source="dataset-api")


@router.post("/datasets/{dataset_id}/precision/csv")
async def add_dataset_precision_csv(dataset_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    payload = await _payload(request)
    csv_text = payload.get("csv") if isinstance(payload, dict) else None
    if not isinstance(csv_text, str) or not csv_text.strip():
        raise HTTPException(422, "请在 JSON 体的 csv 字段中提供精读 CSV 文本。")
    from src.utils.csv_data import parse_precision_csv

    readings = parse_precision_csv(csv_text)
    return precision.ingest(dataset_id, readings, account.email, source="dataset-csv")


@router.get("/datasets/{dataset_id}/precision")
def list_dataset_precision(dataset_id: str):
    with Session() as db:
        from src.services import datasets

        datasets.require(db, dataset_id)
        items = precision.list_readings(db, dataset_id)
        return {"dataset_id": dataset_id, "count": len(items),
                "readings": [precision.view(item) for item in items]}


@router.post("/datasets/{dataset_id}/readings")
async def add_dataset_readings_alias(dataset_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    readings = coerce_payload(await _payload(request))
    return precision.ingest(dataset_id, readings, account.email, source="dataset-readings")


@router.post("/datasets/{dataset_id}/precision-readings")
async def add_dataset_precision_readings_alias(dataset_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    readings = coerce_payload(await _payload(request))
    return precision.ingest(dataset_id, readings, account.email, source="dataset-precision-readings")


@router.get("/datasets/{dataset_id}/readings")
def list_dataset_readings_alias(dataset_id: str):
    return list_dataset_precision(dataset_id)


@router.get("/datasets/{dataset_id}/precision-readings")
def list_dataset_precision_readings_alias(dataset_id: str):
    return list_dataset_precision(dataset_id)


# -------------------------------------------------------------------- runs

def _run_pending(run):
    pending = []
    if run.status == Stage.SUCCEEDED.value and run.result:
        for card in run.result.get("cards", []):
            uncertainty = card.get("uncertainty") or {}
            for obs in uncertainty.get("observations", []):
                if obs.get("state") == "uncertain":
                    pending.append({"frame": card.get("sample_id"), **obs})
    return pending


@router.post("/runs/{run_id}/precision")
async def add_run_precision(run_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    with Session() as db:
        run = runs.require(db, run_id)
        dataset_id = run.dataset_id
    readings = coerce_payload(await _payload(request))
    result = precision.ingest(dataset_id, readings, account.email, source="run-api")
    result["run_id"] = run_id
    return result


@router.post("/runs/{run_id}/readings")
async def add_run_readings_alias(run_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    return await add_run_precision(run_id, request, account)


@router.post("/runs/{run_id}/precision-readings")
async def add_run_precision_readings_alias(run_id: str, request: Request, account=Depends(analyst_or_reviewer)):
    return await add_run_precision(run_id, request, account)


@router.get("/runs/{run_id}/precision")
def list_run_precision(run_id: str):
    with Session() as db:
        run = runs.require(db, run_id)
        items = precision.list_readings(db, run.dataset_id)
        return {
            "run_id": run_id,
            "dataset_id": run.dataset_id,
            "run_status": run.status,
            "count": len(items),
            "readings": [precision.view(item) for item in items],
            "pending_precision": _run_pending(run),
        }


@router.get("/runs/{run_id}/readings")
def list_run_readings_alias(run_id: str):
    return list_run_precision(run_id)


@router.get("/runs/{run_id}/precision-readings")
def list_run_precision_readings_alias(run_id: str):
    return list_run_precision(run_id)


@router.post("/runs/{run_id}/recompute", status_code=202)
def recompute_run(run_id: str, account=Depends(analyst_or_reviewer)):
    """以当前精读台账在同一数据版本上提交一张新计算单。

    旧计算单是签发时点的不可变快照；补录与签发并发时，已稳过架次仍按
    旧快照签发，补录结果由新计算单体现。
    """
    with Session() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "原计算完成后才能基于它重新计算。")
        label = f"{run.label}·精读复算"[:100]
        body = type("Body", (), {"dataset_id": run.dataset_id, "label": label,
                                 "parameter": run.parameter})()
        return runs.submit(body, account.email)


# --------------------------------------------------------------- evidence

@router.get("/runs/{run_id}/evidence")
def run_evidence(run_id: str):
    """返回可复算该计算单当时结论的完整证据包。"""
    with Session() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算完成后才能读取复算证据。")
        dataset = db.get(Dataset, run.dataset_id)
        review = reviews.lookup(db, run_id)
        result = run.result
        return jsonable_encoder({
            "run_id": run.id,
            "dataset_id": run.dataset_id,
            "dataset_name": dataset.name if dataset else None,
            "dataset_checksum": dataset.checksum if dataset else None,
            "parameter": run.parameter,
            "status": run.status,
            "evidence": result.get("evidence"),
            "triage": result.get("triage"),
            "summary": result.get("summary"),
            "triage_summary": result.get("triage_summary"),
            "frame_evidence": [
                {
                    "sample_id": card.get("sample_id"),
                    "decision": card.get("decision"),
                    "verdict": card.get("verdict"),
                    "stable_pass": card.get("stable_pass"),
                    "reason": card.get("reason"),
                    "windows_detail": card.get("windows_detail"),
                    "by_batch": card.get("by_batch"),
                    "uncertainty": card.get("uncertainty"),
                }
                for card in result.get("cards", [])
            ],
            "review": review_view(review) if review else None,
        })


# ------------------------------------------------- top-level convenience

@router.post("/precision")
@router.post("/precision-readings")
async def add_precision_readings_top(request: Request, account=Depends(analyst_or_reviewer)):
    payload = await _payload(request)
    if isinstance(payload, dict) and payload.get("csv"):
        readings = coerce_payload(payload)
        dataset_id = payload.get("dataset_id") or payload.get("run_id")
        if not dataset_id:
            raise HTTPException(422, "CSV 补录需要 dataset_id 或 run_id。")
        if payload.get("run_id") and not payload.get("dataset_id"):
            with Session() as db:
                dataset_id = runs.require(db, str(dataset_id)).dataset_id
        return precision.ingest(str(dataset_id), readings, account.email, source="precision-readings")
    if not isinstance(payload, dict) or not (payload.get("dataset_id") or payload.get("run_id")):
        raise HTTPException(422, "需要 dataset_id（或 run_id）以及精读记录。")
    dataset_id = payload.get("dataset_id")
    run_id = payload.get("run_id")
    if not dataset_id and run_id:
        with Session() as db:
            dataset_id = runs.require(db, str(run_id)).dataset_id
    readings = coerce_payload(payload.get("readings") if "readings" in payload else payload)
    return precision.ingest(str(dataset_id), readings, account.email, source="precision-readings")
