from __future__ import annotations

import inspect

from landlens_v2.ingestion.repository import SqlAlchemyIngestionRepository
from landlens_v2.ingestion.spatial_repository import SqlAlchemySpatialLayerRepository


def test_running_job_creation_never_commits_candidate_dataset_or_artifact_metadata():
    for repository in (SqlAlchemyIngestionRepository, SqlAlchemySpatialLayerRepository):
        source = inspect.getsource(repository.start_job)
        assert ".commit(" not in source


def test_success_and_failed_audit_are_the_only_repository_commit_boundaries():
    for repository in (SqlAlchemyIngestionRepository, SqlAlchemySpatialLayerRepository):
        assert ".commit(" in inspect.getsource(repository.finish_job)
        assert ".commit(" in inspect.getsource(repository.record_failed_job)
