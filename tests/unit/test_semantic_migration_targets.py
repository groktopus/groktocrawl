"""Exercise exact migration admission without opening a model or data store."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException


@pytest.fixture
def migration(monkeypatch):
    import app as semantic
    import router_migration as routes

    monkeypatch.delenv("SEMANTIC_MIGRATION_TARGETS", raising=False)
    monkeypatch.setattr(routes, "SHADOW_CONFIG", SimpleNamespace(pg_only=False))
    monkeypatch.setattr(routes, "_migration", {**semantic._migration, "status": "idle"})
    qdrant = Mock()
    monkeypatch.setattr(routes, "QdrantClient", Mock(return_value=qdrant))
    monkeypatch.setattr(routes, "_set_migration_task", Mock())
    monkeypatch.setattr(routes, "_set_active_override", Mock())
    return routes, qdrant


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "target", "size", "status"),
    [
        (None, "approved-org/embedding-v2", 768, 400),
        ('{"approved-org/embedding-v2":768}', "other-org/embedding-v2", 768, 400),
        ('{"approved-org/embedding-v2":768}', "approved-org/embedding-v2", 769, 400),
        ('{"approved-org/embedding-v2":true}', "approved-org/embedding-v2", 1, 503),
        ('{"embedding":768,"embedding":512}', "embedding", 512, 503),
        ('{"other-org/bge-m3":1024}', "other-org/bge-m3", 1024, 503),
        ('{"a/embedding":768,"b/embedding":768}', "a/embedding", 768, 503),
    ],
)
async def test_rejects_unapproved_migration_before_qdrant(
    monkeypatch, migration, configured, target, size, status
):
    from models import MigrationStartRequest

    routes, _ = migration
    if configured is not None:
        monkeypatch.setenv("SEMANTIC_MIGRATION_TARGETS", configured)
    before = routes._migration.copy()
    with pytest.raises(HTTPException) as error:
        await routes.migrate_start(
            MigrationStartRequest(target_model=target, target_dim=size)
        )
    assert error.value.status_code == status
    assert routes._migration == before
    routes.QdrantClient.assert_not_called()
    routes._set_migration_task.assert_not_called()


def _collection(vectors):
    return SimpleNamespace(
        config=SimpleNamespace(params=SimpleNamespace(vectors=vectors))
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vectors",
    [
        SimpleNamespace(size=768),
        {"v_other": SimpleNamespace(size=768)},
        {"v_embedding-v2": SimpleNamespace(size=1)},
    ],
)
async def test_unusable_collection_is_read_only(monkeypatch, migration, vectors):
    from models import MigrationStartRequest

    routes, qdrant = migration
    monkeypatch.setenv(
        "SEMANTIC_MIGRATION_TARGETS", '{"approved-org/embedding-v2":768}'
    )
    qdrant.get_collection.return_value = _collection(vectors)
    before = routes._migration.copy()
    with pytest.raises(HTTPException) as error:
        await routes.migrate_start(
            MigrationStartRequest(
                target_model="approved-org/embedding-v2", target_dim=768
            )
        )
    assert error.value.status_code == 400
    assert routes._migration == before
    assert [call[0] for call in qdrant.mock_calls] == ["get_collection", "close"]
    routes._set_migration_task.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "dimension"), [("BAAI/bge-m4", 2048), ("/models/custom-v2", 2)]
)
async def test_operator_target_keeps_exact_identity_until_explicit_cutover(
    monkeypatch, migration, target, dimension
):
    from models import MigrationStartRequest

    routes, qdrant = migration
    monkeypatch.setenv("SEMANTIC_MIGRATION_TARGETS", json.dumps({target: dimension}))
    slot = routes._named_vector_name(target)
    qdrant.get_collection.return_value = _collection(
        {slot: SimpleNamespace(size=dimension)}
    )
    backfill = AsyncMock()
    monkeypatch.setattr(routes, "_run_backfill", backfill)

    def schedule(coroutine):
        coroutine.close()
        return object()

    monkeypatch.setattr(
        routes.fastapi_app.state,
        "task_tracker",
        SimpleNamespace(create_background_task=Mock(side_effect=schedule)),
        raising=False,
    )
    result = await routes.migrate_start(
        MigrationStartRequest(target_model=target, target_dim=dimension)
    )
    assert result["status"] == "accepted"
    backfill.assert_called_once_with(qdrant, target, dimension)
    assert routes._migration["target_model"] == target
    assert routes._migration["status"] == "backfilling"
    routes._set_active_override.assert_not_called()
    with pytest.raises(HTTPException) as error:
        await routes.migrate_cutover()
    assert error.value.status_code == 409
    routes._migration["status"] = "dual_write"
    assert (await routes.migrate_cutover())["active_named_vector"] == slot
    routes._set_active_override.assert_called_once_with(slot)


@pytest.mark.asyncio
async def test_backfill_rechecks_loaded_dimension_before_store_access(
    monkeypatch, migration
):
    routes, qdrant = migration
    model = Mock()
    model.get_sentence_embedding_dimension.return_value = 1
    loader = Mock(return_value=model)
    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=loader),
    )

    routes._migration["status"] = "backfilling"
    with pytest.raises(ValueError, match="dimension differs"):
        await routes._run_backfill(qdrant, "/models/custom-v2", 2)
    loader.assert_called_once_with("/models/custom-v2")
    assert [call[0] for call in qdrant.mock_calls] == ["close"]
    assert routes._migration["status"] == "idle"


@pytest.mark.asyncio
async def test_failed_task_admission_restores_migration_state(monkeypatch, migration):
    from models import MigrationStartRequest

    routes, qdrant = migration
    target = "approved-org/embedding-v2"
    monkeypatch.setenv("SEMANTIC_MIGRATION_TARGETS", json.dumps({target: 768}))
    slot = routes._named_vector_name(target)
    qdrant.get_collection.return_value = _collection({slot: SimpleNamespace(size=768)})
    monkeypatch.setattr(
        routes.fastapi_app.state,
        "task_tracker",
        SimpleNamespace(
            create_background_task=Mock(side_effect=RuntimeError("tracker unavailable"))
        ),
        raising=False,
    )
    before = routes._migration.copy()
    with pytest.raises(RuntimeError, match="tracker unavailable"):
        await routes.migrate_start(
            MigrationStartRequest(target_model=target, target_dim=768)
        )
    assert routes._migration == before
    assert [call[0] for call in qdrant.mock_calls] == ["get_collection", "close"]
    routes._set_migration_task.assert_not_called()
