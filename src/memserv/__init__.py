"""memserv: harness-agnostic memory over a Markdown store."""

try:
    from importlib.metadata import version as _v
    __version__ = _v("memserv")
except Exception:  # noqa: BLE001  (running from a source tree without metadata)
    __version__ = "0.0.0+src"
