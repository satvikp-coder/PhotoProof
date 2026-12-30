"""Per-plugin content-addressed result cache under ``ARE/cache/plugins/<key>.json``.

Each entry caches the outputs of a single plugin invocation, keyed by a Merkle-style
digest covering the plugin identity, version, implementation digest, configuration
digest, input contract digests, decoder versions and seed. Only plugins declared
``deterministic: true`` in their metadata are eligible for caching.

A cache hit restores the plugin's outputs and artifact references (after verifying
the referenced artifacts still exist with the right hash) and records ``cache: hit``
in the plugin's execution record. Non-deterministic plugins are never cached.

Entries are disposable: anything that fails validation (bad shape, missing artifact,
hash mismatch) is invalidated and treated as a miss.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from photoproof.contracts.artifacts import ArtifactRef
from photoproof.contracts.exceptions import StorageError
from photoproof.core.database.store import Database
from photoproof.core.storage.store import RuntimeStorage, canonical_json, sha256_bytes

CACHE_FORMAT = 1
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CacheKeyComponents:
    """All components that contribute to a plugin cache key.

    Changing any component invalidates the cache entry. Missing components
    (None values) are treated as errors: a cache key must be complete to be
    safe.
    """

    plugin_id: str
    plugin_version: str
    implementation_sha256: str
    config_digest: str | None
    input_contract_digests: dict[str, str]  # input_name -> sha256 of contract value
    decoder_versions: dict[str, str]  # format -> version
    seed: int


class CacheEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    format: int
    key: str
    plugin_id: str
    status: str
    source_run_id: str
    outputs: dict[str, Any]
    artifacts: list[ArtifactRef]


class PluginCache:
    """Content-addressed cache for individual plugin results.

    Entries are stored as JSON files under ``ARE/cache/plugins/<key>.json``.
    Only ``deterministic: true`` plugins are eligible; non-deterministic
    plugins are never cached and always re-executed.
    """

    def __init__(self, storage: RuntimeStorage, db: Database | None) -> None:
        self._storage = storage
        self._db = db

    # ------------------------------------------------------------------ key

    def _parts(self, key: str) -> tuple[str, str, str]:
        if len(key) != 64:
            raise StorageError(f"invalid cache key {key!r}")
        return ("cache", "plugins", f"{key}.json")

    def compute_key(self, components: CacheKeyComponents) -> str:
        """Compute a deterministic cache key from plugin identity and inputs.

        Raises ``ValueError`` if any required component is missing, because an
        incomplete key could cause incorrect cache reuse.
        """
        if not components.plugin_id:
            raise ValueError("cache key requires plugin_id")
        if not components.plugin_version:
            raise ValueError("cache key requires plugin_version")
        if not components.implementation_sha256:
            raise ValueError("cache key requires implementation_sha256")
        if components.config_digest is None:
            raise ValueError("cache key requires config_digest")
        if not components.input_contract_digests:
            raise ValueError("cache key requires input_contract_digests")

        return sha256_bytes(
            canonical_json(
                {
                    "format": CACHE_FORMAT,
                    "plugin_id": components.plugin_id,
                    "plugin_version": components.plugin_version,
                    "implementation_sha256": components.implementation_sha256,
                    "config_digest": components.config_digest,
                    "input_contract_digests": components.input_contract_digests,
                    "decoder_versions": components.decoder_versions,
                    "seed": components.seed,
                }
            )
        )

    # ------------------------------------------------------------------ lookup/store

    def lookup(self, key: str, *, verify_artifacts: bool = True) -> CacheEntry | None:
        """Return a validated cache entry, or ``None`` if missing or invalid.

        Invalid entries are deleted (invalidated) before returning ``None``.
        """
        if not self._storage.path(*self._parts(key)).is_file():
            return None
        entry, problem = self._read(key, verify_artifacts=verify_artifacts)
        if problem:
            self.invalidate(key, problem)
            return None
        return entry

    def store(
        self,
        key: str,
        *,
        plugin_id: str,
        status: str,
        source_run_id: str,
        outputs: dict[str, Any],
        artifacts: list[ArtifactRef],
    ) -> None:
        """Persist a completed plugin result to the cache."""
        entry = CacheEntry(
            format=CACHE_FORMAT,
            key=key,
            plugin_id=plugin_id,
            status=status,
            source_run_id=source_run_id,
            outputs=outputs,
            artifacts=artifacts,
        )
        self._storage.write_json(entry.model_dump(mode="json"), *self._parts(key))
        if self._db is not None:
            self._db.record_plugin_cache_entry(key, plugin_id, source_run_id)

    def invalidate(self, key: str, reason: str) -> None:
        """Delete a cache entry, logging the reason."""
        _log.warning("invalidating plugin cache entry", extra={"cache_key": key, "reason": reason})
        self._storage.path(*self._parts(key)).unlink(missing_ok=True)
        if self._db is not None:
            self._db.delete_plugin_cache_entry(key)

    # ------------------------------------------------------------------ internal

    def _read(
        self, key: str, *, verify_artifacts: bool = True
    ) -> tuple[CacheEntry | None, str | None]:
        """Parse and validate an entry: ``(entry, None)`` or ``(None, problem)``."""
        try:
            entry = CacheEntry.model_validate(self._storage.read_json(*self._parts(key)))
        except StorageError as error:
            return None, str(error)
        except ValidationError as error:
            return None, f"entry has an invalid shape ({error.error_count()} errors)"
        if entry.format != CACHE_FORMAT or entry.key != key:
            return None, "entry format or key does not match"
        if entry.status != "COMPLETED":
            return None, "entry records a run that did not complete"
        for artifact in entry.artifacts if verify_artifacts else ():
            if not self._storage.verify_blob("artifacts", artifact.sha256):
                return None, f"artifact {artifact.sha256} is missing or fails its hash check"
        return entry, None

    # ------------------------------------------------------------------ health

    def problem(self, key: str, *, verify_artifacts: bool = True) -> str | None:
        """Why the entry for ``key`` is unusable, or ``None`` if valid.

        With ``verify_artifacts=False`` only the entry itself is checked (fast;
        used at startup). ``lookup`` always verifies before reuse.
        """
        return self._read(key, verify_artifacts=verify_artifacts)[1]

    def entry_keys(self) -> list[str]:
        """Return all cache entry keys."""
        directory = self._storage.root / "cache" / "plugins"
        return sorted(p.stem for p in directory.glob("*.json")) if directory.is_dir() else []
