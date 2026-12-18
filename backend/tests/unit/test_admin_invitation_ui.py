from html.parser import HTMLParser
from backend.tests.admin_assets import read_admin_bundle_source, read_admin_page


class _IdCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        self.ids.extend(value for key, value in attrs if key == "id" and value)


def test_admin_invitation_ui_is_superadmin_gated_and_supports_one_time_acceptance():
    admin_html = read_admin_page()
    source = read_admin_bundle_source()

    required_ids = {
        "tab-btn-admin-access",
        "section-admin-access",
        "admin-invitation-form",
        "admin-invitation-token",
        "admin-invitation-accept-step",
        "admin-invitation-accept-token",
        "admin-invitation-new-password",
        "admin-invitation-accept-success",
    }
    parser = _IdCollector()
    parser.feed(admin_html)
    for element_id in required_ids:
        assert parser.ids.count(element_id) == 1

    assert "refreshAdminInvitationAccess();" in source
    assert "_nativeFetch('/api/v1/admin/roles'" in source
    assert "fetch('/api/v1/admin/admin-invitations'" in source
    assert "_nativeFetch('/api/v1/auth/admin/invitations/accept'" in source
    assert "navigator.clipboard.writeText(token)" in source
    assert "function clearAdminInvitationToken()" in source
    assert "clearAdminInvitationToken();" in source
    assert "localStorage.setItem('admin_invitation_token'" not in source
    assert "value=\"Raushan Kumar\"" in source
    assert "value=\"sunil756208@gmail.com\"" in source
    assert "value=\"7562084180\"" in source
