import csv
import hashlib
import io
import json
import math


def parse_csv(contents, columns):
    keys = [field["key"] for field in columns]
    try:
        reader = csv.DictReader(io.StringIO(contents.lstrip("\ufeff"), newline=""), strict=True)
        fieldnames = [name.strip() if isinstance(name, str) else name for name in (reader.fieldnames or [])]
        missing = [key for key in keys if key not in fieldnames]
        if missing:
            raise ValueError(f"CSV 表头应包含字段（按此顺序）：{', '.join(keys)}；缺少：{', '.join(missing)}")
        extra_headers = [name for name in fieldnames if name not in keys]
        rows = []
        seen = set()
        for line, record in enumerate(reader, start=2):
            if len(rows) == 5000:
                raise ValueError("每份数据最多 5,000 条。")
            if None in record or None in record.values():
                raise ValueError(f"第 {line} 行列数与表头不符。")
            converted = {field["key"]: coerce(record[field["key"]].strip(), field, line) for field in columns}
            if extra_headers:
                markers = {}
                for header in extra_headers:
                    value = record.get(header)
                    if value is not None and str(value).strip():
                        markers[header] = str(value).strip()
                if markers:
                    converted["markers"] = markers
            sample = converted["sample_id"]
            if sample in seen:
                raise ValueError(f"第 {line} 行样本编号重复：{sample}")
            seen.add(sample)
            rows.append(converted)
    except csv.Error as exc:
        raise ValueError(f"CSV 格式错误：{exc}") from exc
    if not rows:
        raise ValueError("CSV 至少需要一条记录。")
    return rows


def coerce(value, field, line):
    label = f"第 {line} 行「{field['label']}」"
    if not value:
        if field.get("optional"):
            return None
        raise ValueError(f"{label}不能为空。")
    if field["type"] == "text":
        if len(value) > 120:
            raise ValueError(f"{label}最多 120 字符。")
        if field.get("choices") and value not in field["choices"]:
            raise ValueError(f"{label}应为 {' / '.join(field['choices'])}。")
        return value
    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(f"{label}应为数字。") from exc
    if not math.isfinite(number) or number < field.get("min", -math.inf) or number > field.get("max", math.inf):
        raise ValueError(f"{label}超出允许范围。")
    return 0.0 if number == 0 else number


def digest(rows):
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def spreadsheet_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def render_csv(rows, keys, protect=False):
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, keys)
    writer.writeheader()
    for row in rows:
        writer.writerow({key: spreadsheet_safe(row[key]) if protect else row[key] for key in keys})
    return target.getvalue()


_PRECISION_SAMPLE_ALIASES = {
    "sample_id", "sample", "sampleid", "测次编号", "测次", "编号", "样本编号",
}
_PRECISION_PHASE_ALIASES = {
    "phase_deg", "phase", "precise_phase_deg", "precision_deg", "phase_value",
    "precise_phase", "precision_phase_deg", "精读相位", "精确相位", "精读角度", "精确角度",
    "相位", "角度", "落纱编码器相位（°）", "落纱编码器相位(°)",
}


def _match_header(headers, aliases, substrings):
    for header in headers:
        if header.strip().lower() in aliases:
            return header
    for header in headers:
        normalized = header.strip().lower()
        if any(token in normalized for token in substrings):
            return header
    return None


def parse_precision_csv(contents):
    """解析补回精读 CSV：至少包含测次编号列与精读相位列。"""
    try:
        reader = csv.DictReader(io.StringIO(contents.lstrip("﻿"), newline=""), strict=True)
        headers = [name.strip() if isinstance(name, str) else name for name in (reader.fieldnames or [])]
        sample_col = _match_header(headers, _PRECISION_SAMPLE_ALIASES, ("sample", "测次", "编号"))
        phase_col = _match_header(
            headers, _PRECISION_PHASE_ALIASES, ("phase", "相位", "角度", "precision")
        )
        if sample_col is None or phase_col is None:
            raise ValueError("精读 CSV 表头需包含测次编号（sample_id）与精读相位（phase_deg）两列。")
        rows = []
        seen = set()
        for line, record in enumerate(reader, start=2):
            if len(rows) == 5000:
                raise ValueError("每份精读最多 5,000 条。")
            sample_id = (record.get(sample_col) or "").strip()
            raw_phase = (record.get(phase_col) or "").strip()
            if not sample_id:
                raise ValueError(f"第 {line} 行测次编号不能为空。")
            if sample_id in seen:
                raise ValueError(f"第 {line} 行精读测次重复：{sample_id}")
            seen.add(sample_id)
            try:
                phase = float(raw_phase)
            except ValueError as exc:
                raise ValueError(f"第 {line} 行精读相位应为数字。") from exc
            if not math.isfinite(phase) or phase < 0 or phase > 360:
                raise ValueError(f"第 {line} 行精读相位应在 0–360 之间。")
            rows.append({"sample_id": sample_id, "phase_deg": phase})
    except csv.Error as exc:
        raise ValueError(f"精读 CSV 格式错误：{exc}") from exc
    if not rows:
        raise ValueError("精读 CSV 至少需要一条记录。")
    return rows
