"""Crossfaded playlists: when to build the file, where it lives, what plays meanwhile.

A playlist with Crossfade ticked is made only of sequences.  FPP can only cut
between playlist entries, so the controller renders the whole run into one new
sequence (see app/fseq_crossfade.py) and the FPP playlist plays that single file.

The build takes seconds, runs in the background, and never blocks a save.  Until
a build is ready — or if it cannot be made — the playlist is written with plain
cuts between its sequences (each repeated for its loops), so a show is never
missing because of this feature.

Each playlist's build is described by a small state file in the instance
directory: a signature of everything the output depends on (the items, loops,
fade, repeat, and each source file's size and modification time), and whether the
build is ready, running or failed.  A changed signature means the file is stale,
so re-uploading a sequence from xLights rebuilds it by itself.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time

from flask import current_app

from app import fseq_crossfade as xf

_logger = logging.getLogger(__name__)

# Generated sequences start with this, so they can be told apart from the user's
# own: hidden from the sequence pickers, left out of backups, cleaned up here.
GENERATED_PREFIX = "Crossfade "

MIN_FADE, MAX_FADE, DEFAULT_FADE = 1, 10, 2     # seconds
MAX_LOOPS = 999

# A build must leave at least this much free on top of the file itself.
FREE_SPACE_MARGIN = 100 * 1024 * 1024

# Bumped when the renderer's output changes, so every playlist is rebuilt.
BUILDER_VERSION = 1

_WATCH_SECONDS = 60

_build_lock = threading.Lock()       # one build at a time: they are CPU and disk heavy
_active = set()                      # playlist ids with a build running in this process
_active_lock = threading.Lock()


# ── Names and paths ──────────────────────────────────────────────────────────

def is_generated(name):
    return str(name).startswith(GENERATED_PREFIX)


def sequences_dir():
    return os.path.join(current_app.config.get("FPP_MEDIA_ROOT", "/home/fpp/media"), "sequences")


def _state_dir():
    path = current_app.config.get("CROSSFADE_STATE_DIR") or os.path.join(current_app.instance_path, "crossfade")
    os.makedirs(path, exist_ok=True)
    return path


def _state_path(playlist_id):
    return os.path.join(_state_dir(), f"{int(playlist_id)}.json")


def _file_name(sequence_name):
    return sequence_name if sequence_name.lower().endswith(".fseq") else f"{sequence_name}.fseq"


def output_name(cp):
    """Name of the file built for a playlist.  The id keeps names unique and
    stable; the title only makes it recognisable in FPP's own lists."""
    title = re.sub(r"[^A-Za-z0-9 _.-]+", "_", cp.name).strip(" .")[:40] or "playlist"
    return f"{GENERATED_PREFIX}{cp.id} - {title}.fseq"


def _sorted_items(cp):
    return sorted(cp.items, key=lambda i: i.position)


def eligible(cp):
    """Crossfade applies only when every item is a sequence."""
    items = cp.items
    return bool(cp.crossfade and items and all(i.item_type == "sequence" for i in items))


def build_items(cp):
    """``[(path, loops)]`` in play order."""
    root = sequences_dir()
    return [(os.path.join(root, _file_name(i.ref_name or "")), max(1, int(i.loops or 1)))
            for i in _sorted_items(cp)]


def _signature(cp, items):
    parts = [BUILDER_VERSION, output_name(cp), int(cp.fade_seconds or DEFAULT_FADE), bool(cp.repeat)]
    for path, loops in items:
        try:
            stat = os.stat(path)
            parts.append([os.path.basename(path), loops, stat.st_size, stat.st_mtime_ns])
        except OSError:
            parts.append([os.path.basename(path), loops, None, None])
    return hashlib.sha1(json.dumps(parts).encode()).hexdigest()


# ── State ────────────────────────────────────────────────────────────────────

def _load(playlist_id):
    try:
        with open(_state_path(playlist_id), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(playlist_id, signature, state, message=""):
    try:
        tmp = _state_path(playlist_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"sig": signature, "state": state, "message": message, "at": time.time()}, fh)
        os.replace(tmp, _state_path(playlist_id))
    except OSError as exc:
        _logger.warning("Could not save crossfade state for playlist %s: %s", playlist_id, exc)


def _is_ready(cp, state, signature):
    return (state.get("sig") == signature and state.get("state") == "ready"
            and os.path.isfile(os.path.join(sequences_dir(), output_name(cp))))


def status(cp):
    """What the builder page shows: ``{"state": ..., "message": ...}``.

    off | unavailable | preparing | ready | failed
    """
    if not cp.crossfade:
        return {"state": "off", "message": ""}
    if not eligible(cp):
        return {"state": "unavailable", "message": "Crossfade works only when every item is a sequence."}
    state = _load(cp.id)
    signature = _signature(cp, build_items(cp))
    if state.get("sig") == signature:
        if state.get("state") == "failed":
            return {"state": "failed", "message": state.get("message", "")}
        if _is_ready(cp, state, signature):
            return {"state": "ready", "message": ""}
    return {"state": "preparing", "message": ""}


def needs_attention(cp):
    """True when the playlist on FPP no longer matches reality: a crossfade
    playlist whose build is missing or out of date and is not already being
    worked on."""
    if not eligible(cp):
        return False
    state = _load(cp.id)
    signature = _signature(cp, build_items(cp))
    if state.get("sig") != signature:
        return True
    if state.get("state") == "ready":
        return not _is_ready(cp, state, signature)
    if state.get("state") == "building":
        with _active_lock:
            return cp.id not in _active
    return False


# ── Building ─────────────────────────────────────────────────────────────────

