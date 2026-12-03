# 蒲环纺机·环形绕线架落纱相位复验

将台架编码器角度拟合为完整的周期密度，生成旋转一圈内的复验相位窗。

蒲环纺机售后试验室 · 7 人，负责检修后的环形绕线架空载复验。检修员在围护内完成空载测试，用编码器记录落纱触发相位。复验班按照参考组的典型触发角度复测和查找偏移批。

- 接近 359° 和 1° 的同一位置容易被表格分成两段。
- 只有圆均值时会掩盖同架的第二个常见触发位置。
- 一批偏离可能被另一批正常测次抵消，需要按复验批逐批检查。

**上游** 读取按绕线架与参考或复验批标识的编码器角度 CSV。

**下游** 将已签发的复验窗口和值班员要复测的异常批号交给台架班。

## 业务接口

| 模块 | 接口 |
|---|---|
| 落纱相位记录 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 相位窗验算 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标 |
| 绕线架复验检查 | `GET /api/domain/spool-recheck/{run_id}` 提供下游结构化数据，`GET /api/runs/{id}/csv` 导出明细 |
| 相位复验单 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 精读补录 | `POST /api/datasets/{dataset_id}/precision`（或 `/api/runs/{run_id}/precision`，另有 `/readings`、`/precision-readings` 别名）登记补回的精读；`GET` 同路径查询台账与待精读清单；`POST /api/datasets/{id}/precision/csv` 批量导入 |
| 复算证据 | `GET /api/runs/{run_id}/evidence` 返回可复算当时结论的证据包；`POST /api/runs/{run_id}/recompute` 按最新精读台账提交新计算单 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回、精读补录记录 |

## 模型与输入

**环形 von Mises 核密度与弧段概率质量**

每个参考相位贡献等权 von Mises 核，密度与 exp(64·cos(θ−θᵢ)) 成正比，使用 2πI₀(64) 归一化。以 1° 为间距枚举与输入宽度相同的弧段，借助周期 CDF 差计算概率质量。按局部极大的概率质量选至多 3 段，单段至少 12%，各段互不重叠，起止可跨 0°。用独立复验批的实际弧段命中率评估，总体至少 65%、每批至少 50%，与模型概率之差不超过 25 个百分点。窗口是台架复测位置建议。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 测次编号 | text |
| `frame` | 绕线架编号 | text |
| `batch` | 台架试验批号 | text |
| `split` | 样本用途 | 参考 / 复验 |
| `phase_deg` | 落纱编码器相位（°） | 0–360 |

运行参数 `window_width` 默认 42，范围 18–90。每个复验窗按固定弧长搜索，360° 与零位连续。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 整度取整复验与精读补录

复验班拿回的部分编码器角度被四舍五入到整度（CSV 中复验行 `phase_deg` 为整数度；也可用附加标记列 `rounded/is_rounded/rounding/angle_precision` 显式标注）。整度记录 `r` 的原始角度可能是区间 `[r-0.5, r+0.5)` 内的任意值，贴窗边缘时按记录值单点判定会出错。

- **参考批照常拟合**：窗口仍只由参考批精确角度的 von Mises 拟合决定，取整展开只作用于独立复验批。
- **按原角度的所有可能取值判定**：每条取整测次展开为周期弧段区间，对照窗口并集分为 `guaranteed_hit`（区间全在窗内）、`guaranteed_miss`（全在窗外）、`uncertain`（跨过窗边缘）。逐批与总体得到命中率下界 `coverage_low` 与上界 `coverage_high`，概率差门槛按整个可能区间检验。
- **三态结论**（结果行 `decision` / `verdict`）：
  - `待签复验窗口` / `stable_pass`：最坏取值仍同时满足总体 ≥65%、每批 ≥50%、与模型概率差 ≤25pp —— “怎么取都达原门槛”，可签发；
  - `复验故障组` / `stable_fail`：最好取值仍有任一原门槛不达 —— “怎么取都不达”，送故障组；
  - `待精读` / `await_precision`：最坏不达而最好可达，且存在窗边不确定测次 —— 等待精读。
- **补回的精读归到原测次**：`POST .../precision` 以 `sample_id` 归到该数据版本的原测次，只覆盖生效角度、保留原整度记录，不新增测次、不改变批次数与计数。精读值四舍五入后必须与原整度记录一致（即落在取整范围内，零位按 360° 连续处理），否则 `422` 拒收并说明允许范围。
- **补录重试不重复计数**：`precision_readings` 表对 `(dataset_id, sample_id)` 建唯一约束；相同内容重复提交返回 `unchanged`，同一测次始终只有一条台账记录；不同的合法精读值按更新处理并留审计。
- **补录与签发并发**：计算单结果是完成时刻的不可变 JSON 快照，精读写独立台账，不回改旧结果。已经 `stable_pass` 的绕线架在补录进行中仍可由复核员照常 `POST /api/runs/{id}/review` 签发；补录后的结论通过 `POST /api/runs/{id}/recompute` 生成新计算单体现。
- **交接证据可复算当时结论**：`handoff.csv` 在原导出列后追加 `verdict`、`coverage_low`、`coverage_high`、`rounded_count`、`uncertain_count` 与 `evidence_json`；`evidence_json` 内含数据版本 SHA-256、运行窗宽、算法与依赖版本、窗口起止/质量、逐批上下界、门槛、窗边测次区间和签发复核信息。`GET /api/runs/{id}/evidence` 返回同一证据包，`GET /api/domain/spool-recheck/{run_id}` 的卡片含完整 `uncertainty.observations` 区间明细。

补录请求体支持单条 `{"sample_id","phase_deg"}`、批量 `{"readings":[...]}`、`{"csv":"sample_id,phase_deg\\n..."}`，以及 `sample/phase` 等常见别名；写接口允许分析员与复核员，观察员只读。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19531/healthz
```

API `http://127.0.0.1:19531`，OpenAPI 入口 `/docs`，数据库端口 `18031`（loopback）。
网关、FastAPI、计算 worker、MySQL 8、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19531/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 演示班次

种子数据 `蒲环_落纱触发相位复验_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 08:15 检修员导出蒲环_落纱触发相位复验_2026-11-29.csv。
2. 08:30 核查 3 台绕线架，每台两参考批 80 次和两复验批 50 次。
3. 08:45 输入 42° 的固定复验窗宽。
4. 08:50 核对 PH-R03 首选窗从 336° 至 18°，同时覆盖零位两侧。
5. 09:05 将 PH-R07-V1 零命中偏移批交故障组复验。
6. 09:20 复核员签发 PH-R03 和 PH-R11 复验窗。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- 取整区间、三态判定、精读幂等补录与交接证据的回归测试在 `backend/tests/`，无 Docker/MySQL 时可用 SQLite 运行：`cd backend && python -m pytest tests/ -q`（测试夹具会自建 SQLite 库并跳过 Redis 唤醒）。
- `backend/src/business` 存放数据生成、核心算法和业务交接，`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
