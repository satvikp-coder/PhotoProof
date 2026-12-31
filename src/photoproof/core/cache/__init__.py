"""Content-addressed result caches.

Provides both run-level (:class:`RunCache`) and per-plugin
(:class:`PluginCache`) caching. Run-level cache is the first check;
per-plugin cache is a finer-grained optimization enabled via
``cache.plugin_level`` feature flag.
"""

from photoproof.core.cache.plugin_cache import CacheEntry, CacheKeyComponents, PluginCache
from photoproof.core.cache.run_cache import CacheEntry as RunCacheEntry
from photoproof.core.cache.run_cache import RunCache, cache_key

__all__ = [
    "CacheEntry",
    "CacheKeyComponents",
    "PluginCache",
    "RunCache",
    "RunCacheEntry",
    "cache_key",
]
