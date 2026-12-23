"""Migration routes for semantic-svc — model migration lifecycle.

Extracted from app.py per ADR-0037.
"""

import asyncio
import json
import logging
import os
from contextlib import suppress

from app import (
    COLLECTION_NAME,
    EMBED_DIM,
    EMBED_MODEL_NAME,
    QDRANT_CLIENT_TIMEOUT,
    QDRANT_URL,
    SHADOW_CONFIG,
    _migration,
    _named_vector_name,
    _now_iso,
    _set_active_override,
    _set_migration_task,
    run_inference,
)
from app import (
    app as fastapi_app,
)
from fastapi import APIRouter, HTTPException
from models import MigrationStartRequest, MigrationStatusResponse
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

logger = logging.getLogger(__name__)

router_migration = APIRouter()


# ── Migration logic ────────────────────────────────────────────────


async def _run_backfill(qdrant, target_name: str, target_dim: int):
    """Background task: scroll all points, re-embed with new model, add named vector.

    This runs as an asyncio task and updates _migration state as it progresses.
    """
    logger.info(
        "Migration backfill started: %s (%d) -> %s (%d)",
        EMBED_MODEL_NAME,
        EMBED_DIM,
        target_name,
        target_dim,
    )

    processed = 0
    next_offset: int | None = None
    page_size = 100  # Smaller batch to avoid OOM on large embeddings

    try:
        from sentence_transformers import SentenceTransformer

        target_model = await asyncio.to_thread(SentenceTransformer, target_name)
        model_dim = target_model.get_sentence_embedding_dimension()
        if model_dim is not None and model_dim != target_dim:
            raise ValueError(
                "Loaded migration model dimension differs from configuration"
            )
        total = qdrant.count(COLLECTION_NAME).count
        _migration["docs_total"] = total

        while True:
            page, next_offset = qdrant.scroll(
                COLLECTION_NAME,
                limit=page_size,
                offset=next_offset,
                with_payload=True,
                with_vectors=False,
            )
            if not page:
                break

            nv_name = _named_vector_name(target_name)

            for point in page:
                if point.payload is None:
                    continue
                # If we had original content stored, we'd use that. For backfill,
                # we embed from URL+title as a stopgap. Full re-indexing would
                # re-scrape the source.
                # Embed with the new model
                try:
                    # Use a truncated content signal for backfill embedding
                    signal = f"{point.payload.get('title', '')} {point.payload.get('url', '')}"
                    if not signal.strip():
                        signal = point.payload.get("url", "")

                    def encode_backfill(
                        text: str = signal[:2000], model=target_model
                    ) -> list[float]:
                        return model.encode(text, normalize_embeddings=True).tolist()

                    embedding = await run_inference(
                        "migration_backfill",
                        encode_backfill,
                        priority="maintenance",
                    )
                except Exception as e:
                    logger.warning(
                        "Backfill embed failed for point %s: %s", point.id, e
                    )
                    continue

                if len(embedding) != target_dim:
                    raise ValueError(
                        "Migration model returned an unexpected vector dimension"
                    )

                # Update the point: add named vector + update embedding_models list
                em_raw = point.payload.get("embedding_models", "[]")
                if isinstance(em_raw, list):
                    existing_models = em_raw
                else:
                    existing_models = json.loads(em_raw)
                model_short = _named_vector_name(EMBED_MODEL_NAME)
                target_short = nv_name
                if model_short not in existing_models:
                    existing_models.append(model_short)
                if target_short not in existing_models:
                    existing_models.append(target_short)

                qdrant.upsert(
                    COLLECTION_NAME,
                    points=[
                        models.PointStruct(
                            id=point.id,
                            vector={
                                nv_name: embedding,
                            },
                            payload={
                                "embedding_model": EMBED_MODEL_NAME,
                                "embedding_dim": EMBED_DIM,
                                "embedding_models": existing_models,
                            },
                        )
                    ],
                )
                processed += 1
                if processed % 100 == 0:
                    _migration["docs_processed"] = processed
                    logger.info("Migration backfill: %d / %d", processed, total)

            if next_offset is None:
                break

        _migration["docs_processed"] = processed
        _migration["status"] = "dual_write"
        logger.info(
            "Migration backfill complete: %d / %d documents. Entering dual-write phase.",
            processed,
            total,
        )

    except asyncio.CancelledError:
        _migration["status"] = "idle"
        raise
    except Exception as e:
        _migration["status"] = "idle"
        logger.error("Migration backfill failed (%s)", type(e).__name__)
        raise
    finally:
        with suppress(Exception):
            qdrant.close()


# ── Migration endpoints ───────────────────────────────────────────


def _unique_targets(entries: list[tuple[str, int]]) -> dict[str, int]:
    targets = dict(entries)
    if len(targets) != len(entries):
        raise ValueError("Duplicate migration target")
    return targets


