"""Crossfade and loops in user-built playlists, through the real routes.

FPP is faked (``fpp``), and the media directory is a temp folder holding real
FSEQ files, so each test can see exactly what the controller would be given and
what file it would play.
"""
import io
import os
import zipfile

import pytest
from fseq_helpers import read_fseq, solid, write_fseq

from app import crossfade_playlists as cp_mod
from app import db, fpp_backup
from app.models import CustomPlaylist


@pytest.fixture
def media(tmp_path):
    (tmp_path / "sequences").mkdir()
    return tmp_path


@pytest.fixture
def client(app_factory, fpp, media, tmp_path):
    app = app_factory()
    app.config["FPP_MEDIA_ROOT"] = str(media)
    app.config["CROSSFADE_STATE_DIR"] = str(tmp_path / "state")
    app.config["CROSSFADE_INLINE"] = True          # build on the spot, not in a thread
    client = app.test_client()
    with client.session_transaction() as s:
        s["logged_in"] = True
    client.app = app
    client.media = media
    return client


def seq(media, name, value, count=40, **kw):
    return write_fseq(media / "sequences" / name, solid(value, count), **kw)


def body(items, **extra):
    data = {"name": "Show", "repeat": True, "items": items}
    data.update(extra)
    return data


def sequence(name, loops=1):
    return {"item_type": "sequence", "ref_name": name, "loops": loops}


def entries(fpp, name="Show"):
    return fpp.playlists[name]["mainPlaylist"]


def test_crossfade_plays_one_built_file(client, fpp, media):
    seq(media, "a.fseq", 200, count=80)
    seq(media, "b.fseq", 100, count=80)
    resp = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq", 2), sequence("b.fseq")], crossfade=True, fade_seconds=1))
    assert resp.status_code == 201, resp.get_json()
    made = resp.get_json()
    assert made["crossfade_status"] == {"state": "ready", "message": ""}

    played = entries(fpp)
    assert len(played) == 1 and played[0]["playOnce"] == 1
    name = played[0]["sequenceName"]
    assert name == f"Crossfade {made['id']} - Show.fseq"
    frames, _ = read_fseq(media / "sequences" / name)
    # 160 + 80 frames, minus a 1 s (40 frame) fade between them and another wrapping round
    assert len(frames) == 240 - 40 - 40
    assert (media / "sequences" / (name + ".partial")).exists() is False


def test_without_crossfade_loops_are_listed_that_many_times(client, fpp, media):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    resp = client.post("/api/custom-playlists", json=body([sequence("a.fseq", 3), sequence("b.fseq")]))
    assert resp.status_code == 201
    assert [e["sequenceName"] for e in entries(fpp)] == ["a.fseq"] * 3 + ["b.fseq"]
    assert all(e["playOnce"] == 1 for e in entries(fpp))


def test_loops_are_kept_and_bounded(client, fpp, media):
    seq(media, "a.fseq", 200)
    made = client.post("/api/custom-playlists", json=body([sequence("a.fseq", 5000)])).get_json()
    assert made["items"][0]["loops"] == 999
    made = client.post("/api/custom-playlists", json=body([sequence("a.fseq", "x")], name="Two"))
    assert made.status_code == 400 and "Loops" in made.get_json()["error"]


def test_crossfade_is_refused_with_scenes_or_randomize(client, fpp, media):
    seq(media, "a.fseq", 200)
    scene = client.post("/api/scenes", json={"name": "Warm", "zones": {"Zone 1": "#ff8800"}}).get_json()
    mixed = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), {"item_type": "scene", "ref_id": scene["id"], "duration": 10}], crossfade=True))
    assert mixed.status_code == 400 and "every item is a sequence" in mixed.get_json()["error"]

    shuffled = client.post("/api/custom-playlists", json=body([sequence("a.fseq")], crossfade=True, random=True))
    assert shuffled.status_code == 400 and "Randomize" in shuffled.get_json()["error"]
    assert "Show" not in fpp.playlists


def test_fade_length_is_bounded(client, media):
    seq(media, "a.fseq", 200)
    made = client.post("/api/custom-playlists", json=body([sequence("a.fseq")], crossfade=True, fade_seconds=99))
    assert made.get_json()["fade_seconds"] == 10


@pytest.mark.parametrize("kwargs,message", [
    ({"step_ms": 40}, "different frame times"),
    ({"flags20": 3}, "compression is not supported"),
])
def test_an_unbuildable_playlist_falls_back_to_normal_cuts(client, fpp, media, kwargs, message):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100, **kwargs)
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq", 2), sequence("b.fseq")], crossfade=True)).get_json()
    assert made["crossfade_status"]["state"] == "failed"
    assert message in made["crossfade_status"]["message"]
    assert [e["sequenceName"] for e in entries(fpp)] == ["a.fseq", "a.fseq", "b.fseq"]
    assert not [n for n in os.listdir(media / "sequences") if n.startswith("Crossfade")]
    listed = client.get("/api/custom-playlists").get_json()[0]
    assert listed["crossfade_status"]["state"] == "failed" and listed["crossfade"] is True


