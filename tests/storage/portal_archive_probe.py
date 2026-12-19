"""Use the disposable PostgreSQL CI fixture to exercise ZIP custody and races."""

import asyncio
import hashlib
import json
import os
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from agent.experimental.artifact_authority import ArtifactAuthority
from agent.experimental.export_jobs import (
    Exports,
    UnavailableError,
    export_completeness,
)
from agent.experimental.portal_presentation import (
    AskArtifactManifest,
    PortalPresentationDraft,
)
from agent.outputs.artifacts import PrivateDownload
from agent.outputs.offline import WHOLE_RUN_WRITER


async def main():
    os.environ["FEATURE_PORTAL_RETAINED_RESEARCH_WHOLE_RUN_EXPORTS"] = "true"
    authority = ArtifactAuthority()
    exports = Exports()
    await exports.install_offline()
    scope, foreign = uuid4(), uuid4()
    await authority.ensure_scope(scope)
    await authority.ensure_scope(foreign)
    objective = "Repeated retained fixture"
    body = b"Exact retained evidence."
    verification = datetime.now(UTC) - timedelta(seconds=1)
    snapshot_id = "captured-source"
    copy = 'Preserved [1]\n\n[1]: <https://example.test/> "Source"\n'
    draft = PortalPresentationDraft(
        profile="ask",
        objective=objective,
        admitted_at=verification,
        verification="citation_validated",
        answer_markdown="Preserved [1]\n",
        copy_markdown=copy,
        sources=(
            {
                "url": "https://example.test/",
                "title": "Source",
                "availability": "retained",
                "snapshot_id": snapshot_id,
            },
        ),
        citations=(
            {
                "index": 1,
                "source_index": 1,
                "url": "https://example.test/",
                "snapshot_id": snapshot_id,
            },
        ),
    )
    knowledge = json.dumps(
        {
            "context": {
                "objective": objective,
                "snapshots": [
                    {
                        "snapshot_id": snapshot_id,
                        "canonical_url": "https://example.test/",
                        "content_digest": hashlib.sha256(body).hexdigest(),
                    }
                ],
            },
        }
    ).encode()
    selection = json.dumps(
        {
            "formats": ["markdown"],
            "snapshots": [],
            "writer": WHOLE_RUN_WRITER,
        },
        sort_keys=True,
    )

    async def commit():
        research, run = uuid4(), uuid4()
        artifact_set = uuid4()
        manifest = AskArtifactManifest(
            artifact_set_id=artifact_set,
            answer_digest=hashlib.sha256(draft.answer_markdown.encode()).hexdigest(),
            copy_digest=hashlib.sha256(copy.encode()).hexdigest(),
            knowledge_digest=hashlib.sha256(knowledge).hexdigest(),
            policy_version="durable-ask/1",
            coverage="citation_validated",
        )
        await authority.commit(
            scope,
            research,
            run,
            artifact_set,
            manifest.model_dump_json().encode(),
            {},
            evidence={snapshot_id: (body, "text/markdown")},
            knowledge=knowledge,
            presentation=draft,
        )
        return research, run

    with tempfile.TemporaryDirectory(prefix="portal-archive-probe-") as directory:
        target = PrivateDownload("fixture", Path(directory), 8192)
        research, run = await commit()
        export_id, job_id, schedule = await exports.admit(
            scope, run, selection, target.revision, "first-click", None
        )
        assert schedule
        assert (
            await exports.admit(
                scope, run, selection, target.revision, "repeat-while-pending", None
            )
        ) == (export_id, job_id, True)
        await exports.generate(scope, export_id, target)
        await exports.publish(scope, export_id, target)
        status = await exports.status(scope, export_id, target.revision)
        assert export_completeness(status) == "complete"
        assert status["expires_at"] == datetime.fromisoformat(
            (await authority.retention(scope, research))["expires_at"]
        )
        assert (
            await exports.admit(
                scope, run, selection, target.revision, "repeat-after-publication", None
            )
        ) == (export_id, job_id, False)
        try:
            await exports.status(foreign, export_id, target.revision)
        except UnavailableError:
            pass
        else:
            raise AssertionError("archive visible outside its owner scope")
        with ZipFile(target.directory / f"gc-{export_id.hex}.zip") as archive:
            assert archive.read("research.md") == copy.encode()
            assert archive.read("sources/0001/content.md.txt") == body

        # The render worker can take time. Deletion must win without waiting
        # for compression and the prepared ZIP must never be published.
        deleted, another_run = await commit()
        doomed, pending, _ = await exports.admit(
            scope, another_run, selection, target.revision, "other-run", None
        )
        await exports.failed(scope, doomed, "fixture generation failure")
        assert (
            await exports.admit(
                scope, another_run, selection, target.revision, "failed-click", None
            )
        ) == (doomed, pending, False)
        reserved = await exports.admit(
            scope,
            another_run,
            selection,
            target.revision,
            "explicit-retry",
            None,
            retry=True,
        )
        assert reserved[0] == doomed and reserved[1] != pending and reserved[2]

        entered, release = threading.Event(), threading.Event()

        class PausedExports(Exports):
            @staticmethod
            def _build(sources, formats, presentation):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("fixture did not release compression")
                return Exports._build(sources, formats, presentation)

        assembling = asyncio.create_task(
            PausedExports().generate(scope, doomed, target)
        )
        try:
            assert await asyncio.to_thread(entered.wait, 4)
            await asyncio.wait_for(authority.delete(scope, deleted), 3)
        finally:
            release.set()
        try:
            await assembling
        except UnavailableError:
            pass
        else:
            raise AssertionError("deleted root published an archive after compression")
        assert sorted(target.stored_ids()) == [export_id]
        assert (await exports.status(scope, export_id, target.revision))[
            "delivery"
        ] == "available"

    print(
        "Whole-run export custody, file fidelity, reuse, retry and deletion fence verified."
    )


if __name__ == "__main__":
    asyncio.run(main())
