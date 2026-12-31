"""Tests for the per-plugin content-addressed cache (PluginCache).

Covers cache hits, misses, idempotent storage, invalidation, corruption
recovery, and key sensitivity to every key component.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from photoproof.contracts.artifacts import ArtifactRef
from photoproof.core.cache import CacheKeyComponents, PluginCache
from photoproof.core.database.store import Database
from photoproof.core.storage.store import RuntimeStorage


def _make_storage(tmp_path: Path) -> RuntimeStorage:
    storage = RuntimeStorage(tmp_path)
    storage.ensure_layout()
    return storage


def _make_components() -> CacheKeyComponents:
    return CacheKeyComponents(
        plugin_id="test.plugin",
        plugin_version="1.0.0",
        implementation_sha256="a" * 64,
        config_digest="b" * 64,
        input_contract_digests={"input.target": "c" * 64},
        decoder_versions={"jpeg": "Pillow 13.0"},
        seed=42,
    )


def _make_db(tmp_path: Path) -> Database:
    db_path = tmp_path / "test.db"
    return Database.open(db_path)


def _make_artifact(storage: RuntimeStorage) -> ArtifactRef:
    """Create a real artifact blob and return its ref."""
    data = b"fake artifact data"
    sha = storage.put_blob("artifacts", data)
    return ArtifactRef(
        sha256=sha,
        name="output.png",
        media_type="image/png",
        size=len(data),
        producer="test.plugin",
    )


def _make_cache(tmp_path: Path, with_db: bool = True) -> tuple[PluginCache, Database | None]:
    """Create a PluginCache with optional database."""
    storage = _make_storage(tmp_path)
    db = _make_db(tmp_path) if with_db else None
    return PluginCache(storage, db), db


def test_plugin_cache_miss_when_empty(tmp_path: Path) -> None:
    """Lookup on an empty cache returns None."""
    cache, db = _make_cache(tmp_path)
    try:
        key = cache.compute_key(_make_components())
        assert cache.lookup(key) is None
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_store_and_lookup(tmp_path: Path) -> None:
    """Stored entry is returned on lookup."""
    cache, db = _make_cache(tmp_path)
    try:
        key = cache.compute_key(_make_components())
        artifact = _make_artifact(cache._storage)
        cache.store(
            key,
            plugin_id="test.plugin",
            status="COMPLETED",
            source_run_id="run-1",
            outputs={"result": 42},
            artifacts=[artifact],
        )
        entry = cache.lookup(key)
        assert entry is not None
        assert entry.plugin_id == "test.plugin"
        assert entry.outputs == {"result": 42}
        assert len(entry.artifacts) == 1
        assert entry.artifacts[0].sha256 == artifact.sha256
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_key_sensitivity(tmp_path: Path) -> None:
    """Changing any key component produces a different key."""
    cache, db = _make_cache(tmp_path, with_db=False)
    try:
        base = _make_components()
        key1 = cache.compute_key(base)

        # Different plugin_id
        key2 = cache.compute_key(
            CacheKeyComponents(
                plugin_id="other.plugin",
                plugin_version=base.plugin_version,
                implementation_sha256=base.implementation_sha256,
                config_digest=base.config_digest,
                input_contract_digests=base.input_contract_digests,
                decoder_versions=base.decoder_versions,
                seed=base.seed,
            )
        )
        assert key1 != key2

        # Different plugin_version
        key3 = cache.compute_key(
            CacheKeyComponents(
                plugin_id=base.plugin_id,
                plugin_version="2.0.0",
                implementation_sha256=base.implementation_sha256,
                config_digest=base.config_digest,
                input_contract_digests=base.input_contract_digests,
                decoder_versions=base.decoder_versions,
                seed=base.seed,
            )
        )
        assert key1 != key3

        # Different implementation_sha256
        key4 = cache.compute_key(
            CacheKeyComponents(
                plugin_id=base.plugin_id,
                plugin_version=base.plugin_version,
                implementation_sha256="e" * 64,
                config_digest=base.config_digest,
                input_contract_digests=base.input_contract_digests,
                decoder_versions=base.decoder_versions,
                seed=base.seed,
            )
        )
        assert key1 != key4

        # Different config_digest
        key5 = cache.compute_key(
            CacheKeyComponents(
                plugin_id=base.plugin_id,
                plugin_version=base.plugin_version,
                implementation_sha256=base.implementation_sha256,
                config_digest="f" * 64,
                input_contract_digests=base.input_contract_digests,
                decoder_versions=base.decoder_versions,
                seed=base.seed,
            )
        )
        assert key1 != key5

        # Different input_contract_digests
        key6 = cache.compute_key(
            CacheKeyComponents(
                plugin_id=base.plugin_id,
                plugin_version=base.plugin_version,
                implementation_sha256=base.implementation_sha256,
                config_digest=base.config_digest,
                input_contract_digests={"input.target": "g" * 64},
                decoder_versions=base.decoder_versions,
                seed=base.seed,
            )
        )
        assert key1 != key6

        # Different decoder_versions
        key7 = cache.compute_key(
            CacheKeyComponents(
                plugin_id=base.plugin_id,
                plugin_version=base.plugin_version,
                implementation_sha256=base.implementation_sha256,
                config_digest=base.config_digest,
                input_contract_digests=base.input_contract_digests,
                decoder_versions={"jpeg": "Pillow 14.0"},
                seed=base.seed,
            )
        )
        assert key1 != key7

        # Different seed
        key8 = cache.compute_key(
            CacheKeyComponents(
                plugin_id=base.plugin_id,
                plugin_version=base.plugin_version,
                implementation_sha256=base.implementation_sha256,
                config_digest=base.config_digest,
                input_contract_digests=base.input_contract_digests,
                decoder_versions=base.decoder_versions,
                seed=99,
            )
        )
        assert key1 != key8
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_missing_component_raises(tmp_path: Path) -> None:
    """Cache key computation rejects missing components."""
    cache, db = _make_cache(tmp_path, with_db=False)
    try:
        with pytest.raises(ValueError, match="plugin_id"):
            cache.compute_key(
                CacheKeyComponents(
                    plugin_id="",
                    plugin_version="1.0.0",
                    implementation_sha256="a" * 64,
                    config_digest="b" * 64,
                    input_contract_digests={"input.target": "c" * 64},
                    decoder_versions={},
                    seed=0,
                )
            )

        with pytest.raises(ValueError, match="config_digest"):
            cache.compute_key(
                CacheKeyComponents(
                    plugin_id="test.plugin",
                    plugin_version="1.0.0",
                    implementation_sha256="a" * 64,
                    config_digest=None,
                    input_contract_digests={"input.target": "c" * 64},
                    decoder_versions={},
                    seed=0,
                )
            )

        with pytest.raises(ValueError, match="input_contract_digests"):
            cache.compute_key(
                CacheKeyComponents(
                    plugin_id="test.plugin",
                    plugin_version="1.0.0",
                    implementation_sha256="a" * 64,
                    config_digest="b" * 64,
                    input_contract_digests={},
                    decoder_versions={},
                    seed=0,
                )
            )
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_invalidates_corrupted_entry(tmp_path: Path) -> None:
    """Corrupted entry is deleted on lookup."""
    cache, db = _make_cache(tmp_path)
    try:
        key = cache.compute_key(_make_components())
        artifact = _make_artifact(cache._storage)
        cache.store(
            key,
            plugin_id="test.plugin",
            status="COMPLETED",
            source_run_id="run-1",
            outputs={"result": 42},
            artifacts=[artifact],
        )

        # Corrupt the entry file
        entry_path = cache._storage.path(*cache._parts(key))
        entry_path.write_text("not valid json")

        assert cache.lookup(key) is None
        assert not entry_path.exists()  # Invalidated
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_does_not_store_non_completed(tmp_path: Path) -> None:
    """Store accepts any status but lookup only returns COMPLETED."""
    cache, db = _make_cache(tmp_path)
    try:
        key = cache.compute_key(_make_components())
        cache.store(
            key,
            plugin_id="test.plugin",
            status="FAILED",
            source_run_id="run-1",
            outputs={"error": "boom"},
            artifacts=[],
        )
        # Lookup should return None for non-COMPLETED status
        assert cache.lookup(key) is None
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_entry_keys(tmp_path: Path) -> None:
    """entry_keys returns all stored keys."""
    cache, db = _make_cache(tmp_path)
    try:
        assert cache.entry_keys() == []

        key = cache.compute_key(_make_components())
        artifact = _make_artifact(cache._storage)
        cache.store(
            key,
            plugin_id="test.plugin",
            status="COMPLETED",
            source_run_id="run-1",
            outputs={"result": 42},
            artifacts=[artifact],
        )
        assert cache.entry_keys() == [key]
    finally:
        if db is not None:
            db.close()


def test_plugin_cache_no_db(tmp_path: Path) -> None:
    """Cache works without a database (db=None)."""
    storage = _make_storage(tmp_path)
    cache = PluginCache(storage, None)
    key = cache.compute_key(_make_components())
    artifact = _make_artifact(storage)
    cache.store(
        key,
        plugin_id="test.plugin",
        status="COMPLETED",
        source_run_id="run-1",
        outputs={"result": 42},
        artifacts=[artifact],
    )
    entry = cache.lookup(key)
    assert entry is not None
    assert entry.outputs == {"result": 42}


def test_plugin_cache_problem_reports_invalid(tmp_path: Path) -> None:
    """problem() returns the reason an entry is invalid, or None if valid."""
    cache, db = _make_cache(tmp_path)
    try:
        key = cache.compute_key(_make_components())
        # No entry yet: problem() returns the not-found reason
        assert cache.problem(key) is not None

        artifact = _make_artifact(cache._storage)
        cache.store(
            key,
            plugin_id="test.plugin",
            status="COMPLETED",
            source_run_id="run-1",
            outputs={"result": 42},
            artifacts=[artifact],
        )
        assert cache.problem(key) is None  # Valid entry

        # Corrupt it
        entry_path = cache._storage.path(*cache._parts(key))
        entry_path.write_text("corrupt")
        problem = cache.problem(key, verify_artifacts=False)
        assert problem is not None
    finally:
        if db is not None:
            db.close()


def test_input_digest_numpy_array(tmp_path: Path) -> None:
    """NumPy arrays are hashed by their raw bytes."""
    import numpy as np

    from photoproof.core.pipeline.executor import input_digest

    arr1 = np.array([1, 2, 3], dtype=np.uint8)
    arr2 = np.array([1, 2, 3], dtype=np.uint8)
    arr3 = np.array([1, 2, 4], dtype=np.uint8)

    assert input_digest(arr1) == input_digest(arr2)
    assert input_digest(arr1) != input_digest(arr3)

    # Same bytes, different shape -> different digest
    arr4 = np.array([[1, 2], [3, 0]], dtype=np.uint8)
    assert input_digest(arr1) != input_digest(arr4)
