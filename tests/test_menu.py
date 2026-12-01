"""Master-only hiding of the Custom menu items (Color, Effects, Playlists)."""
import pytest

PAGES = {"color": "/colors", "effects": "/effects", "playlists": "/playlists"}


@pytest.fixture
def app(app_factory, fpp):
    return app_factory(settle=True)


def _login(app, **flags):
    client = app.test_client()
    with client.session_transaction() as s:
        s["logged_in"] = True
        s.update(flags)
    return client


def _links(client, path):
    """How many times the home page (menu entry plus card) links to ``path``."""
    return client.get("/").get_data(as_text=True).count(f'href="{path}"')


def test_everything_is_shown_by_default(app):
    client = _login(app)
    for path in PAGES.values():
        assert _links(client, path) == 2
        assert client.get(path).status_code == 200


@pytest.mark.parametrize("item", PAGES)
def test_hiding_one_item_removes_only_that_one(app, item):
    master = _login(app, is_master=True)
    assert master.post("/api/set-menu", json={item: False}).status_code == 200

    admin = _login(app)
    for name, path in PAGES.items():
        assert _links(admin, path) == (0 if name == item else 2)
        assert admin.get(path).status_code == (302 if name == item else 200)

    assert master.post("/api/set-menu", json={item: True}).status_code == 200
    assert _links(admin, PAGES[item]) == 2


def test_hiding_all_drops_the_custom_menu(app):
    master = _login(app, is_master=True)
    master.post("/api/set-menu", json={name: False for name in PAGES})
    page = master.get("/").get_data(as_text=True)
    assert 'class="nav-dropdown"' not in page
    for path in PAGES.values():
        assert f'href="{path}"' not in page


def test_only_a_master_login_can_change_it(app):
    admin = _login(app)
    assert admin.post("/api/set-menu", json={"color": False}).status_code == 403
    admin.post("/api/settings", json={"hide_color": "1"})     # not a back door
    assert admin.get("/colors").status_code == 200
    assert 'id="btn-set-menu"' not in admin.get("/settings").get_data(as_text=True)
    master = _login(app, is_master=True)
    assert 'id="btn-set-menu"' in master.get("/settings").get_data(as_text=True)


def test_rejects_non_boolean_values(app):
    master = _login(app, is_master=True)
    assert master.post("/api/set-menu", json={"color": "no"}).status_code == 400


def test_backup_carries_the_choice(app):
    master = _login(app, is_master=True)
    master.post("/api/set-menu", json={"effects": False})
    backup = master.get("/api/backup").get_json()
    master.post("/api/set-menu", json={"effects": True})
    from app.routes.settings import apply_ui_backup
    with app.test_request_context():
        apply_ui_backup(backup)
    assert master.get("/effects").status_code == 302


def test_hiding_effects_also_removes_them_from_controls_and_the_builder(app):
    master = _login(app, is_master=True)
    group = "groupHtml('effects'"

    def page(path):
        return master.get(path).get_data(as_text=True)

    assert "if (true) {" in page("/controls") and group in page("/controls")
    assert 'data-tab="effect"' in page("/playlists")

    master.post("/api/set-menu", json={"effects": False})
    assert "if (false) {" in page("/controls")
    assert 'data-tab="effect"' not in page("/playlists")
    assert 'data-tab="scene"' in page("/playlists")


def test_hiding_color_also_removes_scenes(app):
    master = _login(app, is_master=True)

    def page(path):
        return master.get(path).get_data(as_text=True)

    master.post("/api/set-menu", json={"color": False})
    builder = page("/playlists")
    assert 'data-tab="scene"' not in builder
    assert 'class="palette-tab active" data-tab="effect"' in builder
    assert "saved effects and sequences." in builder
    assert page("/controls").count("if (false) {") == 1

    master.post("/api/set-menu", json={"effects": False})
    builder = page("/playlists")
    assert 'class="palette-tab active" data-tab="sequence"' in builder
    assert "saved sequences." in builder
    assert page("/controls").count("if (false) {") == 2
