"""Forensic evaluation dataset adapters."""

from .base import DatasetAdapter, DatasetManifest, SampleCategory, SampleManifest
from .casia2 import Casia2Adapter
from .comofod import ComofodAdapter
from .coverage import CoverageAdapter
from .micc_f220 import MiccF220Adapter
from .synthetic import SyntheticDatasetGenerator

__all__ = [
    "Casia2Adapter",
    "ComofodAdapter",
    "CoverageAdapter",
    "DatasetAdapter",
    "DatasetManifest",
    "MiccF220Adapter",
    "SampleCategory",
    "SampleManifest",
    "SyntheticDatasetGenerator",
]

#: All dataset adapters available for evaluation.
DATASET_ADAPTERS: dict[str, type[DatasetAdapter]] = {
    "comofod": ComofodAdapter,
    "coverage": CoverageAdapter,
    "casia_v2": Casia2Adapter,
    "micc_f220": MiccF220Adapter,
}
