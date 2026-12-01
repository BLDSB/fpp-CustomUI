"""The items under the Custom menu, which a master login can hide.

A hidden item is dropped from the menu and the home page, and its page redirects
home. Only the pages are closed: saved scenes, effects and playlists still play
from Controls and from the schedule.
"""
from functools import wraps

from flask import redirect, url_for

from app import db
from app.models import AppSetting

ITEMS = ("color", "effects", "playlists")


def setting_key(item):
    return f"hide_{item}"


def hidden_when_off(item):
    """Page decorator: send a hidden page back home. Goes under ``login_required``."""
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            row = db.session.get(AppSetting, setting_key(item))
            if row and row.value == "1":
                return redirect(url_for("main.index"))
            return view(*args, **kwargs)
        return wrapper
    return decorator
