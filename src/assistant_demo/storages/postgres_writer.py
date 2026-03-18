"""PostgreSQL writer for chunk persistence."""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import connection as PgConnection
from psycopg2.extras import Json

from assistant_demo.storages.base import BaseWriter, ChunkItem, PgDsnPydamic, WriterError

LOGGER = logging.getLogger(__name__)


class PostgresWriterError(WriterError):
    """Errors encountered during PostgreSQL operations."""


@dataclass
class PostgresWriter(BaseWriter):
    """Writer handling transactional upsert into a pgvector table."""

    config_path: Optional[Path] = None
    _pg_dsn: PgDsnPydamic = field(init=False)

    def __post_init__(self) -> None:
        self._pg_dsn = self.load_dsn(self.config_path)

    @contextmanager
    def get_conn(self) -> Iterator[PgConnection]:
        """Context manager yielding a PostgreSQL connection with transaction."""

        # Use dsn from _pg_dsn loaded via load_dsn
        conn = psycopg2.connect(self._pg_dsn.dsn)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            LOGGER.exception("Transaction rolled back due to error.")
            raise
        finally:
            conn.close()

    def upsert_chunks(self, chunks: Iterable[Dict[str, object]]) -> None:
        """Delete previous chunks and insert provided ones atomically."""

        chunk_list = list(chunks)
        if not chunk_list:
            raise WriterError("No chunks provided for upsert.")

        document_id = chunk_list[0].get("document_id")
        if not document_id:
            raise WriterError("Chunks must include document_id.")

        with self.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DELETE FROM {table} WHERE document_id = %s").format(
                        table=sql.Identifier(self._pg_dsn.table)
                    ),
                    (document_id,),
                )

                insert_stmt = sql.SQL(
                    """
                    INSERT INTO {table}
                        (chunk_id, document_id, content, embedding, metadata)
                    VALUES
                        (%s, %s, %s, %s::vector, %s::jsonb)
                    """
                ).format(table=sql.Identifier(self._pg_dsn.table))

                for chunk in chunk_list:
                    # Use ChunkItem to validate and access data
                    chunk_item = ChunkItem(**chunk)

                    if chunk_item.document_id and chunk_item.document_id != document_id:
                        raise WriterError("All chunks must share the same document_id.")

                    if not isinstance(chunk_item.embedding, list):
                        raise WriterError("Chunk embedding must be a list of floats.")

                    if len(chunk_item.embedding) != self._pg_dsn.vector_dim:
                        raise WriterError(
                            f"Embedding dimension mismatch: expected {self._pg_dsn.vector_dim}, got {len(chunk_item.embedding)}"
                        )

                    # Use format_vector from BaseWriter
                    embedding_str = self.format_vector(chunk_item.embedding)

                    cur.execute(
                        insert_stmt,
                        (
                            chunk_item.chunk_id,
                            chunk_item.document_id,
                            chunk_item.content,
                            embedding_str,
                            Json(chunk_item.metadata),
                        ),
                    )

    def sanity_check(self, document_id: str, expected_count: int) -> None:
        """Validate stored chunks for a given document."""

        with self.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("SELECT COUNT(*) FROM {table} WHERE document_id = %s").format(
                        table=sql.Identifier(self._pg_dsn.table)
                    ),
                    (document_id,),
                )
                (count,) = cur.fetchone()
                if count != expected_count:
                    raise WriterError(
                        f"Chunk count mismatch: expected {expected_count}, got {count}"
                    )

                cur.execute(
                    sql.SQL(
                        """
                        SELECT chunk_id, embedding::text, content, metadata::text
                        FROM {table}
                        WHERE document_id = %s
                        ORDER BY random()
                        LIMIT 3
                        """
                    ).format(table=sql.Identifier(self._pg_dsn.table)),
                    (document_id,),
                )
                rows = cur.fetchall()
                for chunk_id, embedding_text, content, metadata_text in rows:
                    vector = self._parse_vector(embedding_text)
                    if len(vector) != self._pg_dsn.vector_dim:
                        raise WriterError(
                            f"Embedding dimension mismatch for chunk {chunk_id}: {len(vector)}"
                        )
                    if not content:
                        raise WriterError(f"Chunk {chunk_id} has empty content.")
                    try:
                        json.loads(metadata_text or "{}")
                    except json.JSONDecodeError as exc:
                        raise WriterError(f"Invalid metadata JSON for chunk {chunk_id}.") from exc

    def _parse_vector(self, embedding_text: str) -> List[float]:
        """Parse pgvector textual representation back to floats."""
        embedding_text = embedding_text.strip()[1:-1]
        if not embedding_text:
            return []
        return [float(value) for value in embedding_text.split(",")]
