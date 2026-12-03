"""pytest 夹具：用 SQLite + TestClient 跑通完整 API/计算链路。

本机沙箱没有 Docker/MySQL/Redis；评测环境使用 Compose 中的 MySQL 与
Redis。这里仅用 SQLite 验证业务与接口行为，所有代码路径与数据库方言
无关（MySQL 特有 LONGTEXT 已有 Text 回退）。
"""
import os
import pathlib
import shutil
import sys

BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

TEST_DIR = pathlib.Path("/tmp/spool-pytest")
shutil.rmtree(TEST_DIR, ignore_errors=True)
(TEST_DIR / "artifacts").mkdir(parents=True, exist_ok=True)

os.environ.setdefault("DATABASE_URL", f"sqlite:///{TEST_DIR}/test.db")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("JWT_SECRET", "pytest-secret-key-at-least-32-chars-0123456789")
os.environ.setdefault("JWT_ISSUER", "pytest-issuer")
os.environ.setdefault("ARTIFACTS_DIR", str(TEST_DIR / "artifacts"))
os.environ.setdefault("SEED_DEMO", "false")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from src.config.settings import Session, engine  # noqa: E402
from src.constants.workflow import Role  # noqa: E402
from src.main import app  # noqa: E402
from src.models.account import Account  # noqa: E402
from src.utils.passwords import hash_password  # noqa: E402
from migrations.bootstrap import migrate  # noqa: E402

# 测试库直接建表（TestClient  lifespan 中的 migrate 幂等）。
migrate(engine)


class _FakePipeline:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def lpush(self, *args, **kwargs):
        return None

    def ltrim(self, *args, **kwargs):
        return None

    def execute(self):
        return []


class _FakeRedis:
    def pipeline(self):
        return _FakePipeline()

    def brpop(self, *args, **kwargs):
        return None

    def ping(self):
        return True


# 测试环境没有 Redis，替换 runs 服务使用的唤醒客户端（worker 轮询仍可工作）。
import src.services.runs as runs_service  # noqa: E402

runs_service.redis = _FakeRedis()


@pytest.fixture(scope="session")
def accounts():
    passwords = {}
    with Session.begin() as db:
        for role in Role:
            email = f"{role.value}@test.local"
            passwords[role.value] = "Test-pass-2026"
            if db.get(Account, email) is None:
                db.add(Account(
                    email=email, role=role.value,
                    password_hash=hash_password(passwords[role.value]),
                ))
    return passwords


@pytest.fixture()
def client(accounts):
    with TestClient(app) as test_client:
        yield test_client


def login(client, role):
    email = f"{role}@test.local"
    response = client.post(
        "/api/auth/login",
        json={"email": email, "password": "Test-pass-2026"},
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


@pytest.fixture()
def headers(client, accounts):
    return {role: {"Authorization": f"Bearer {login(client, role)}"}
            for role in ("analyst", "reviewer", "viewer")}


def process_all_runs():
    """同步执行队列中的计算单（等价于 worker 循环 claim+execute）。"""
    from src.services.executor import claim, execute

    processed = 0
    while True:
        job = claim()
        if job is None:
            break
        execute(job)
        processed += 1
    return processed


CSV_COLUMNS = ["sample_id", "frame", "batch", "split", "phase_deg"]


def csv_text(rows):
    from src.utils.csv_data import render_csv

    return render_csv(rows, CSV_COLUMNS)