def test_not_enough_disk_space_falls_back(client, fpp, media, monkeypatch):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    monkeypatch.setattr(cp_mod.shutil, "disk_usage", lambda _p: type("U", (), {"free": 1000})())
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    assert made["crossfade_status"]["state"] == "failed"
    assert "free space" in made["crossfade_status"]["message"]
    assert len(entries(fpp)) == 2


def test_playing_with_cuts_until_the_background_build_finishes(client, fpp, media, monkeypatch):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    client.app.config["CROSSFADE_INLINE"] = False
    started = []
    monkeypatch.setattr(cp_mod, "_run", lambda *args, **kw: started.append(args))

    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    assert made["crossfade_status"]["state"] == "preparing"
    assert [e["sequenceName"] for e in entries(fpp)] == ["a.fseq", "b.fseq"]      # cuts for now
    assert len(started) == 1

    # Saving again while that build is "running" must not start a second one.
    cp_mod._active.add(made["id"])
    try:
        client.put(f"/api/custom-playlists/{made['id']}", json=body(
            [sequence("a.fseq"), sequence("b.fseq")], crossfade=True))
        assert len(started) == 1
    finally:
        cp_mod._active.discard(made["id"])

    # The build finishes: the same call the worker thread makes switches the playlist over.
    monkeypatch.undo()
    cp_mod._run(*started[0])
    assert len(entries(fpp)) == 1
    assert entries(fpp)[0]["sequenceName"].startswith(f"Crossfade {made['id']} - ")


def test_a_replaced_sequence_rebuilds_before_it_plays(client, fpp, media):
    a = seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    built = media / "sequences" / entries(fpp)[0]["sequenceName"]
    before = built.read_bytes()

    write_fseq(a, solid(50, 40))                     # re-uploaded from the sequencer
    os.utime(a, ns=(10**18, 10**18))
    client.post("/api/playlists/Show/play", json={})    # (the fake player has no start command)
    assert built.read_bytes() != before
    assert read_fseq(built)[0][0][0] < 200           # now built from the new look
    assert entries(fpp)[0]["sequenceName"] == built.name
    assert client.get("/api/custom-playlists").get_json()[0]["id"] == made["id"]


def test_the_background_check_catches_a_replaced_sequence(client, fpp, media):
    a = seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    client.post("/api/custom-playlists", json=body([sequence("a.fseq"), sequence("b.fseq")], crossfade=True))
    built = media / "sequences" / entries(fpp)[0]["sequenceName"]
    before = built.read_bytes()

    cp_mod.refresh_stale(client.app)
    assert built.read_bytes() == before              # nothing changed: nothing rebuilt

    write_fseq(a, solid(60, 40))
    os.utime(a, ns=(10**18, 10**18))
    cp_mod.refresh_stale(client.app)
    assert built.read_bytes() != before


def test_a_vanished_build_is_made_again(client, fpp, media):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    client.post("/api/custom-playlists", json=body([sequence("a.fseq"), sequence("b.fseq")], crossfade=True))
    built = media / "sequences" / entries(fpp)[0]["sequenceName"]
    built.unlink()
    cp_mod.refresh_stale(client.app)
    assert built.exists()


def test_renaming_moves_the_built_file(client, fpp, media):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    client.put(f"/api/custom-playlists/{made['id']}", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True, name="Evening"))
    names = [n for n in os.listdir(media / "sequences") if n.startswith("Crossfade")]
    assert names == [f"Crossfade {made['id']} - Evening.fseq"]
    assert entries(fpp, "Evening")[0]["sequenceName"] == names[0]


def test_unticking_crossfade_removes_the_file(client, fpp, media):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    client.put(f"/api/custom-playlists/{made['id']}", json=body([sequence("a.fseq"), sequence("b.fseq")]))
    assert not [n for n in os.listdir(media / "sequences") if n.startswith("Crossfade")]
    assert [e["sequenceName"] for e in entries(fpp)] == ["a.fseq", "b.fseq"]


def test_deleting_the_playlist_removes_the_file_and_its_state(client, fpp, media, tmp_path):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    assert client.delete(f"/api/custom-playlists/{made['id']}").status_code == 200
    assert os.listdir(media / "sequences") == ["a.fseq", "b.fseq"]
    assert os.listdir(tmp_path / "state") == []


def test_a_playlist_deleted_while_building_leaves_nothing_behind(client, fpp, media, monkeypatch):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    client.app.config["CROSSFADE_INLINE"] = False
    started = []
    monkeypatch.setattr(cp_mod, "_run", lambda *args, **kw: started.append(args))
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True)).get_json()
    client.delete(f"/api/custom-playlists/{made['id']}")
    monkeypatch.undo()
    cp_mod._run(*started[0])
    assert os.listdir(media / "sequences") == ["a.fseq", "b.fseq"]


