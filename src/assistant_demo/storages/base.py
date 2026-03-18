from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator
from pydantic_core.core_schema import ValidationInfo

logger = logging.getLogger(__name__)


class WriterError(RuntimeError):
    """"""


class BaseWriter(ABC):
    @staticmethod
    def format_vector(embedding: List[float]) -> str:
        """Convert embedding list to pgvector textual representation."""

        return "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"

    @staticmethod
    def load_dsn(config_path: Optional[Path]) -> PgDsnPydamic:
        raw_config: str
        payload: dict = {}

        if config_path and config_path.exists():
            raw_config = config_path.read_text(config_path)
        else:
            try:
                resource = resources.files("assistant_demo.configs").joinpath("postgres.json")
                if resource.is_file():
                    raw_config = resource.read_text(encoding="utf-8")
                else:
                    raise WriterError("Postgres config resource not found.")
            except Exception:
                raise

        if raw_config:
            payload = json.loads(raw_config)
            if payload:
                payload = {k: v for k, v in payload.items() if v is not None}
        try:
            return PgDsnPydamic(**payload)
        except Exception as e:
            raise WriterError(f"Config validation failed: {e}")

    @abstractmethod
    def upsert_chunks(self, chunks: List[dict]) -> None:
        """Delete and insert"""

    @abstractmethod
    def sanity_check(self, document_id: str, expected_count: int) -> None:
        """Upsert result check"""


@dataclass
class ChunkItem:
    embedding: Optional[str] = None
    document_id: Optional[str] = None
    chunk_id: Optional[str] = None
    content: Optional[str] = None
    metadata: Optional[Dict] = field(default=dict)


@dataclass
class PgDsn:
    _dsn: Optional[str] = None
    _table: Optional[str] = None
    _vector_dim: Optional[int] = None

    @property
    def dsn(self):
        return self._dsn

    @dsn.setter
    def dsn(self, v):
        if not v:
            raise WriterError("Postgres DSN not configured.")
        self._dsn = v

    @property
    def table(self):
        return self._table

    @table.setter
    def table(self, v):
        if not v:
            raise WriterError("Target table not configured.")
        self._table = v

    @property
    def vector_dim(self):
        return self._vector_dim

    @vector_dim.setter
    def vector_dim(self, v):
        if not v or v is None:
            self._vector_dim = 1536
        self._vector_dim = int(v)


class PgDsnPydamic(BaseModel):
    dsn: str
    table: str
    vector_dim: int = Field(default=1536, alias="", gt=0)

    @field_validator("dsn", "table")
    @classmethod
    def check_not_empty(cls, v: str, info: ValidationInfo):
        if not v or not v.strip():
            raise WriterError(f"{info.field_name} not configured.")
        return v
