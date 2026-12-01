"""The build shown at the bottom of Settings."""
import re
from unittest import mock

from app import version


def test_version_file_is_a_release_number():
    assert re.fullmatch(r"\d+\.\d+\.\d+", version.version())


def test_label_with_and_without_git():
    with mock.patch.object(version, "version", return_value="1.2.3"):
        with mock.patch.object(version, "revision", return_value="abc1234"):
            assert version.label() == "Version 1.2.3 (abc1234)"
        with mock.patch.object(version, "revision", return_value=""):
            assert version.label() == "Version 1.2.3"


def test_settings_page_shows_the_build(app_factory):
    app = app_factory()
    client = app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    page = client.get("/settings")
    assert page.status_code == 200
    assert version.label() in page.get_data(as_text=True)
