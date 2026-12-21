"""One ephemeral QR window. The pairing secret never enters a file or argv."""

import asyncio
import ctypes
import sys

import qrcode

from agentx import __version__


def matrix(payload: str):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    return qr.get_matrix()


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
            ctypes.windll.user32.SetProcessDPIAware()
            window = self.window = tk.Tk()
            window.title(f"AgentX  ·  {__version__}")
            if getattr(sys, "frozen", False):
                try:
                    window.iconbitmap(default=sys.executable)
                except tk.TclError:
                    pass
            window.resizable(False, False)
            window.configure(bg="white")
            window.protocol("WM_DELETE_WINDOW", lambda: self(""))
            data = matrix(payload)
            size = len(data)
            # Integer scaling keeps modules sharp, including high-density payloads.
            dpi = window.winfo_fpixels("1i") / 96
            scale = max(2, round(min(395 * dpi, window.winfo_screenheight() * 0.58) / size))
            image = tk.PhotoImage(width=size, height=size)
            image.put([["#0b2134" if bit else "#ffffff" for bit in row] for row in data])
            window.qr = image.zoom(scale)
            label = dict(background="white", foreground="#112d46")
            tk.Label(window, text="连接 iPhone", font=("Microsoft YaHei UI", 15, "bold"),
                     **label).pack(pady=(22, 4))
            tk.Label(window, image=window.qr, **label).pack(padx=18)
            tk.Label(window, text="用 AgentX 扫码配对", font=("Microsoft YaHei UI", 10),
                     bg="white", fg="#50677b").pack(pady=(4, 22))
            window.update_idletasks()
            x = (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2
            y = (window.winfo_screenheight() - window.winfo_reqheight()) // 2
            window.geometry(f"+{max(0, x)}+{max(0, y)}")
            self._pump()
        except tk.TclError:
            # Lack of an interactive desktop must not take a paired host offline.
            self.window = None

    def _pump(self):
        if self.window:
            self.window.update()
        if self.window:
            self.timer = asyncio.get_running_loop().call_later(0.05, self._pump)