def test_generated_files_are_hidden_and_lengths_are_reported(client, fpp, media):
    seq(media, "a.fseq", 200, count=80)               # 80 frames x 25 ms = 2 s
    seq(media, "b.fseq", 100)
    client.post("/api/custom-playlists", json=body([sequence("a.fseq"), sequence("b.fseq")], crossfade=True))
    assert any(n.startswith("Crossfade") for n in os.listdir(media / "sequences"))

    real_handle = fpp.handle
    fpp.handle = lambda method, url, **kw: (
        type(real_handle("GET", "/api/playlists"))(["a.fseq", "b.fseq", "Crossfade 1 - Show.fseq"])
        if url.endswith("/sequence") else real_handle(method, url, **kw))
    assert client.get("/api/sequences").get_json()["sequences"] == ["a.fseq", "b.fseq"]

    lengths = client.get("/api/sequences/lengths").get_json()["lengths"]
    assert lengths == {"a.fseq": 2.0, "b.fseq": 1.0}


def test_lengths_are_empty_without_a_media_directory(client, media):
    client.app.config["FPP_MEDIA_ROOT"] = str(media / "missing")
    assert client.get("/api/sequences/lengths").get_json() == {"lengths": {}}


def test_the_playlist_page_offers_loops_and_crossfade(client):
    page = client.get("/playlists").get_data(as_text=True)
    assert 'id="pl-crossfade"' in page and 'id="pl-fade"' in page and "item-loops" in page


# ── Backup, restore and upgrade ──────────────────────────────────────────────

def test_backup_round_trip_keeps_loops_and_crossfade(client, fpp, media):
    from app.routes.settings import apply_ui_backup, build_ui_payload
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq", 4), sequence("b.fseq", 2)], crossfade=True, fade_seconds=3))
    with client.app.app_context():
        payload = build_ui_payload()
        saved = payload["custom_playlists"][0]
        assert saved["crossfade"] is True and saved["fade_seconds"] == 3
        assert [i["loops"] for i in saved["items"]] == [4, 2]

        CustomPlaylist.query.delete()
        db.session.commit()
        assert apply_ui_backup(payload) is None
        restored = CustomPlaylist.query.one()
        assert restored.crossfade is True and restored.fade_seconds == 3
        assert [i.loops for i in restored.items] == [4, 2]
    assert len(entries(fpp)) == 1                     # and the file is built again


def test_a_backup_from_before_crossfade_restores_as_off(client, fpp, media):
    from app.routes.settings import apply_ui_backup, build_ui_payload
    seq(media, "a.fseq", 200)
    client.post("/api/custom-playlists", json=body([sequence("a.fseq")]))
    with client.app.app_context():
        payload = build_ui_payload()
        for playlist in payload["custom_playlists"]:
            playlist.pop("crossfade"), playlist.pop("fade_seconds")
            for item in playlist["items"]:
                item.pop("loops")
        assert apply_ui_backup(payload) is None
        restored = CustomPlaylist.query.one()
        assert restored.crossfade is False and restored.fade_seconds == 2
        assert [i.loops for i in restored.items] == [1]


def test_full_backups_leave_out_generated_files(client, fpp, media):
    seq(media, "a.fseq", 200)
    seq(media, "b.fseq", 100)
    client.post("/api/custom-playlists", json=body([sequence("a.fseq"), sequence("b.fseq")], crossfade=True))
    assert any(n.startswith("Crossfade") for n in os.listdir(media / "sequences"))
    with client.app.app_context():
        archive = b"".join(fpp_backup.iter_archive({"sequences"}))
        members = zipfile.ZipFile(io.BytesIO(archive)).namelist()
        assert sorted(m for m in members if m.startswith("media/sequences/")) == [
            "media/sequences/a.fseq", "media/sequences/b.fseq"]
        assert fpp_backup.survey()["sequences"]["files"] == 2


def test_an_older_database_gains_the_new_columns(client):
    from sqlalchemy import text

    from app import _add_missing_columns
    with client.app.app_context():
        for table, column in (("custom_playlists", "crossfade"), ("custom_playlists", "fade_seconds"),
                              ("custom_playlist_items", "loops")):
            db.session.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        db.session.commit()
        _add_missing_columns(client.app)
        for table, column in (("custom_playlists", "crossfade"), ("custom_playlists", "fade_seconds"),
                              ("custom_playlist_items", "loops")):
            assert any(r[1] == column for r in db.session.execute(text(f"PRAGMA table_info({table})")))


def test_xlights_style_compressed_sequences_are_crossfaded(client, fpp, media):
    seq(media, "a.fseq", 200, count=80, compression="zlib", block_frames=16)
    seq(media, "b.fseq", 100, count=80, compression="zlib", block_frames=16)
    made = client.post("/api/custom-playlists", json=body(
        [sequence("a.fseq"), sequence("b.fseq")], crossfade=True, fade_seconds=1)).get_json()
    assert made["crossfade_status"]["state"] == "ready"
    assert [e["sequenceName"] for e in entries(fpp)] == ["Crossfade 1 - Show.fseq"]
