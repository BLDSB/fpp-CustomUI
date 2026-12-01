"""Settings is folded into groups; every section must still be on the page."""
import re

import pytest

GROUPS = ["appearance", "lighting", "network", "alerts", "pins", "system"]


@pytest.mark.parametrize("is_master", [False, True])
def test_settings_page_groups(app_factory, fpp, is_master):
    client = app_factory().test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
        session["is_master"] = is_master
    html = client.get("/settings").get_data(as_text=True)

    assert re.findall(r'<details class="settings-group" id="group-(\w+)">', html) == GROUPS
    assert html.count("<details") == html.count("</details>")
    for control in ("s-site-name", "btn-save", "s-ui-path", "zones-list", "net-iface",
                    "teth-mode", "remote-card", "usage-card", "s-alert-enabled",
                    "s-cur-pw", "staff-card", "btn-backup", "btn-activity", "btn-reboot-pi"):
        assert html.count(f'id="{control}"') == 1, control
    for control in ("btn-set-menu", "btn-set-master", "btn-reset-terms"):
        assert html.count(f'id="{control}"') == int(is_master), control
