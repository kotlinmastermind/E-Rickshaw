from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def test_kyc_reviewer_uses_driver_scoped_feed_when_combined_live_feed_is_forbidden():
    admin_html = (_repo_root() / "backend" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    admin_deps = (_repo_root() / "backend" / "api" / "deps.py").read_text(encoding="utf-8")

    # The combined feed intentionally remains protected by ride-read permission.
    assert '("GET", "/admin/live-feed"): "admin.rides.read"' in admin_deps
    # The separate driver list is the narrower endpoint available to a KYC reviewer.
    assert '("GET", "/admin/drivers"): "admin.drivers.read"' in admin_deps
    assert "if (res.status === 403) {" in admin_html
    assert "liveFeedForbidden = true;" in admin_html
    assert "fetch('/api/v1/admin/drivers', { headers: driverHeaders })" in admin_html
    assert "data_scope: 'KYC_ONLY'" in admin_html
    assert "kycDriverListLoaded = true;" in admin_html
    assert "KYC REVIEW ACCESS" in admin_html
    assert "STATE.adminDataScope === 'kyc'" in admin_html
    assert "const expectedKycFeedDenial = url.startsWith('/api/v1/admin/live-feed');" in admin_html
    assert "if (!expectedKycFeedDenial && now - _lastAdminForbiddenToastAt > 3000)" in admin_html
    assert "function applyAdminDataScope(scope)" in admin_html
    assert "'map', 'rides', 'customers', 'giftcards', 'payouts'" in admin_html
    assert "switchTab('drivers');" in admin_html
    assert "kycDriverListLoaded;" in admin_html
    assert "if (STATE.adminDataScope === 'kyc')" in admin_html
    assert "fetch('/api/v1/admin/drivers'" in admin_html


def test_kyc_reviewer_view_does_not_offer_out_of_scope_operational_controls():
    admin_html = (_repo_root() / "backend" / "static" / "admin" / "index.html").read_text(encoding="utf-8")

    assert 'id="kyc-reviewer-scope-notice"' in admin_html
    assert "driver.duty_status_available: false" not in admin_html
    assert "duty_status_available: false" in admin_html
    assert "vehicle_data_available: false" in admin_html
    assert "Locate on Map" in admin_html
    assert "const locateAction = kycOnlyView ? ''" in admin_html

    # Driver approval, fleet assignment and vehicle-inspection decisions require
    # stronger permissions than the KYC Reviewer role and must remain hidden.
    assert 'id="modal-kyc-admin-approval-actions"' in admin_html
    assert "classList.toggle('hidden', STATE.adminDataScope === 'kyc')" in admin_html
    assert "STATE.adminDataScope !== 'kyc' && ['SUBMITTED', 'PENDING_VERIFICATION']" in admin_html
    assert "Fleet activation and assignment are outside KYC Reviewer permissions." in admin_html
    assert "STATE.adminDataScope !== 'kyc' && item && item.record_status === 'VERIFIED'" in admin_html
    assert "applyAdminDataScope(\'kyc\');" in admin_html
    assert "const driverResponse = await fetch(\'/api/v1/admin/drivers\'" in admin_html
    assert "if (STATE.adminDataScope !== \'kyc\')" in admin_html
    assert "initWebSocket();" in admin_html