def _require_migration_target(model_id: str, dimension: int) -> str:
    raw = os.getenv("SEMANTIC_MIGRATION_TARGETS", "").strip() or "{}"
    try:
        targets = json.loads(raw, object_pairs_hook=_unique_targets)
        if not isinstance(targets, dict):
            raise ValueError("Expected a model-to-dimension object")
        vectors = {_named_vector_name(EMBED_MODEL_NAME): EMBED_MODEL_NAME}
        for target, size in targets.items():
            vector = _named_vector_name(target)
            if (
                vector == "v_"
                or type(size) is not int
                or size <= 0
                or (vector in vectors and vectors[vector] != target)
                or (target == EMBED_MODEL_NAME and size != EMBED_DIM)
            ):
                raise ValueError("Invalid migration target declaration")
            vectors[vector] = target
    except ValueError as exc:
        raise HTTPException(
            503, "Embedding migration target configuration is invalid"
        ) from exc
    if not targets:
        raise HTTPException(400, "Embedding migration targets are not configured")
    if targets.get(model_id) != dimension:
        raise HTTPException(
            400, "Embedding migration target model and dimension are not authorized"
        )
    return _named_vector_name(model_id)


def _require_target_vector(qdrant: QdrantClient, vector: str, dimension: int) -> None:
    try:
        collection = qdrant.get_collection(COLLECTION_NAME)
    except UnexpectedResponse as exc:
        if exc.status_code == 404:
            raise HTTPException(
                400, "Configure the Qdrant migration collection first"
            ) from exc
        raise HTTPException(503, "Vector index unavailable") from exc
    except Exception as exc:
        raise HTTPException(503, "Vector index unavailable") from exc

    vectors = collection.config.params.vectors
    if not isinstance(vectors, dict) or vector not in vectors:
        raise HTTPException(
            400, "Target named vector is not configured on the collection"
        )
    if vectors[vector].size != dimension:
        raise HTTPException(
            400, "Target named vector dimension differs from the authorized target"
        )


@router_migration.post("/start", status_code=202)
async def migrate_start(body: MigrationStartRequest):
    """Start an embedding model migration (backfill phase).

    Background task scrolls all points, re-embeds with the target
    model, and adds a named vector. Queries continue using the
    active model until cutover.
    """

    if getattr(SHADOW_CONFIG, "pg_only", False):
        raise HTTPException(
            409,
            "Embedding-model migration requires Qdrant; switch to qdrant or pgvector rollback mode first.",
        )

    if _migration["status"] != "idle":
        raise HTTPException(
            409, f"Migration already in progress: {_migration['status']}"
        )

    target_model_id = body.target_model
    target_dim = body.target_dim
    target_vector = _require_migration_target(target_model_id, target_dim)

    # The normal Qdrant bootstrap may create or replace collections. Admission
    # only inspects the existing collection through a dedicated client.
    qdrant = QdrantClient(url=QDRANT_URL, timeout=QDRANT_CLIENT_TIMEOUT)
    try:
        _require_target_vector(qdrant, target_vector, target_dim)
    except Exception:
        with suppress(Exception):
            qdrant.close()
        raise

    prior_state = _migration.copy()
    _migration.update(
        status="backfilling",
        source_model=EMBED_MODEL_NAME,
        source_dim=EMBED_DIM,
        target_model=target_model_id,
        target_dim=target_dim,
        docs_processed=0,
        docs_total=0,
        started_at=_now_iso(),
        completed_at="",
    )
    backfill = _run_backfill(qdrant, target_model_id, target_dim)
    try:
        task = fastapi_app.state.task_tracker.create_background_task(backfill)
    except Exception:
        backfill.close()
        _migration.clear()
        _migration.update(prior_state)
        with suppress(Exception):
            qdrant.close()
        raise
    _set_migration_task(task)

    return {
        "status": "accepted",
        "message": f"Backfill started: {EMBED_MODEL_NAME} -> {target_model_id}",
    }


@router_migration.get("/status", response_model=MigrationStatusResponse)
async def migrate_status():
    """Return migration progress."""
    return MigrationStatusResponse(
        status=_migration["status"],
        source_model=_migration["source_model"],
        source_dim=_migration["source_dim"],
        target_model=_migration["target_model"],
        target_dim=_migration["target_dim"],
        docs_processed=_migration["docs_processed"],
        docs_total=_migration["docs_total"],
        started_at=_migration["started_at"],
        completed_at=_migration["completed_at"],
    )


@router_migration.post("/cutover")
async def migrate_cutover():
    """Switch queries to the new model.

    The in-memory active model override flips to the target model's
    named vector. On container restart, reverts to ACTIVE_EMBED_MODEL
    env var. For permanent cutover, update the env var and restart.
    """

    if getattr(SHADOW_CONFIG, "pg_only", False):
        raise HTTPException(
            409,
            "Embedding-model migration requires Qdrant; switch to qdrant or pgvector rollback mode first.",
        )

    if _migration["status"] != "dual_write":
        raise HTTPException(
            409, f"Cannot cutover: migration status is '{_migration['status']}'"
        )

    if not _migration["target_model"]:
        raise HTTPException(400, "No target model configured")

    target_nv = _named_vector_name(_migration["target_model"])
    _set_active_override(target_nv)
    _migration["status"] = "cutover"
    _migration["completed_at"] = _now_iso()

    logger.info(
        "Migration cutover: active model switched to '%s' (named vector: '%s')",
        _migration["target_model"],
        target_nv,
    )

    return {
        "status": "cutover",
        "active_named_vector": target_nv,
        "message": f"Queries now using '{target_nv}'. "
        f"Update ACTIVE_EMBED_MODEL env var and restart to persist.",
    }
