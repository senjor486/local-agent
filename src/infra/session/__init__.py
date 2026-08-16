"""Session package exports with lazy heavy backend loading."""

__all__ = [
    "SessionManager",
    "SessionStorage",
    "DualEventWriter",
    "get_dual_writer",
]


def __getattr__(name: str):
    if name == "SessionManager":
        from src.infra.session.manager import SessionManager

        return SessionManager
    if name == "SessionStorage":
        from src.infra.session.storage import SessionStorage

        return SessionStorage
    if name in {"DualEventWriter", "get_dual_writer"}:
        from src.infra.session import dual_writer

        return getattr(dual_writer, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
