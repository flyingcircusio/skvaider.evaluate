from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .meta import Base


class Evaluation(Base):
    __tablename__ = "evaluations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    path: Mapped[str]
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)

    runs: Mapped[list[Run]] = relationship(
        back_populates="evaluation", order_by="Run.id.desc()"
    )


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    evaluation_id: Mapped[int] = mapped_column(ForeignKey("evaluations.id"))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    # running | completed | error
    status: Mapped[str]
    exit_code: Mapped[int | None]
    testset_hash: Mapped[str | None]
    script_hash: Mapped[str | None]
    model: Mapped[str | None]
    aggregate: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)

    evaluation: Mapped[Evaluation] = relationship(back_populates="runs")
    case_results: Mapped[list[CaseResult]] = relationship(
        back_populates="run", order_by="CaseResult.id"
    )

    @property
    def duration_seconds(self) -> float | None:
        if self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()


class CaseResult(Base):
    __tablename__ = "case_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    case_id: Mapped[str]
    # success | failure | error
    status: Mapped[str]
    latency_ms: Mapped[float | None]
    tokens_in: Mapped[int | None]
    tokens_out: Mapped[int | None]
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    run: Mapped[Run] = relationship(back_populates="case_results")
