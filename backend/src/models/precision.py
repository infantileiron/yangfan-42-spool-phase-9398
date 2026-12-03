from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class PrecisionReading(Base):
    """补回的精读角度台账。

    精读归到原测次：以 ``(dataset_id, sample_id)`` 唯一约束，同一测次
    重复补录（重试）只更新同一条记录，不新增测次、不重复计数。
    """

    __tablename__ = "precision_readings"
    __table_args__ = (
        UniqueConstraint("dataset_id", "sample_id", name="one_precision_per_sample"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"), index=True)
    sample_id: Mapped[str] = mapped_column(String(120), index=True)
    phase_deg: Mapped[float] = mapped_column(Float)
    recorded_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(40), default="api")
    actor: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
