import os
from pathlib import Path

from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_database_url = os.environ["DATABASE_URL"]
_engine_kwargs = {"pool_pre_ping": True, "pool_recycle": 240}
if _database_url.startswith("sqlite"):
    _engine_kwargs["connect_args"] = {"timeout": 30, "check_same_thread": False}
engine = create_engine(_database_url, **_engine_kwargs)
Session = sessionmaker(engine, expire_on_commit=False)
redis = Redis.from_url(os.environ["REDIS_URL"], socket_timeout=3, socket_connect_timeout=3)
JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ISSUER = os.environ["JWT_ISSUER"]
ARTIFACTS = Path(os.getenv("ARTIFACTS_DIR", "/artifacts"))
SEED_DEMO = os.getenv("SEED_DEMO", "false").lower() == "true"