def ensure(cp):
    """The built file to play for this playlist, or ``None`` to play with cuts.

    Starts a background build when one is needed.  Safe to call as often as
    you like: it does nothing when the file is current, already being built, or
    already known to be unbuildable for the current signature.
    """
    if not eligible(cp):
        discard(cp.id)
        return None

    items = build_items(cp)
    signature = _signature(cp, items)
    state = _load(cp.id)
    if _is_ready(cp, state, signature):
        _remove_other_outputs(cp)
        return output_name(cp)
    if state.get("sig") == signature:
        if state.get("state") == "failed":
            return None
        with _active_lock:
            if state.get("state") == "building" and cp.id in _active:
                return None

    out = os.path.join(sequences_dir(), output_name(cp))
    try:
        xf.check(items)
        needed = xf.estimate_bytes(items)
        free = shutil.disk_usage(sequences_dir()).free
        if needed + FREE_SPACE_MARGIN > free:
            raise xf.FseqError(
                f"there is not enough free space on the controller (needs about {needed // 1_000_000} MB)")
    except (xf.FseqError, OSError) as exc:
        _save(cp.id, signature, "failed", str(exc))
        _logger.info("Crossfade not built for playlist %s: %s", cp.id, exc)
        return None

    with _active_lock:
        _active.add(cp.id)
    _save(cp.id, signature, "building")
    app = current_app._get_current_object()
    args = (app, cp.id, signature, items, out, int(cp.fade_seconds or DEFAULT_FADE) * 1000, bool(cp.repeat))
    if app.config.get("CROSSFADE_INLINE"):
        # Tests build on the spot; the caller is already writing the playlist,
        # so hand it the result instead of republishing from inside it.
        _run(*args, republish=False)
        if _is_ready(cp, _load(cp.id), signature):
            _remove_other_outputs(cp)
            return output_name(cp)
        return None
    else:
        threading.Thread(target=_run, args=args, daemon=True, name=f"crossfade-{cp.id}").start()
    return None


def _run(app, playlist_id, signature, items, out, fade_ms, wrap, republish=True):
    """One build, off the request thread.  Ends by rewriting the FPP playlist,
    which then picks up the new file (or the reason there is none).

    Everything runs inside the app context: this is a bare thread, and saving
    the state needs the app's configuration.
    """
    with app.app_context():
        try:
            with _build_lock:
                _build_one(playlist_id, signature, items, out, fade_ms, wrap)
        finally:
            with _active_lock:
                _active.discard(playlist_id)
        if republish:
            _republish(playlist_id)


def _build_one(playlist_id, signature, items, out, fade_ms, wrap):
    try:
        try:
            os.nice(10)     # a show may be playing; build behind it
        except (AttributeError, OSError):
            pass
        result = xf.build(items, out, fade_ms, wrap)
    except (xf.FseqError, OSError) as exc:
        _save(playlist_id, signature, "failed", str(exc))
        _logger.warning("Crossfade build failed for playlist %s: %s", playlist_id, exc)
    except Exception:
        _save(playlist_id, signature, "failed", "Something went wrong building the crossfade.")
        _logger.exception("Crossfade build crashed for playlist %s", playlist_id)
    else:
        _save(playlist_id, signature, "ready")
        _logger.info("Crossfade built for playlist %s: %.0f s, %.1f MB in %.1f s",
                     playlist_id, result.seconds, result.bytes / 1e6, result.seconds_to_build)


def _republish(playlist_id):
    from app import db
    from app.models import CustomPlaylist
    from app.routes.custom_playlists import _write_custom_playlist
    try:
        cp = db.session.get(CustomPlaylist, playlist_id)
        if cp is None:
            discard(playlist_id)          # deleted while it was building
            return
        _write_custom_playlist(cp)
    except Exception:
        _logger.exception("Could not update playlist %s after its crossfade build", playlist_id)
    finally:
        db.session.remove()


def _remove_other_outputs(cp):
    """Delete this playlist's files from before a rename."""
    keep = output_name(cp)
    prefix = f"{GENERATED_PREFIX}{cp.id} - "
    for name in os.listdir(sequences_dir()):
        if name.startswith(prefix) and name != keep:
            _remove(os.path.join(sequences_dir(), name))


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def discard(playlist_id):
    """Forget a playlist's build: its state and every file made for it."""
    _remove(_state_path(playlist_id))
    prefix = f"{GENERATED_PREFIX}{int(playlist_id)} - "
    try:
        names = os.listdir(sequences_dir())
    except OSError:
        return
    for name in names:
        if name.startswith(prefix):
            _remove(os.path.join(sequences_dir(), name))


# ── Keeping builds current ───────────────────────────────────────────────────

def refresh_stale(app):
    """Rewrite any crossfade playlist whose sources changed.  Catches a
    sequence re-uploaded from xLights between saves, which would otherwise keep
    playing the old built file."""
    from app import db
    from app.models import CustomPlaylist
    from app.routes.custom_playlists import _write_custom_playlist
    with app.app_context():
        try:
            for cp in CustomPlaylist.query.filter_by(crossfade=True).all():
                if needs_attention(cp):
                    _write_custom_playlist(cp)
        except Exception:
            _logger.exception("Crossfade check failed")
        finally:
            db.session.remove()


_thread = None


def _watch(app):
    time.sleep(2 * _WATCH_SECONDS)
    while True:
        refresh_stale(app)
        time.sleep(_WATCH_SECONDS)


def start_watcher(app):
    global _thread
    if _thread is not None:
        return
    _thread = threading.Thread(target=_watch, args=(app,), daemon=True, name="crossfade-watch")
    _thread.start()
