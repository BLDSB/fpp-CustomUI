"""Which build of the UI is running.

``VERSION`` at the repo root names the release. The git commit tells builds
apart between releases. Both are read once per process, so they describe the
code that is actually loaded: files updated underneath a running service do not
show until it restarts.
"""
import functools
import os
import subprocess

_PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@functools.lru_cache(maxsize=None)
def version():
    """The release number, or "" if the VERSION file is missing or unreadable."""
    try:
        with open(os.path.join(_PLUGIN_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeError):
        return ""


@functools.lru_cache(maxsize=None)
def revision():
    """Short git commit hash, or "" for an install that is not a git clone."""
    try:
        return subprocess.run(["git", "-C", _PLUGIN_DIR, "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def label():
    """Text for the Settings footer, e.g. ``Version 1.1.0 (ce8100a)``."""
    text = f"Version {version() or 'unknown'}"
    return f"{text} ({revision()})" if revision() else text


# Read now, at startup, so an update on disk cannot be reported before a restart.
label()
