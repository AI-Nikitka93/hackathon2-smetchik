"""Offline deterministic PDF estimator for Russian/Belarusian GOST/SPDS documentation."""

__version__ = "1.3.0-beta"
__all__ = ["__version__", "run_pipeline"]


def __getattr__(name: str):
    if name == "run_pipeline":
        from .pipeline import run_pipeline

        return run_pipeline
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
