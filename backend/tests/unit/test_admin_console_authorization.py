from pathlib import Path
import inspect

from backend.api.deps import _ADMIN_PERMISSION_PATHS, get_current_admin


def test_admin_console_routes_are_registered_in_rbac_policy():
    expected = {
        ("GET", "/admin/operating-cities"): "admin.governance.manage",
        ("POST", "/admin/operating-cities"): "admin.governance.manage",
        ("PATCH", "/admin/operating-cities/{city_id}"): "admin.governance.manage",
        ("GET", "/location/admin/places"): "admin.zones.manage",
        ("POST", "/location/admin/places"): "admin.zones.manage",
        ("POST", "/location/admin/places/seed"): "admin.zones.manage",
        ("DELETE", "/location/admin/places/{place_id}"): "admin.zones.manage",
        ("GET", "/admin/geofences"): "admin.zones.manage",
        ("GET", "/admin/surge/rules"): "admin.surge.manage",
        ("POST", "/admin/surge/rules"): "admin.surge.manage",
    }

    for route, permission in expected.items():
        assert _ADMIN_PERMISSION_PATHS.get(route) == permission


def test_superadministrator_bypass_remains_after_mfa_and_role_assignment():
    source = inspect.getsource(get_current_admin)

    mfa_check = source.index("if not user.mfa_enabled")
    role_assignment_check = source.index("if not assigned")
    superadmin_bypass = source.index("if any(role.is_superuser")
    route_policy_check = source.index("needed = _ADMIN_PERMISSION_PATHS")

    assert mfa_check < role_assignment_check < superadmin_bypass < route_policy_check


def test_incomplete_admin_mfa_is_reported_as_authentication_failure():
    source = inspect.getsource(get_current_admin)
    mfa_block = source[source.index("if not user.mfa_enabled"):source.index("assigned =")]

    assert "status_code=status.HTTP_401_UNAUTHORIZED" in mfa_block
    assert 'headers={"WWW-Authenticate": "Bearer"}' in mfa_block


def test_admin_console_does_not_reopen_login_for_forbidden_responses():
    html_path = Path(__file__).parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    interceptor_start = html.index("window.fetch = async (input, init = {}) =>")
    interceptor_end = html.index("async function refreshAdminSession()", interceptor_start)
    interceptor = html[interceptor_start:interceptor_end]

    assert "if (res.status === 401)" in interceptor
    assert "else if (res.status === 403)" in interceptor
    assert "openAdminLoginModal();" in interceptor
    assert "showToast(message, 'error');" in interceptor

def test_admin_geofence_panels_render_independently_with_bounded_api_retries():
    html_path = Path(__file__).parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    helper_start = html.index("async function fetchAdminJsonWithRetry")
    helper_end = html.index("let _corridorCoverageLoadPromise", helper_start)
    helper = html[helper_start:helper_end]
    assert "new AbortController()" in helper
    assert "controller.abort()" in helper
    assert "[429, 500, 502, 503, 504]" in helper

    loader_start = html.index("async function loadCorridorsAndCoverageMonitor")
    loader_end = html.index("async function submitCreateCorridor()", loader_start)
    loader = html[loader_start:loader_end]
    assert "corridorRequest" in loader
    assert "monitorRequest" in loader
    assert ".then(corridors =>" in loader
    assert ".then(monitor =>" in loader
    assert "Promise.all([corridorRequest, monitorRequest])" in loader
    assert "Promise.allSettled" not in loader
    assert "'/api/v1/admin/service-area-corridors'" in loader
    assert "'/api/v1/admin/service-areas/coverage-monitor'" in loader

    restore_start = html.index("async function restoreLatestIndiaDistrictImportStatus")
    restore_end = html.index("async function importIndiaDistrictAreas()", restore_start)
    restore = html[restore_start:restore_end]
    assert "fetchAdminJsonWithRetry(" in restore
    assert "'/api/v1/admin/geofences/import/india-districts/latest'" in restore
    assert "headers['Authorization'] = 'Bearer ' + STATE.adminToken" in restore

def test_admin_system_health_renders_payment_diagnostics_without_exposing_secrets():
    html_path = Path(__file__).parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    assert "sys-payment-status" in html
    assert "sys-payment-meta" in html
    assert "sys-payment-activity" in html
    assert "fetch('/health/metrics'" in html
    assert "payment.webhook_events_last_24h" in html
    assert "payment.open_reconciliation_anomalies" in html
    assert "payment.stale_unsettled_payments" in html
    assert "RAZORPAY_KEY_SECRET" not in html
    assert "RAZORPAY_WEBHOOK_SECRET" not in html


def test_admin_driver_area_requests_only_offer_activated_service_areas():
    html_path = Path(__file__).parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    assert "loadDriverAreaRequests();" in html
    assert "String(zone.workflow_status || '').toUpperCase() === 'ACTIVE'" in html
    assert "String(z.workflow_status || '').toUpperCase() === 'ACTIVE'" in html
    assert "'/api/v1/admin/service-area-requests?status=PENDING'" in html
    assert "/service-area-requests/${encodeURIComponent(requestId)}/approve" in html


def test_admin_map_lazy_loads_selected_geofence_geometry():
    html_path = Path(__file__).parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    focus_start = html.index("async function focusGeofenceOnMap(zone)")
    focus_end = html.index("function initCommandMapSearch()", focus_start)
    focus = html[focus_start:focus_end]

    assert "'/api/v1/admin/geofences/' + encodeURIComponent(zone.id)" in focus
    assert "await fetch(" in focus
    assert "if (!_extractZoneGeometry(zone))" in focus
    assert "STATE.geofences[index] = zone" in focus
    assert focus.index("await fetch(") < focus.index("renderGeofencePolygons();")


def test_geofence_corridor_and_supply_panels_have_unique_ids_in_geofences_tab():
    html_path = Path(__file__).parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    geofence_start = html.index('<section id="section-geofences"')
    geofence_end = html.index("</section>", geofence_start)
    geofence_section = html[geofence_start:geofence_end]

    expected_unique_ids = (
        "corridor-name",
        "corridor-type",
        "corridor-origin-city",
        "corridor-dest-city",
        "corridor-max-km",
        "corridor-surcharge",
        "corridor-allow-inactive",
        "corridors-list-body",
        "coverage-monitor-body",
    )
    for element_id in expected_unique_ids:
        marker = f'id="{element_id}"'
        assert html.count(marker) == 1
        assert marker in geofence_section

    assert html.count("<!-- Pan-India Cross-Area Corridors & Supply Monitor -->") == 1
