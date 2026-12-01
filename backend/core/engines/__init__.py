from .execution import ExecutionEngine

_LAZY_BASE_EXPORTS = {
    "ProcessingEngine",
    "PandasEngine",
    "ChunkedPandasEngine",
    "DaskEngine",
    "EngineFactory",
}


def __getattr__(name: str):
    if name in _LAZY_BASE_EXPORTS:
        from . import base
        return getattr(base, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
from .format_detector import (
    FormatDetector,
    DatasetFormat,
    FormatMetadata,
    DatasetIngestionError,
    UnsupportedFormatError,
    EmptyDatasetError,
    LegacyExcelFormatError,
    InvalidJSONStructureError,
    CorruptWorkbookError,
    SecurityValidationError,
    ZipBombError
)

__all__ = [
    "ProcessingEngine",
    "PandasEngine",
    "ChunkedPandasEngine",
    "DaskEngine",
    "EngineFactory",
    "ExecutionEngine",
    "FormatDetector",
    "DatasetFormat",
    "FormatMetadata",
    "DatasetIngestionError",
    "UnsupportedFormatError",
    "EmptyDatasetError",
    "LegacyExcelFormatError",
    "InvalidJSONStructureError",
    "CorruptWorkbookError",
    "SecurityValidationError",
    "ZipBombError"
]
