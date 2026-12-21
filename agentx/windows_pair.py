"""One ephemeral QR window. The pairing secret never enters a file or argv."""

import asyncio
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import sys

import qrcode

from agentx import __version__


def matrix(payload: str):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    return qr.get_matrix()


@dataclass(frozen=True)
class _Page:
    title: str
    hint: str
    switch: str
    code: str = field(repr=False)


def _pages(payload: str) -> tuple[_Page, ...]:
    """Split the two purposes before rendering. Only one code is ever drawn."""
    pairing = json.loads(payload)
    if not isinstance(pairing, dict):
        raise ValueError("无效的配对信息")
    if "roaming" not in pairing:
        return (_Page("连接 iPhone", "用 AgentX 扫码配对", "", payload),)
    roaming = pairing.pop("roaming")
    prefix = "agentx-roam:1:"
    if not isinstance(roaming, str) or not roaming.startswith(prefix) or not roaming[len(prefix):]:
        # A malformed recovery request must not silently show a replacement code.
        raise ValueError("无效的恢复信息")
    return (
        _Page("已配对手机 · 恢复外网", "用原手机的 AgentX 扫码", "新手机配对", roaming),
        _Page("新手机配对", "配对成功后，原手机将失效", "返回恢复外网",
              json.dumps(pairing, separators=(",", ":"), ensure_ascii=False)),
    )


def _work_area(window):
    if sys.platform == "win32":
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()


def _layout(width: int, height: int, dpi: float):
    # Work-area pixels, reserving native title bar, resize borders and gutters.
    max_width = width - round(32 * dpi)
    max_height = height - round(68 * dpi)
    scale = min(dpi, max_width / 350, max_height / 520)
    return max_width, max_height, scale


def _module_pixels(side: int, modules: int):
    if modules > side:
        raise ValueError("屏幕空间不足")
    return side // modules


class PairWindow:
    def __init__(self):
        self.window = None
        self.timer = None

    def __call__(self, payload: str):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.window:
            self.window.destroy()
            self.window = None
        if not payload:
            return
        import tkinter as tk
        try:
            pages = _pages(payload)
            if sys.platform == "win32":
                ctypes.windll.user32.SetProcessDPIAware()
            window = self.window = tk.Tk()
            window.withdraw()
            window.title(f"AgentX  ·  {__version__}")
            if getattr(sys, "frozen", False):
                try:
                    window.iconbitmap(default=sys.executable)
                except tk.TclError:
                    pass
            window.resizable(False, False)
            window.configure(bg="white")
            window.protocol("WM_DELETE_WINDOW", lambda: self(""))
            left, top, width, height = _work_area(window)
            dpi = window.winfo_fpixels("1i") / 96
            max_width, max_height, scale = _layout(width, height, dpi)
            pad = max(4, round(16 * scale))
            font = ("Microsoft YaHei UI", -max(10, round(14 * scale)))
            title = tk.Label(window, text=pages[0].title, bg="white", fg="#122640",
                             font=("Microsoft YaHei UI", -max(12, round(20 * scale)), "bold"))
            title.pack(pady=(pad, 0))
            paper = tk.Frame(window, bg="white", height=1, width=1)
            paper.pack()
            picture = tk.Label(paper, bg="white", bd=0, highlightthickness=0)
            picture.place(relx=0.5, rely=0.5, anchor="center")
            hint = tk.Label(window, text=pages[0].hint, font=font, bg="white", fg="#526880")
            hint.pack(pady=(0, pad))
            button = None
            if len(pages) > 1:
                button = tk.Button(window, text=pages[0].switch, font=font, bg="#F3F6FB",
                                   fg="#145BDA", activebackground="#DBF1F6", relief="flat",
                                   cursor="hand2", bd=0, padx=pad, pady=pad // 2)
                button.pack(pady=(0, pad))
            # Measure the real fonts, then reserve one square for both modes.
            window.update_idletasks()
            side = min(round(420 * scale), max_width, max_height - window.winfo_reqheight())
            paper.configure(width=side, height=side)

            def render(page: _Page):
                data = matrix(page.code)
                size = len(data)
                image = tk.PhotoImage(master=window, width=size, height=size)
                image.put([["#0b2134" if bit else "#ffffff" for bit in row] for row in data])
                # Replace the image and labels together, without pumping events
                # in between. Keep no image cache of the other code.
                current = image.zoom(_module_pixels(side, size))
                picture.configure(image=current)
                picture.qr = current
                title.configure(text=page.title)
                hint.configure(text=page.hint)
                if button:
                    button.configure(text=page.switch)

            if button:
                index = 0

                def toggle():
                    nonlocal index
                    index = 1 - index
                    try:
                        render(pages[index])
                    except (tk.TclError, ValueError, qrcode.exceptions.DataOverflowError):
                        self("")

                button.configure(command=toggle)
            render(pages[0])
            window.update_idletasks()
            x = left + max(0, max_width - window.winfo_reqwidth()) // 2
            y = top + max(0, max_height - window.winfo_reqheight()) // 2
            window.geometry(f"+{x}+{y}")
            window.deiconify()
            self._pump()
        except (tk.TclError, ValueError, RecursionError, qrcode.exceptions.DataOverflowError):
            # Never log payloads or bubble display failures into the service.
            self("")

    def _pump(self):
        if self.window:
            self.window.update()
        if self.window:
            self.timer = asyncio.get_running_loop().call_later(0.05, self._pump)
