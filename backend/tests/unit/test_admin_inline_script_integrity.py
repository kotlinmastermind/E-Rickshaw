from backend.tests.admin_assets import read_admin_page, read_admin_script


def test_admin_script_is_external_and_preserves_inline_tab_handlers():
    page = read_admin_page()
    script = read_admin_script()

    assert '<script src="/static/admin/admin.js" defer></script>' in page
    assert '<link rel="stylesheet" href="/static/admin/admin.css">' in page
    assert page.rstrip().endswith("</body>\n</html>")
    assert "window.switchTab = switchTab;" in script
    assert "async function adminCancelGiftCard(giftCardId)" in script
    assert "showToast(\'Gift card cancellation completed.\');" in script
