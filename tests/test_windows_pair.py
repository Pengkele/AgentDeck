"""Only synthetic test strings. No host credentials, screenshots or files."""

import json
import sys

import pytest

from agentx import windows_pair as pair


_PHONE = {"version": 1, "name": "示例主机", "code": "dummy-pairing-value", "urls": []}
_RECOVERY = "agentx-roam:1:" + "example" * 50


def test_no_roaming_preserves_original_pairing_payload():
    original = json.dumps(_PHONE)
    page, = pair._pages(original)
    assert page.title == "连接 iPhone" and not page.switch
    assert page.code == original
    assert _PHONE["code"] not in repr(page)


def test_paired_owner_sees_only_recovery_until_explicit_switch():
    pages = pair._pages(json.dumps({**_PHONE, "roaming": _RECOVERY}))
    restore, replacement = pages
    assert restore.title == "已配对手机 · 恢复外网"
    assert restore.code == _RECOVERY and _PHONE["code"] not in restore.code
    assert restore.switch == replacement.title == "新手机配对"
    assert "失效" in replacement.hint
    assert json.loads(replacement.code) == _PHONE
    assert _RECOVERY not in replacement.code
    assert _RECOVERY not in repr(pages) and _PHONE["code"] not in repr(pages)


@pytest.mark.parametrize("invalid", [None, "", 1, "agentx-roam:1:", "agentx-roam:2:example"])
def test_invalid_recovery_never_falls_back_to_new_phone(invalid):
    with pytest.raises(ValueError) as failed:
        pair._pages(json.dumps({**_PHONE, "roaming": invalid}))
    assert _PHONE["code"] not in str(failed.value)


@pytest.mark.parametrize(("width", "height", "dpi"), [
    (640, 440, 1), (1024, 700, 2), (1366, 708, 1.5), (1920, 1000, 2), (3840, 2064, 3),
])
def test_integer_zoom_fits_high_dpi_work_area(width, height, dpi):
    w, h, scale = pair._layout(width, height, dpi)
    controls = round(155 * scale)
    side = min(round(420 * scale), w, h - controls)
    for modules in (49, 97, 129, 185):
        zoom = pair._module_pixels(side, modules)
        assert isinstance(zoom, int) and zoom >= 1
        assert modules * zoom <= side < (zoom + 1) * modules
        assert side <= w < width and side + controls <= h < height
    with pytest.raises(ValueError):
        pair._module_pixels(side, side + 1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk layout")
def test_hidden_tk_window_switches_in_place_and_clears_on_expiry(monkeypatch):
    import tkinter as tk

    # Keep this synthetic window withdrawn throughout the test.
    monkeypatch.setattr(tk.Tk, "deiconify", lambda self: None)
    monkeypatch.setattr(tk.Tk, "winfo_fpixels", lambda self, value: 192)
    monkeypatch.setattr(pair, "_work_area", lambda window: (0, 0, 1024, 670))
    monkeypatch.setattr(pair.PairWindow, "_pump", lambda self: None)
    ui = pair.PairWindow()
    try:
        ui(json.dumps({**_PHONE, "roaming": _RECOVERY}))
        root = ui.window
        assert root is not None and root.state() == "withdrawn"
        button, = [w for w in root.winfo_children() if isinstance(w, tk.Button)]
        paper, = [w for w in root.winfo_children() if isinstance(w, tk.Frame)]
        image, = paper.winfo_children()
        previous = None
        for action in ("新手机配对", "返回恢复外网", "新手机配对"):
            if previous:
                button.invoke()
                root.update_idletasks()
            assert button.cget("text") == action
            assert image.cget("image") != previous
            previous = image.cget("image")
            assert image.qr.height() <= paper.winfo_reqheight()
            assert root.winfo_reqheight() + 136 <= 670 and root.winfo_reqwidth() <= 1024
        ui(json.dumps(_PHONE))
        assert ui.window is not root
        assert not any(isinstance(w, tk.Button) for w in ui.window.winfo_children())
    finally:
        ui("")
    assert ui.window is None and ui.timer is None
