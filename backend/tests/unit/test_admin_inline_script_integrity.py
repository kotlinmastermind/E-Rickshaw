from pathlib import Path


def test_admin_inline_script_is_closed_and_exposes_inline_tab_handler():
    admin_html = (
        Path(__file__).resolve().parents[3]
        / "backend"
        / "static"
        / "admin"
        / "index.html"
    )
    source = admin_html.read_text(encoding="utf-8")

    assert source.rstrip().endswith("</script>\n</body>\n</html>")
    assert "window.switchTab = switchTab;" in source
    assert "async function adminCancelGiftCard(giftCardId)" in source
    assert "showToast('Gift card cancellation completed.');" in source
