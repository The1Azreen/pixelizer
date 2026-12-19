"""Desktop front-end for pixelize.py.

Double-click this file (or run `python pixelizer_gui.pyw`) to pick an image, tweak
size and colours with a live preview, and save it as PNG, ICO, GIF or WebP.
Rendering runs in-process on a worker thread; icon-sized images take milliseconds.
"""

import ctypes
import math
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

import numpy as np
from PIL import Image, ImageDraw, ImageGrab, ImageTk

import pixelize
import setup_tools

FROZEN = getattr(sys, "frozen", False)
ICON = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "icon.ico"

IMAGE_TYPES = [("Images", " ".join(f"*{e}" for e in pixelize.IMAGE_TYPES)), ("All files", "*.*")]
FORMATS = {"png": "PNG", "ico": "ICO", "gif": "GIF", "webp": "WebP"}
SCALES = (1, 2, 4, 8, 16)
PRESETS = (16, 24, 32, 48, 64, 128)
PALETTE_NAMES = {"auto": "Auto (from image)", "pico-8": "PICO-8", "sweetie-16": "Sweetie 16",
                 "endesga-32": "Endesga 32", "c64": "Commodore 64", "game-boy": "Game Boy",
                 "cga": "CGA", "1-bit": "1-bit"}
METHOD_NAMES = {"smart": "Smart (majority colour)", "average": "Average (softer)", "nearest": "Nearest (raw)"}

# Palette (shared with 60fps GIF Maker)
BG = "#0f1117"
CARD = "#171a23"
BORDER = "#262b38"
FIELD = "#0c0e14"
HOVER = "#2f3546"
TEXT = "#e7e9f0"
MUTED = "#8a90a2"
FAINT = "#555c6e"
ACCENT = "#7c5cff"
ACCENT_HOVER = "#9278ff"
ACCENT_DIM = "#3b2f78"
ACCENT_SOFT = "#231d45"
GOOD = "#3ecf8e"
WARN = "#f5a524"
BAD = "#f2626b"
CHECK_A = (24, 27, 37)
CHECK_B = (31, 35, 48)

UI = "Segoe UI"
MONO = "Consolas"
SCALE = 1.0  # set from the screen DPI once Tk starts
LEFT_W = 380  # width of the controls column

# 8x8 logo: a little pixel "gem" in the accent colours
LOGO = ["..aaaa..",
        ".abbbba.",
        "abbccbba",
        "abcccbba",
        "abbcbbda",
        ".abbbda.",
        "..adda..",
        "...aa..."]
LOGO_COLORS = {"a": "#3b2f78", "b": ACCENT, "c": "#c9bcff", "d": "#5a43c9"}


def px(n):
    return round(n * SCALE)


ERASE = "erase"     # pencil-edit value for erased pixels: background colour if one is set, else transparent
SWAP_MATCH = 0.06  # OKLab distance within which a colour swap follows its colour into a new render


def layout_key(s):
    """The settings that decide where each source area lands in the output grid. Pencil edits are
    pinned to pixel positions, so they belong to one layout; colour-only settings are left out."""
    fit = s.fit if s.width and s.height else None      # only matters when both sides are fixed
    cutout = s.remove_bg if s.trim else None           # a cutout only moves pixels by changing the trim
    return (s.width, s.height, s.pixel_size, fit, s.trim, cutout, s.outline)


def open_path(path):
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def reveal(path):
    path = Path(path)
    if sys.platform == "win32" and path.is_file():
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        open_path(str(path if path.is_dir() else path.parent))


class FileDrop:
    """Accept files dragged from Explorer onto a Tk window: Windows only, no extra packages.

    Tk 8.6 has no drag and drop, so this uses the shell's WM_DROPFILES message: DragAcceptFiles
    on the top-level window (drops on any child bubble up to it) and a subclassed window
    procedure that reads the paths.

    The callback runs inside the window procedure, i.e. in the middle of Tk's own event handling,
    where calling into tkinter crashes the interpreter. It must not touch Tk: hand the paths to a
    queue and pick them up from the Tk loop instead.
    """

    WM_DROPFILES = 0x0233
    GWLP_WNDPROC = -4

    def __init__(self, window, callback):
        from ctypes import wintypes as wt
        self.window, self.callback = window, callback
        user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
        lresult = ctypes.c_ssize_t
        self.WNDPROC = ctypes.WINFUNCTYPE(lresult, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        user32.GetParent.argtypes, user32.GetParent.restype = [wt.HWND], wt.HWND
        user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
        user32.SetWindowLongPtrW.restype = ctypes.c_void_p
        user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.CallWindowProcW.restype = lresult
        shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wt.UINT, wt.LPWSTR, wt.UINT]
        shell32.DragQueryFileW.restype = wt.UINT
        shell32.DragFinish.argtypes = [ctypes.c_void_p]
        shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
        self.user32, self.shell32 = user32, shell32

        window.update_idletasks()
        self.hwnd = user32.GetParent(window.winfo_id())  # Tk's frame window around the toplevel
        self._proc = self.WNDPROC(self._wndproc)        # keep a reference: ctypes callbacks must stay alive
        self._old = user32.SetWindowLongPtrW(self.hwnd, self.GWLP_WNDPROC,
                                             ctypes.cast(self._proc, ctypes.c_void_p).value)
        shell32.DragAcceptFiles(self.hwnd, True)
        try:  # still accept drops from Explorer if the app runs as administrator
            for msg in (self.WM_DROPFILES, 0x004A, 0x0049):  # WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA
                user32.ChangeWindowMessageFilterEx(self.hwnd, msg, 1, None)
        except Exception:
            pass

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == self.WM_DROPFILES:
            try:
                paths = []
                for i in range(self.shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)):
                    size = self.shell32.DragQueryFileW(wparam, i, None, 0) + 1
                    buf = ctypes.create_unicode_buffer(size)
                    self.shell32.DragQueryFileW(wparam, i, buf, size)
                    paths.append(buf.value)
            finally:
                self.shell32.DragFinish(wparam)
            try:
                self.callback(paths)
            except Exception:
                pass  # never let an error escape a window procedure
            return 0
        return self.user32.CallWindowProcW(self._old, hwnd, msg, wparam, lparam)


def _runs(a):
    """Label each horizontal run of True pixels in each row 1, 2, 3...; 0 where False."""
    start = a.copy()
    start[:, 1:] &= ~a[:, :-1]
    return np.cumsum(start.ravel()).reshape(a.shape) * a


def flood_region(same, x, y, quick_rounds=6):
    """Mask of the 4-connected region of True pixels in `same` (H, W bool) that contains (x, y).

    Fast path: grow the region a whole run at a time, alternating rows and columns; ordinary shapes
    settle in a few numpy rounds. Winding shapes (spirals, mazes) need a round per turn, so after
    quick_rounds it switches to a breadth-first search over the graph of row runs, whose cost does
    not depend on how winding the region is.
    """
    if not same[y, x]:
        return np.zeros_like(same)
    rows, cols = _runs(same), _runs(same.T).T
    mask = np.zeros_like(same)
    mask[y, x] = True
    count = 1
    for _ in range(quick_rounds):
        for lab in (rows, cols):
            hit = np.zeros(int(lab.max()) + 1, dtype=bool)
            hit[lab[mask]] = True
            hit[0] = False
            mask = hit[lab]
        n = int(mask.sum())
        if n == count:
            return mask
        count = n
    return _run_graph_fill(rows, same, x, y)


def _run_graph_fill(lab, same, x, y):
    """Region via BFS over row runs: runs in neighbouring rows that touch are linked."""
    n = int(lab.max())
    touch = same[:-1] & same[1:]
    up, down = lab[:-1][touch], lab[1:][touch]
    src, dst = np.concatenate([up, down]), np.concatenate([down, up])
    order = np.argsort(src, kind="stable")
    src, dst = src[order], dst[order]
    first = np.searchsorted(src, np.arange(n + 2))   # CSR: neighbours of run r are dst[first[r]:first[r+1]]
    seen = np.zeros(n + 1, dtype=bool)
    frontier = np.array([lab[y, x]])
    seen[frontier] = True
    while frontier.size:
        lo, hi = first[frontier], first[frontier + 1]
        counts = hi - lo
        total = int(counts.sum())
        if not total:
            break
        idx = np.repeat(lo - np.cumsum(counts) + counts, counts) + np.arange(total)
        nxt = np.unique(dst[idx])
        frontier = nxt[~seen[nxt]]
        seen[frontier] = True
    seen[0] = False
    return seen[lab]


def line_points(a, b):
    """Pixels on the straight line from a to b (Bresenham), excluding a."""
    (x0, y0), (x1, y1) = a, b
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx, sy = (1 if x1 > x0 else -1), (1 if y1 > y0 else -1)
    err, points = dx + dy, []
    while (x0, y0) != (x1, y1):
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x0 += sx
        if e2 <= dx:
            err += dx
            y0 += sy
        points.append((x0, y0))
    return points


def checker(w, h, cell):
    """Dark checkerboard image used behind transparent pixels."""
    odd = (np.arange(h)[:, None] // cell + np.arange(w)[None, :] // cell) % 2 == 1
    colors = np.array([(*CHECK_A, 255), (*CHECK_B, 255)], dtype=np.uint8)
    return Image.fromarray(colors[odd.astype(np.uint8)], "RGBA")


def setup_style(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, font=(UI, 10), bordercolor=BORDER,
                    lightcolor=BG, darkcolor=BG, troughcolor=FIELD, focuscolor=ACCENT,
                    selectbackground=ACCENT, selectforeground="white", fieldbackground=FIELD,
                    insertcolor=TEXT)

    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Title.TLabel", font=(UI, 20, "bold"))
    style.configure("Subtitle.TLabel", foreground=MUTED, font=(UI, 10))
    style.configure("Card.TLabel", background=CARD)
    style.configure("Section.TLabel", background=CARD, font=(UI, 11, "bold"))
    style.configure("Field.TLabel", background=CARD, foreground=MUTED, font=(UI, 9))
    style.configure("Value.TLabel", background=CARD, foreground=ACCENT_HOVER, font=(UI, 9, "bold"))
    style.configure("Hint.TLabel", background=CARD, foreground=FAINT, font=(UI, 9))
    style.configure("Times.TLabel", background=CARD, foreground=FAINT, font=(UI, 12))
    style.configure("Status.TLabel", foreground=MUTED, font=(UI, 9))

    field = dict(fieldbackground=FIELD, background=FIELD, foreground=TEXT, bordercolor=BORDER,
                 lightcolor=FIELD, darkcolor=FIELD, arrowcolor=MUTED, arrowsize=px(12), insertcolor=TEXT,
                 padding=(px(10), px(6)))
    focus = dict(bordercolor=[("focus", ACCENT)], lightcolor=[("focus", FIELD)])
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(name, **field)
        style.map(name, **focus)
    style.map("TCombobox", fieldbackground=[("readonly", FIELD)], foreground=[("readonly", TEXT)],
              selectbackground=[("readonly", FIELD)], selectforeground=[("readonly", TEXT)],
              background=[("active", FIELD)], arrowcolor=[("active", TEXT)], **focus)
    style.map("TSpinbox", background=[("active", FIELD)], arrowcolor=[("active", TEXT)],
              foreground=[("disabled", FAINT)], fieldbackground=[("disabled", CARD)], **focus)
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "white")
    root.option_add("*TCombobox*Listbox.font", (UI, 10))
    root.option_add("*TCombobox*Listbox.borderWidth", 0)

    flat = lambda color: dict(background=color, bordercolor=color, lightcolor=color, darkcolor=color)

    def state_map(normal, hover, pressed, disabled):
        return {k: [("disabled", disabled), ("pressed", pressed), ("active", hover), ("!disabled", normal)]
                for k in ("background", "bordercolor", "lightcolor", "darkcolor")}

    style.configure("TButton", **flat(BORDER), foreground=TEXT, padding=(px(14), px(8)), font=(UI, 10))
    style.map("TButton", foreground=[("disabled", FAINT)], **state_map(BORDER, HOVER, HOVER, CARD))
    style.configure("Card.TButton", **flat(BORDER), foreground=TEXT, padding=(px(14), px(6)))
    style.map("Card.TButton", foreground=[("disabled", FAINT)], **state_map(BORDER, HOVER, HOVER, CARD))
    style.configure("Accent.TButton", **flat(ACCENT), foreground="white", padding=(px(26), px(10)),
                    font=(UI, 11, "bold"))
    style.map("Accent.TButton", foreground=[("disabled", "#a99ee0")],
              **state_map(ACCENT, ACCENT_HOVER, ACCENT_DIM, ACCENT_DIM))
    style.configure("Link.TButton", **flat(CARD), foreground=ACCENT, padding=(0, px(2)), font=(UI, 9, "bold"))
    style.map("Link.TButton", foreground=[("active", ACCENT_HOVER)], **state_map(CARD, CARD, CARD, CARD))
    style.configure("Small.TButton", **flat(ACCENT_SOFT), foreground=ACCENT_HOVER, padding=(px(10), px(4)),
                    font=(UI, 9, "bold"))
    style.map("Small.TButton", foreground=[("disabled", FAINT)], **state_map(ACCENT_SOFT, ACCENT_DIM, ACCENT_DIM, BG))
    style.configure("Chip.TButton", **flat(FIELD), foreground=MUTED, padding=(px(4), px(5)), font=(UI, 9, "bold"))
    style.map("Chip.TButton", foreground=[("active", TEXT)], **state_map(FIELD, BORDER, ACCENT_DIM, FIELD))

    style.configure("Seg.Toolbutton", **flat(FIELD), foreground=MUTED, padding=(px(8), px(7)),
                    anchor="center", font=(UI, 10, "bold"))
    style.map("Seg.Toolbutton",
              foreground=[("disabled", FAINT), ("selected", "white"), ("active", TEXT)],
              **{k: [("disabled", FIELD), ("selected", ACCENT), ("active", BORDER), ("!selected", FIELD)]
                 for k in ("background", "bordercolor", "lightcolor", "darkcolor")})
    style.configure("SmallSeg.Toolbutton", **flat(FIELD), foreground=MUTED, padding=(px(7), px(3)),
                    anchor="center", font=(UI, 9, "bold"))
    style.map("SmallSeg.Toolbutton",
              foreground=[("disabled", FAINT), ("selected", "white"), ("active", TEXT)],
              **{k: [("disabled", FIELD), ("selected", ACCENT), ("active", BORDER), ("!selected", FIELD)]
                 for k in ("background", "bordercolor", "lightcolor", "darkcolor")})

    style.configure("Card.TCheckbutton", background=CARD, foreground=TEXT, indicatorbackground=FIELD,
                    indicatorforeground="white", indicatorrelief="flat", indicatorsize=px(14),
                    indicatormargin=(0, 0, px(8), 0), upperbordercolor=BORDER, lowerbordercolor=BORDER)
    style.map("Card.TCheckbutton", background=[("active", CARD)], foreground=[("disabled", FAINT)],
              indicatorbackground=[("selected", ACCENT), ("active", BORDER)])

    style.configure("Horizontal.TScale", troughcolor=FIELD, **flat(ACCENT), sliderthickness=px(14),
                    sliderlength=px(14), troughrelief="flat", gripcount=0)
    style.map("Horizontal.TScale", **{k: [("active", ACCENT_HOVER)] for k in ("background", "lightcolor", "darkcolor")})

    style.layout("Dark.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
        ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    style.configure("Dark.Vertical.TScrollbar", troughcolor=BG, gripcount=0, arrowsize=px(6), **flat(BORDER))
    style.map("Dark.Vertical.TScrollbar", background=[("active", HOVER)])

    style.configure("Accent.Horizontal.TProgressbar", troughcolor=BG, background=ACCENT,
                    bordercolor=BG, lightcolor=ACCENT, darkcolor=ACCENT, thickness=px(4))


class DropZone(tk.Canvas):
    """Big clickable area for choosing the input image, with a thumbnail once loaded."""

    def __init__(self, parent, command):
        super().__init__(parent, width=px(300), height=px(92), bg=CARD, highlightthickness=0, cursor="hand2")
        self.command = command
        self.title, self.subtitle = "Choose an image", "Click, drop a file here or Ctrl+V"
        self.thumb = None
        self.hover = False
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self.set_hover(True))
        self.bind("<Leave>", lambda e: self.set_hover(False))
        self.bind("<Button-1>", lambda e: self.command())

    def set_hover(self, value):
        self.hover = value
        self.draw()

    def set_image(self, title, subtitle, image=None):
        self.title, self.subtitle = title, subtitle
        if image is not None:
            side = px(60)
            t = image.convert("RGBA")
            t.thumbnail((side, side), Image.Resampling.LANCZOS)
            bg = checker(t.width, t.height, px(5))
            bg.alpha_composite(t)
            self.thumb = ImageTk.PhotoImage(bg)
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10:
            return
        has = self.thumb is not None
        outline = ACCENT if self.hover else (ACCENT_DIM if has else BORDER)
        self.create_rectangle(1, 1, w - 2, h - 2, fill=ACCENT_SOFT if self.hover else FIELD,
                              outline=outline, dash=() if has else (6, 4), width=1)
        cx, cy = px(48), h // 2
        if has:
            self.create_image(cx, cy, image=self.thumb)
        else:
            r = px(22)
            self.create_oval(cx - r, cy - r, cx + r, cy + r, fill=ACCENT_SOFT, outline="")
            self.create_text(cx, cy - 1, text="+", fill=ACCENT_HOVER, font=(UI, 22))
        x, wrap = px(92), w - px(104)
        self.create_text(x, cy, text=self.title, anchor="sw", fill=TEXT, font=(UI, 11, "bold"), width=wrap)
        self.create_text(x, cy + px(3), text=self.subtitle, anchor="nw", fill=MUTED, font=(UI, 9), width=wrap)


class Preview(tk.Canvas):
    """Shows the pixelized result (optional grid) or the original, with zoom and pan.

    The view is kept as a zoom relative to "fit" plus the image point at the centre (as fractions),
    so it survives window resizes and re-renders, and the original shows the same area as the result.
    Only the visible part of the image is scaled, so deep zoom costs no more than the window size.
    """

    STEPS = (1 / 8, 1 / 6, 1 / 4, 1 / 3, 1 / 2, 2 / 3, 1, 2, 3, 4, 5, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 64)

    def __init__(self, parent):
        super().__init__(parent, width=px(300), height=px(300), bg=FIELD, highlightthickness=1,
                         highlightbackground=BORDER)
        self.result = None
        self.original = None
        self.mode = "result"
        self.grid = False
        self.photo = None
        self.zoom = 1            # screen pixels per image pixel
        self.fit = 1             # the zoom that fits the image in the preview
        self.rel = None          # zoom relative to fit; None follows fit
        self.center = (0.5, 0.5)  # image point at the preview centre, as fractions
        self.origin = (0, 0)     # canvas position of the image's top-left pixel
        self.drawn = (1, 1)      # on-screen size of the whole image at this zoom
        self.painting = False    # show the grid while a paint tool is active
        self.tool_cursor = ""
        self.pan_from = None
        self.wheel = 0
        self._pending = None
        self._checker = (None, None)
        self.badge = tk.Label(self, bg=CARD, fg=TEXT, font=(UI, 9), padx=px(8), pady=px(3), cursor="hand2")
        self.badge.bind("<Button-1>", lambda e: self.reset_view())
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<MouseWheel>", self.on_wheel)
        self.bind("<Button-2>", self.pan_start)
        self.bind("<B2-Motion>", self.pan_move)
        self.bind("<ButtonRelease-2>", self.pan_end)

    def pixel_at(self, x, y):
        """Image pixel (col, row) under canvas point x, y, or None."""
        if self.mode != "result" or self.result is None:
            return None
        ox, oy = self.origin
        col, row = math.floor((x - ox) / self.zoom), math.floor((y - oy) / self.zoom)
        if 0 <= col < self.result.width and 0 <= row < self.result.height:
            return col, row
        return None

    def checker(self, w, h, cell, dx=0, dy=0):
        """Checkerboard of size w x h whose squares line up with the image's own origin."""
        key, board = self._checker
        if key != cell or board.width < w + 2 * cell or board.height < h + 2 * cell:
            board = checker(max(w + 2 * cell, px(1200)), max(h + 2 * cell, px(900)), cell)
            self._checker = (cell, board)
        ax, ay = dx % (2 * cell), dy % (2 * cell)
        return board.crop((ax, ay, ax + w, ay + h))

    def show(self, result=None, original=None):
        if result is not None:
            self.result = result
        if original is not None:
            self.original = original
        self.draw()

    def clear(self):
        self.result = None
        self.draw()

    # ---------- zoom and pan ----------

    def image(self):
        return self.result if self.mode == "result" else self.original

    def scales(self, img, w, h):
        """(fit, zoom) for img in a w x h preview. Pixel art gets whole-number zoom from 1x up."""
        fit = min(int(w * 0.9) / img.width, int(h * 0.9) / img.height)
        if self.mode == "result" and fit >= 1:
            fit = int(fit)
        top = max(fit, px(64))
        z = fit if self.rel is None else min(top, fit * self.rel)
        if self.mode == "result" and z >= 1:
            z = round(z)
        return fit, max(z, fit)

    def zoom_to(self, z, x=None, y=None):
        """Zoom to z screen pixels per image pixel, keeping canvas point x, y (default: centre) still."""
        img = self.image()
        w, h = self.winfo_width(), self.winfo_height()
        if img is None or w < 20 or h < 20:
            return
        fit, now = self.scales(img, w, h)
        top = max(fit, px(64))
        z = min(z, top)
        if z <= fit * 1.0001:
            self.reset_view()
            return
        x = w / 2 if x is None else x
        y = h / 2 if y is None else y
        ox, oy = self.origin
        # The image point under (x, y) stays under it.
        ix, iy = (x - ox) / now, (y - oy) / now
        nx, ny = x - ix * z, y - iy * z
        self.center = ((w / 2 - nx) / (img.width * z), (h / 2 - ny) / (img.height * z))
        self.rel = z / fit
        self.draw()

    def step(self, direction, x=None, y=None):
        img = self.image()
        if img is None:
            return
        _, now = self.scales(img, self.winfo_width(), self.winfo_height())
        if direction > 0:
            z = next((s for s in self.STEPS if s > now * 1.001), self.STEPS[-1])
        else:
            z = next((s for s in reversed(self.STEPS) if s < now / 1.001), 0)
        self.zoom_to(z, x, y)

    def reset_view(self):
        self.rel = None
        self.center = (0.5, 0.5)
        self.draw()

    def on_wheel(self, event):
        # Add up small touchpad deltas so one notch of a wheel is one zoom step.
        self.wheel += event.delta
        while abs(self.wheel) >= 120:
            d = 1 if self.wheel > 0 else -1
            self.wheel -= 120 * d
            self.step(d, event.x, event.y)
        return "break"

    def pan_start(self, event):
        self.pan_from = (event.x, event.y)
        if self.rel is not None:
            self.config(cursor="fleur")

    def pan_move(self, event):
        img = self.image()
        if self.pan_from is None or img is None or self.rel is None:
            return
        dx, dy = event.x - self.pan_from[0], event.y - self.pan_from[1]
        self.pan_from = (event.x, event.y)
        cx, cy = self.center
        self.center = (cx - dx / (img.width * self.zoom), cy - dy / (img.height * self.zoom))
        if self._pending is None:  # draw once per idle, not once per mouse event
            self._pending = self.after_idle(self._redraw)

    def _redraw(self):
        self._pending = None
        self.draw()

    def pan_end(self, event=None):
        self.pan_from = None
        self.update_cursor()

    def update_cursor(self):
        cursor = self.tool_cursor or ("fleur" if self.rel is not None else "")
        try:
            self.config(cursor=cursor)
        except tk.TclError:  # cursor name not available on this platform
            self.config(cursor="crosshair")

    # ---------- drawing ----------

    def draw(self):
        if self._pending is not None:
            self.after_cancel(self._pending)
            self._pending = None
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        img = self.image()
        if w < 20 or h < 20 or img is None:
            self.badge.place_forget()
            if w >= 20 and h >= 20:
                self.draw_empty(w, h)
            return
        fit, z = self.scales(img, w, h)
        self.fit, self.zoom = fit, z
        if z <= fit * 1.0001:
            self.rel, self.center = None, (0.5, 0.5)
        W, H = img.size
        dw, dh = W * z, H * z

        def place(span, size, c):
            if span <= size:  # fits: centre it
                return round((size - span) / 2), 0.5
            o = round(min(0, max(size - span, size / 2 - c * span)))
            return o, (size / 2 - o) / span

        (ox, cx), (oy, cy) = place(dw, w, self.center[0]), place(dh, h, self.center[1])
        if self.rel is not None:
            self.center = (cx, cy)
        self.origin, self.drawn = (ox, oy), (round(dw), round(dh))

        # Only the part of the image inside the preview.
        x0, y0 = max(0, math.floor(-ox / z)), max(0, math.floor(-oy / z))
        x1, y1 = min(W, math.ceil((w - ox) / z)), min(H, math.ceil((h - oy) / z))
        if x1 <= x0 or y1 <= y0:
            return
        part = img.crop((x0, y0, x1, y1))
        size = (max(1, round((x1 - x0) * z)), max(1, round((y1 - y0) * z)))
        if self.mode == "result":
            if z >= 1:
                big = part.resize(size, Image.Resampling.NEAREST)
            else:  # shrink by averaging, so no pixels just vanish
                big = part.convert("RGBa").resize(size, Image.Resampling.BOX).convert("RGBA")
            cell = max(px(6), z) if z >= 1 else px(6)
        else:
            method = Image.Resampling.NEAREST if z >= 2 else Image.Resampling.LANCZOS
            big = part.resize(size, method)
            cell = px(8)
        cell = int(cell)
        sx, sy = round(x0 * z), round(y0 * z)
        canvas = self.checker(big.width, big.height, cell, sx, sy)
        canvas.alpha_composite(big.convert("RGBA"))
        if self.mode == "result" and (self.grid or self.painting) and z >= 6:
            d = ImageDraw.Draw(canvas, "RGBA")
            for x in range(0, big.width + 1, z):
                d.line((x, 0, x, big.height), fill=(0, 0, 0, 70))
            for y in range(0, big.height + 1, z):
                d.line((0, y, big.width, y), fill=(0, 0, 0, 70))
        self.photo = ImageTk.PhotoImage(canvas)
        self.create_image(ox + sx, oy + sy, image=self.photo, anchor="nw")
        if self.rel is None:
            self.badge.place_forget()
        else:
            self.badge.config(text=f"{z * 100:.0f}%   ·   Fit")
            self.badge.place(relx=1, rely=1, x=-px(8), y=-px(8), anchor="se")
        self.update_cursor()

    def draw_empty(self, w, h):
        cell = px(9)
        ox, oy = w // 2 - 4 * cell, h // 2 - 4 * cell - px(18)
        for y, row in enumerate(LOGO):
            for x, ch in enumerate(row):
                if ch != ".":
                    color = {"a": BORDER, "b": HOVER, "c": FAINT, "d": BORDER}[ch]
                    self.create_rectangle(ox + x * cell, oy + y * cell, ox + (x + 1) * cell - 1,
                                          oy + (y + 1) * cell - 1, fill=color, outline="")
        self.create_text(w // 2, oy + 8 * cell + px(22), text="Your pixel art appears here",
                         fill=MUTED, font=(UI, 11, "bold"))
        self.create_text(w // 2, oy + 8 * cell + px(44), text="Drop an image here, or press Ctrl+O",
                         fill=FAINT, font=(UI, 9))


class App(tk.Tk):
    def __init__(self, initial=None):
        super().__init__()
        global SCALE
        SCALE = self.winfo_fpixels("1i") / 96
        self.title("Pixelizer")
        self.configure(bg=BG)
        if sys.platform == "win32" and ICON.is_file():
            self.iconbitmap(default=str(ICON))
        w = min(px(1160), self.winfo_screenwidth() - px(40))
        h = min(px(820), self.winfo_screenheight() - px(90))
        self.geometry(f"{w}x{h}+{(self.winfo_screenwidth() - w) // 2}+{max(0, (self.winfo_screenheight() - h) // 2 - px(20))}")
        self.minsize(px(980), px(700))
        setup_style(self)
        self.dark_title_bar()
        self.file_drop = None
        if sys.platform == "win32":
            try:
                # Queue the paths; poll() opens them from the Tk loop (see FileDrop).
                self.file_drop = FileDrop(self, lambda paths: self.events.put(("drop", paths)))
            except Exception:
                pass  # drag and drop is a convenience; the app works without it

        self.source = None        # PIL image
        self.source_path = None   # Path or None (pasted)
        self.cutout = None        # cached AI cutout of self.source
        self.result = None
        self.palette = []
        self.color_swaps = {}     # swaps the user chose by clicking swatches: {old rgb: new rgb}
        self.batch_stop = None    # threading.Event while a batch runs
        self.notice = None        # message to show after the next render
        self.color_map = {}       # those swaps matched onto the current palette: {palette rgb: new rgb}
        self.swap_origin = {}     # palette rgb -> the color_swaps key it was matched from
        self.layout = None        # layout key of the shown result; edits belong to it
        self.paint_stash = {}     # layout key -> (edits, undo_stack, redo_stack) set aside on a layout change
        self.swatch_hits = []     # (x0, y0, x1, y1, original rgb) for each drawn swatch
        self.edits = {}           # pencil/eraser edits on top of the render: {(col, row): rgba or ERASE}
        self.result_bg = ""       # background setting the shown result was rendered with
        self.undo_stack = []      # one step per stroke/fill/clear: {(col, row): previous edit or None}
        self.redo_stack = []      # steps undone, in the same form, until a new edit is made
        self.stroke = None        # the stroke being drawn
        self.last_pixel = None
        self.brush = (0, 0, 0)
        self.info_text = ""
        self.saved_path = None
        self.events = queue.Queue()
        self.busy = False
        self.dirty = False
        self.pending = None

        self.width_var = tk.StringVar(value="32")
        self.height_var = tk.StringVar(value="32")
        self.fit_var = tk.StringVar(value="fit")
        self.palette_var = tk.StringVar(value=PALETTE_NAMES["auto"])
        self.colors_var = tk.StringVar(value="16")
        self.dither_var = tk.StringVar(value="none")
        self.method_var = tk.StringVar(value=METHOD_NAMES["smart"])
        self.outline_var = tk.BooleanVar(value=False)
        self.removebg_var = tk.BooleanVar(value=False)
        self.trim_var = tk.BooleanVar(value=True)
        self.cleanup_var = tk.BooleanVar(value=True)
        self.contrast_var = tk.DoubleVar(value=1.0)
        self.saturation_var = tk.DoubleVar(value=1.0)
        self.background_var = tk.StringVar()
        self.format_var = tk.StringVar(value="png")
        self.scale_var = tk.StringVar(value="1")
        self.view_var = tk.StringVar(value="result")
        self.grid_var = tk.BooleanVar(value=False)
        self.tool_var = tk.StringVar(value="view")
        self.advanced_open = False

        self.build()
        self.refresh_ai()
        for var in (self.width_var, self.height_var, self.fit_var, self.palette_var, self.colors_var,
                    self.dither_var, self.method_var, self.outline_var, self.trim_var, self.cleanup_var,
                    self.contrast_var, self.saturation_var, self.background_var):
            var.trace_add("write", lambda *_: self.schedule())
        self.removebg_var.trace_add("write", lambda *_: self.toggle_removebg())
        self.palette_var.trace_add("write", lambda *_: self.update_palette_state())
        self.view_var.trace_add("write", lambda *_: self.update_view())
        self.grid_var.trace_add("write", lambda *_: self.update_view())
        self.bind_all("<Control-o>", lambda e: self.pick_input())
        self.bind_all("<Control-v>", self.paste)
        self.bind_all("<Control-s>", lambda e: self.save())
        self.bind_all("<Control-z>", lambda e: self.undo())
        self.bind_all("<Control-Z>", self.undo_or_redo)  # Ctrl+Shift+Z, or Ctrl+Z with Caps Lock
        self.bind_all("<Control-y>", lambda e: self.redo())
        self.bind_all("<Control-Y>", lambda e: self.redo())
        for key in ("plus", "equal", "KP_Add"):
            self.bind_all(f"<Control-{key}>", lambda e: self.preview.step(1))
        for key in ("minus", "KP_Subtract"):
            self.bind_all(f"<Control-{key}>", lambda e: self.preview.step(-1))
        self.bind_all("<Control-0>", lambda e: self.preview.reset_view())
        self.tool_var.trace_add("write", lambda *_: self.update_tool())
        self.after(50, self.poll)
        if initial:
            self.after(100, self.load_path, initial)

    def dark_title_bar(self):
        if sys.platform != "win32":
            return
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            value = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            pass

    # ---------- layout ----------

    def card(self, parent, title=None, right=None):
        outer = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        body = ttk.Frame(outer, style="Card.TFrame", padding=(px(16), px(12), px(16), px(14)))
        body.pack(fill="both", expand=True)
        if title:
            head = ttk.Frame(body, style="Card.TFrame")
            head.pack(fill="x", pady=(0, px(8)))
            ttk.Label(head, text=title, style="Section.TLabel").pack(side="left")
            if right:
                right(head).pack(side="right")
        inner = ttk.Frame(body, style="Card.TFrame")
        inner.pack(fill="both", expand=True)
        return outer, inner

    def label(self, parent, text, row, col, colspan=1):
        ttk.Label(parent, text=text, style="Field.TLabel").grid(row=row, column=col, columnspan=colspan,
                                                                sticky="w", pady=(0, px(3)))

    def segmented(self, parent, var, options, style="Seg.Toolbutton"):
        seg = tk.Frame(parent, bg=BORDER, padx=1, pady=1)
        for i, (value, text) in enumerate(options.items()):
            seg.columnconfigure(i, weight=1, uniform="seg")
            ttk.Radiobutton(seg, text=text, value=value, variable=var, style=style).grid(row=0, column=i, sticky="ew")
        return seg

    def logo(self, parent):
        cell = px(4)
        c = tk.Canvas(parent, width=cell * 8, height=cell * 8, bg=BG, highlightthickness=0)
        for y, row in enumerate(LOGO):
            for x, ch in enumerate(row):
                if ch != ".":
                    c.create_rectangle(x * cell, y * cell, (x + 1) * cell - 1, (y + 1) * cell - 1,
                                       fill=LOGO_COLORS[ch], outline="")
        return c

    def build(self):
        main = ttk.Frame(self, padding=(px(22), px(16)))
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)
        main.rowconfigure(1, weight=1)

        # Header
        header = ttk.Frame(main)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, px(14)))
        self.logo(header).pack(side="left", padx=(0, px(12)))
        titles = ttk.Frame(header)
        titles.pack(side="left")
        ttk.Label(titles, text="Pixelizer", style="Title.TLabel").pack(anchor="w")
        ttk.Label(titles, text="Turn any image into crisp retro pixel art, icons and sprites.",
                  style="Subtitle.TLabel").pack(anchor="w")

        # ---- left: controls (fixed width, scrolls when Advanced makes it taller than the window) ----
        holder = ttk.Frame(main)
        holder.grid(row=1, column=0, sticky="nsw", padx=(0, px(16)))
        self.left_canvas = tk.Canvas(holder, width=px(LEFT_W), bg=BG, highlightthickness=0, bd=0)
        self.left_scroll = ttk.Scrollbar(holder, orient="vertical", command=self.left_canvas.yview,
                                         style="Dark.Vertical.TScrollbar")
        self.left_canvas.configure(yscrollcommand=self.left_scroll.set)
        self.left_canvas.pack(side="left", fill="y", expand=True)
        left = ttk.Frame(self.left_canvas)
        self.left_canvas.create_window(0, 0, window=left, anchor="nw", width=px(LEFT_W))
        left.bind("<Configure>", lambda e: self.after_idle(self.update_left_scroll))
        self.left_canvas.bind("<Configure>", lambda e: self.after_idle(self.update_left_scroll))
        self.left_holder = holder
        self.bind_all("<MouseWheel>", self.on_wheel, add="+")
        left.columnconfigure(0, weight=1)

        src_card, src = self.card(left, "Source")
        src_card.grid(row=0, column=0, sticky="ew")
        self.drop = DropZone(src, self.pick_input)
        self.drop.pack(fill="x")

        # Size
        size_card, size = self.card(left, "Size")
        size_card.grid(row=1, column=0, sticky="ew", pady=(px(12), 0))
        size.columnconfigure(0, weight=1)
        size.columnconfigure(2, weight=1)
        self.label(size, "Width (px)", 0, 0)
        self.label(size, "Height (px)", 0, 2)
        ttk.Spinbox(size, textvariable=self.width_var, from_=0, to=1024, increment=8, width=6).grid(
            row=1, column=0, sticky="ew")
        ttk.Label(size, text="×", style="Times.TLabel").grid(row=1, column=1, padx=px(8))
        ttk.Spinbox(size, textvariable=self.height_var, from_=0, to=1024, increment=8, width=6).grid(
            row=1, column=2, sticky="ew")
        chips = ttk.Frame(size, style="Card.TFrame")
        chips.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(px(8), 0))
        for i, n in enumerate(PRESETS):
            chips.columnconfigure(i, weight=1, uniform="chip")
            ttk.Button(chips, text=str(n), style="Chip.TButton", command=lambda n=n: self.set_size(n, n)).grid(
                row=0, column=i, sticky="ew", padx=(0 if i == 0 else px(4), 0))
        self.label(size, "Aspect ratio", 3, 0, 3)
        self.fit_seg = self.segmented(size, self.fit_var, {"fit": "Fit", "crop": "Crop", "stretch": "Stretch"})
        self.fit_seg.grid(row=4, column=0, columnspan=3, sticky="ew")
        size.grid_slaves(row=3)[0].grid_configure(pady=(px(10), px(3)))
        ttk.Label(size, text="Leave width or height blank to keep the image's proportions.",
                  style="Hint.TLabel", wraplength=px(LEFT_W - 40)).grid(row=5, column=0, columnspan=3, sticky="w", pady=(px(6), 0))

        # Look
        look_card, look = self.card(left, "Look")
        look_card.grid(row=2, column=0, sticky="ew", pady=(px(12), 0))
        look.columnconfigure(0, weight=3)
        look.columnconfigure(1, weight=1)
        self.label(look, "Palette", 0, 0)
        self.label(look, "Colours", 0, 1)
        ttk.Combobox(look, textvariable=self.palette_var, state="readonly", values=list(PALETTE_NAMES.values()),
                     width=16).grid(row=1, column=0, sticky="ew")
        self.colors_box = ttk.Spinbox(look, textvariable=self.colors_var, from_=2, to=64, width=4)
        self.colors_box.grid(row=1, column=1, sticky="ew", padx=(px(10), 0))
        self.label(look, "Dithering", 2, 0, 2)
        look.grid_slaves(row=2)[0].grid_configure(pady=(px(10), px(3)))
        self.segmented(look, self.dither_var, {"none": "None", "ordered": "Ordered", "floyd": "Diffuse"}).grid(
            row=3, column=0, columnspan=2, sticky="ew")
        checks = ttk.Frame(look, style="Card.TFrame")
        checks.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(px(12), 0))
        ttk.Checkbutton(checks, text="Outline", variable=self.outline_var, style="Card.TCheckbutton").pack(
            side="left")
        self.removebg_check = ttk.Checkbutton(checks, text="Remove background (AI)", variable=self.removebg_var,
                                              style="Card.TCheckbutton")
        self.removebg_check.pack(side="left", padx=(px(18), 0))

        self.adv_btn = ttk.Button(look, text="▸  Advanced", style="Link.TButton", command=self.toggle_advanced)
        self.adv_btn.grid(row=5, column=0, columnspan=2, sticky="w", pady=(px(10), 0))
        self.adv = ttk.Frame(look, style="Card.TFrame")
        self.adv.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(px(6), 0))
        self.adv.columnconfigure(1, weight=1)
        self.label(self.adv, "Downscale", 0, 0)
        ttk.Combobox(self.adv, textvariable=self.method_var, state="readonly", values=list(METHOD_NAMES.values()),
                     width=20).grid(row=0, column=1, columnspan=2, sticky="ew", pady=(0, px(6)))
        self.slider(self.adv, "Contrast", self.contrast_var, 1)
        self.slider(self.adv, "Saturation", self.saturation_var, 2)
        self.label(self.adv, "Background", 3, 0)
        ttk.Entry(self.adv, textvariable=self.background_var, width=10).grid(row=3, column=1, columnspan=2,
                                                                             sticky="ew", pady=(px(4), px(6)))
        advchk = ttk.Frame(self.adv, style="Card.TFrame")
        advchk.grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(advchk, text="Trim empty borders", variable=self.trim_var, style="Card.TCheckbutton").pack(
            side="left")
        ttk.Checkbutton(advchk, text="Clean stray pixels", variable=self.cleanup_var,
                        style="Card.TCheckbutton").pack(side="left", padx=(px(18), 0))
        ttk.Label(self.adv, text="Background: hex like 1a1c2c, blank = transparent.", style="Hint.TLabel",
                  wraplength=px(LEFT_W - 40)).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(px(6), 0))
        for child in self.adv.grid_slaves(column=0):
            child.grid_configure(padx=(0, px(12)))
        self.adv.grid_remove()

        # AI status
        status = ttk.Frame(left)
        status.grid(row=3, column=0, sticky="ew", pady=(px(12), 0))
        self.ai_pill = ttk.Frame(status)
        self.ai_pill.dot = tk.Label(self.ai_pill, text="●", bg=BG, font=(UI, 9))
        self.ai_pill.dot.pack(side="left")
        self.ai_pill.text = ttk.Label(self.ai_pill, style="Status.TLabel")
        self.ai_pill.text.pack(side="left", padx=(px(4), 0))
        self.ai_pill.pack(side="left")
        self.install_btn = ttk.Button(status, text="Install AI model", style="Small.TButton", command=self.install_ai)

        # ---- right: preview + export ----
        right = ttk.Frame(main)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        def view_controls(parent):
            box = ttk.Frame(parent, style="Card.TFrame")
            self.segmented(box, self.tool_var, {"view": "View", "pencil": "Pencil", "fill": "Fill", "eraser": "Eraser"},
                           style="SmallSeg.Toolbutton").pack(side="left")
            self.brush_box = tk.Canvas(box, width=px(22), height=px(22), bg=CARD, highlightthickness=0,
                                       cursor="hand2")
            self.brush_box.pack(side="left", padx=(px(8), px(12)))
            self.brush_box.bind("<Button-1>", lambda e: self.pick_brush())
            self.draw_brush()
            ttk.Checkbutton(box, text="Grid", variable=self.grid_var, style="Card.TCheckbutton").pack(
                side="left", padx=(0, px(10)))
            self.segmented(box, self.view_var, {"result": "Pixel art", "original": "Original"},
                           style="SmallSeg.Toolbutton").pack(side="left")
            return box

        prev_card, prev = self.card(right, "Preview", right=view_controls)
        prev_card.grid(row=0, column=0, sticky="nsew")
        self.preview = Preview(prev)
        self.preview.pack(fill="both", expand=True)
        self.preview.bind("<Button-1>", self.paint_start)
        self.preview.bind("<B1-Motion>", self.paint_move)
        self.preview.bind("<ButtonRelease-1>", self.paint_end)
        self.preview.bind("<Button-3>", self.eyedrop)
        self.busy_bar = ttk.Progressbar(prev, mode="indeterminate", style="Accent.Horizontal.TProgressbar")
        info = ttk.Frame(prev, style="Card.TFrame")
        info.pack(fill="x", pady=(px(10), 0))
        self.info_label = tk.Label(info, text="No image", bg=CARD, fg=MUTED, font=(UI, 9), anchor="w")
        self.info_label.pack(side="left")
        self.swatches = tk.Canvas(info, width=px(100), height=px(18), bg=CARD, highlightthickness=0)
        self.swatches.pack(side="right", fill="x", expand=True, padx=(px(16), 0))
        self.swatches.bind("<Configure>", lambda e: self.draw_swatches())
        self.swatches.bind("<Button-1>", self.pick_swatch_color)
        self.swatches.bind("<Button-3>", self.reset_swatch_color)
        self.swatches.bind("<Motion>", self.hover_swatch)
        self.swatches.bind("<Leave>", lambda e: self.hover_swatch(None))
        self.reset_colors_btn = ttk.Button(info, text="Reset colours", style="Link.TButton",
                                           command=self.reset_colors)
        self.clear_paint_btn = ttk.Button(info, text="Clear paint", style="Link.TButton",
                                          command=self.clear_paint)

        exp_card, exp = self.card(right)
        exp_card.grid(row=1, column=0, sticky="ew", pady=(px(12), 0))
        exp.columnconfigure(0, weight=4, uniform="exp")
        exp.columnconfigure(1, weight=5, uniform="exp")
        ttk.Label(exp, text="Format", style="Field.TLabel").grid(row=0, column=0, sticky="w", pady=(0, px(3)))
        ttk.Label(exp, text="Export scale", style="Field.TLabel").grid(row=0, column=1, sticky="w",
                                                                       padx=(px(14), 0), pady=(0, px(3)))
        self.segmented(exp, self.format_var, FORMATS).grid(row=1, column=0, sticky="ew")
        self.scale_seg = self.segmented(exp, self.scale_var, {str(s): f"{s}×" for s in SCALES})
        self.scale_seg.grid(row=1, column=1, sticky="ew", padx=(px(14), 0))
        actions = ttk.Frame(exp, style="Card.TFrame")
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(px(12), 0))
        self.save_hint = ttk.Label(actions, style="Hint.TLabel")
        self.save_btn = ttk.Button(actions, text="Save", style="Accent.TButton", command=self.save, state="disabled")
        self.save_btn.pack(side="right")
        self.folder_btn = ttk.Button(actions, text="Show in folder", style="Card.TButton", command=self.show_folder,
                                     state="disabled")
        self.folder_btn.pack(side="right", padx=(0, px(10)))
        self.batch_btn = ttk.Button(actions, text="Batch…", style="Card.TButton", command=self.batch)
        self.batch_btn.pack(side="right", padx=(0, px(10)))
        # Packed last so Save and Show in folder always keep their width; the hint wraps in what's left.
        self.save_hint.pack(side="left", fill="x", expand=True, padx=(0, px(12)))
        self.save_hint.bind("<Configure>", lambda e: self.save_hint.config(wraplength=max(px(80), e.width)))
        self.format_var.trace_add("write", lambda *_: self.update_format_hint())
        self.update_format_hint()

    def update_left_scroll(self):
        c = self.left_canvas
        c.configure(scrollregion=c.bbox("all"))
        needed = c.bbox("all") and c.bbox("all")[3] > c.winfo_height() + 1
        if needed and not self.left_scroll.winfo_ismapped():
            self.left_scroll.pack(side="right", fill="y", padx=(px(6), 0))
        elif not needed and self.left_scroll.winfo_ismapped():
            self.left_scroll.pack_forget()
            c.yview_moveto(0)

    def on_wheel(self, event):
        if not str(event.widget).startswith(str(self.left_holder)) or not self.left_scroll.winfo_ismapped():
            return
        if isinstance(event.widget, (ttk.Combobox, ttk.Spinbox)):
            return  # those use the wheel themselves
        self.left_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def slider(self, parent, text, var, row):
        self.label(parent, text, row, 0)
        parent.grid_slaves(row=row, column=0)[0].grid_configure(pady=(px(4), px(4)))
        value = ttk.Label(parent, style="Value.TLabel", width=5, anchor="e")
        value.grid(row=row, column=2, sticky="e")
        scale = ttk.Scale(parent, from_=0.5, to=2.0, variable=var, orient="horizontal")
        scale.grid(row=row, column=1, sticky="ew", padx=(0, px(8)))
        scale.bind("<Double-Button-1>", lambda e: var.set(1.0))
        update = lambda *_: value.config(text=f"{var.get():.2f}")
        var.trace_add("write", update)
        update()

    def toggle_advanced(self):
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.adv.grid()
        else:
            self.adv.grid_remove()
        self.adv_btn.config(text=("▾" if self.advanced_open else "▸") + "  Advanced")

    def update_format_hint(self):
        fmt = self.format_var.get()
        hint = {"png": "PNG keeps every pixel exactly, with transparency.",
                "ico": "ICO bundles 16–256 px sizes with hard pixel edges (export scale is ignored).",
                "gif": "GIF keeps transparency; great for retro sites and forums.",
                "webp": "WebP is saved lossless, so pixels stay exact."}[fmt]
        self.save_hint.config(text=hint)
        state = "disabled" if fmt == "ico" else "normal"
        for child in self.scale_seg.winfo_children():
            child.state(["disabled"] if state == "disabled" else ["!disabled"])

    def update_palette_state(self):
        auto = self.palette_key() == "auto"
        self.colors_box.state(["!disabled"] if auto else ["disabled"])

    def update_view(self):
        self.preview.mode = self.view_var.get()
        self.preview.grid = self.grid_var.get()
        self.preview.draw()

    def set_size(self, w, h):
        self.width_var.set(str(w))
        self.height_var.set(str(h))

    # ---------- AI ----------

    def refresh_ai(self):
        ok, msg = pixelize.cutout_status()
        missing_model = not setup_tools.is_installed()
        if ok and missing_model:  # a file is there but it's damaged or not the expected model
            ok, msg = False, "AI model file is damaged; reinstall it"
        self.ai_pill.dot.config(fg=GOOD if ok else WARN)
        self.ai_pill.text.config(text=msg)
        if missing_model and "onnxruntime" not in msg:
            self.install_btn.pack(side="right")
        else:
            self.install_btn.pack_forget()
        self.removebg_check.state(["!disabled"] if ok else ["disabled"])
        if not ok and self.removebg_var.get():
            self.removebg_var.set(False)

    def install_ai(self):
        self.install_btn.config(state="disabled", text="Downloading…")

        def work():
            try:
                setup_tools.main(progress=lambda f: self.events.put(("install", f)))
                self.events.put(("installed", None))
            except Exception as e:
                self.events.put(("install_failed", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def toggle_removebg(self):
        if self.removebg_var.get() and not pixelize.cutout_status()[0]:
            self.removebg_var.set(False)
            return
        self.schedule()

    # ---------- input ----------

    def pick_input(self):
        path = filedialog.askopenfilename(title="Choose an image", filetypes=IMAGE_TYPES)
        if path:
            self.load_path(path)

    def paste(self, event=None):
        if isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Spinbox, ttk.Combobox)):
            return  # let fields paste text normally
        try:
            data = ImageGrab.grabclipboard()
        except Exception:
            data = None
        if isinstance(data, list):
            self.open_files(data)
        elif isinstance(data, Image.Image):
            self.set_source(data, None)

    def open_files(self, paths):
        """Open the first image among dropped or pasted files."""
        self.deiconify()
        self.lift()
        self.focus_force()  # a drop leaves Explorer focused; bring Pixelizer forward
        images = [Path(p) for p in paths if Path(p).suffix.lower() in pixelize.IMAGE_TYPES and Path(p).is_file()]
        if images:
            self.load_path(images[0])
            if len(images) > 1:  # shown once the picture has rendered
                self.notice = f"Opened {images[0].name}.  To convert all {len(images)}, use Batch…"
            return
        if len(paths) == 1 and Path(paths[0]).is_dir():
            problem = "That's a folder, not an image."
        elif len(paths) == 1:
            problem = "That file isn't an image Pixelizer can open."
        else:
            problem = "None of those files is an image Pixelizer can open."
        kinds = ", ".join(e.lstrip(".").upper() for e in pixelize.IMAGE_TYPES if e not in (".jpeg", ".tiff"))
        self.info_label.config(text=f"{problem}  Try {kinds}.", fg=WARN)

    def load_path(self, path):
        try:
            img = pixelize.load_image(path)
        except Exception as e:
            messagebox.showerror("Can't open image", f"{Path(path).name}\n\n{e}")
            return
        self.set_source(img, Path(path))

    def set_source(self, img, path):
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA")
        self.source, self.source_path, self.cutout = img, path, None
        self.color_swaps.clear()
        self.color_map.clear()
        self.swap_origin.clear()
        self.edits.clear()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.paint_stash.clear()
        self.layout = None
        self.update_reset_btn()
        name = path.name if path else "Pasted image"
        self.drop.set_image(name, f"{img.width} × {img.height}   ·   Click to change", img)
        self.preview.rel = None  # a new picture starts fitted
        self.preview.show(original=img)
        self.saved_path = None
        self.folder_btn.config(state="disabled")
        self.schedule(0)

    # ---------- rendering ----------

    def palette_key(self):
        name = self.palette_var.get()
        return next((k for k, v in PALETTE_NAMES.items() if v == name), "auto")

    def settings(self):
        def num(var, default=0):
            text = var.get().strip()
            return int(text) if text.isdigit() else default

        w, h = min(num(self.width_var), 1024), min(num(self.height_var), 1024)
        if not w and not h:
            raise ValueError("size")
        bg = self.background_var.get().strip()
        if bg:
            pixelize.parse_hex(bg)  # raises on bad input; preview just waits for a valid colour
        method = next((k for k, v in METHOD_NAMES.items() if v == self.method_var.get()), "smart")
        return pixelize.Settings(
            width=w, height=h, fit=self.fit_var.get(), palette=self.palette_key(),
            colors=max(2, min(num(self.colors_var, 16), 64)), dither=self.dither_var.get(), method=method,
            outline=self.outline_var.get(), remove_bg=self.removebg_var.get(), trim=self.trim_var.get(),
            cleanup=self.cleanup_var.get(), contrast=round(self.contrast_var.get(), 2),
            saturation=round(self.saturation_var.get(), 2), background=bg)

    def schedule(self, delay=160):
        if self.pending:
            self.after_cancel(self.pending)
        self.pending = self.after(delay, self.render)

    def render(self):
        self.pending = None
        if self.source is None:
            return
        if self.busy:
            self.dirty = True
            return
        try:
            s = self.settings()
        except ValueError:
            return
        self.busy = True
        self.dirty = False
        source, cutout = self.source, self.cutout
        layout, bg = layout_key(s), s.background

        def work():
            t = time.perf_counter()
            try:
                if s.remove_bg and cutout is None:
                    self.events.put(("busy", "Removing background with AI…"))
                    cut = pixelize.remove_background(source)
                    self.events.put(("cutout", (source, cut)))
                else:
                    cut = cutout
                result, palette = pixelize.pixelize(source, s, cutout=cut)
                self.events.put(("rendered", (source, result, palette, time.perf_counter() - t, layout, bg)))
            except Exception as e:
                self.events.put(("render_failed", str(e)))

        if s.remove_bg and cutout is None:
            self.show_busy(True)
        threading.Thread(target=work, daemon=True).start()

    def show_busy(self, on, text=None):
        if on:
            self.busy_bar.pack(fill="x", before=self.preview, pady=(0, px(6)))
            self.busy_bar.start(12)
            if text:
                self.info_label.config(text=text, fg=ACCENT_HOVER)
        else:
            self.busy_bar.stop()
            self.busy_bar.pack_forget()

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "busy":
                    self.show_busy(True, data)
                elif kind == "cutout":
                    src, cut = data
                    if src is self.source:
                        self.cutout = cut
                elif kind == "rendered":
                    self.busy = False
                    self.show_busy(False)
                    src, result, palette, secs, layout, bg = data
                    if src is self.source:
                        self.result_bg = bg
                        self.show_result(result, palette, secs, layout)
                    if self.dirty or src is not self.source:
                        self.render()
                elif kind == "render_failed":
                    self.busy = False
                    self.show_busy(False)
                    self.info_label.config(text=f"Failed: {data}", fg=BAD)
                    if self.dirty:
                        self.render()
                elif kind == "batch":
                    i, n, name = data
                    self.batch_btn.config(text=f"Stop  {i}/{n}")
                elif kind == "batch_done":
                    self.batch_finished(*data)
                elif kind == "drop":
                    self.open_files(data)
                elif kind == "install":
                    self.install_btn.config(text=f"Downloading… {data * 100:.0f}%")
                elif kind == "installed":
                    self.install_btn.config(state="normal", text="Install AI model")
                    self.refresh_ai()
                elif kind == "install_failed":
                    self.install_btn.config(state="normal", text="Install AI model")
                    messagebox.showerror("Download failed", data)
        except queue.Empty:
            pass
        self.after(50, self.poll)

    def show_result(self, result, palette, secs, layout):
        notice = self.switch_layout(layout) or self.notice
        self.notice = None
        if self.result is None and palette:
            self.brush = palette[0]  # darkest colour: a sensible first pen
            self.draw_brush()
        self.result, self.palette = result, palette
        self.match_swaps()
        self.preview.show(result=self.final())
        self.info_text = (f"{result.width} × {result.height}   ·   {len(palette)} colours   ·   "
                          f"{secs * 1000:.0f} ms")
        self.info_label.config(text=notice or self.info_text, fg=WARN if notice else TEXT)
        self.draw_swatches()
        self.update_reset_btn()
        self.save_btn.config(state="normal")

    def switch_layout(self, layout):
        """Pencil edits are pinned to pixel positions, so they only apply to renders with the same layout.

        When the layout changes, the current edits are set aside (not lost) and any edits made earlier
        for the new layout come back. Returns a notice for the info line, or None.
        """
        if layout == self.layout:
            return None
        had_paint = bool(self.edits or self.undo_stack or self.redo_stack)
        if self.layout is not None and had_paint:
            self.paint_stash[self.layout] = (self.edits, self.undo_stack, self.redo_stack)
        self.edits, self.undo_stack, self.redo_stack = self.paint_stash.pop(layout, ({}, [], []))
        self.stroke = None
        self.layout = layout
        if self.edits:
            return "Restored your paint for this size and framing"
        if had_paint:
            return "Size or framing changed: your paint is set aside and returns if you switch back"
        return None

    def match_swaps(self):
        """Point the user's colour swaps at the current palette.

        A re-render (especially with the auto palette) can shift colours slightly, so each swap follows
        the nearest new colour within SWAP_MATCH in OKLab, one swap per colour, closest first. Swaps with
        no close colour stay remembered and reapply if their colour comes back.
        """
        self.color_map, self.swap_origin = {}, {}
        if not self.color_swaps or not self.palette:
            return
        keys = list(self.color_swaps)
        old = pixelize.to_oklab(np.array(keys, dtype=np.float64))
        new = pixelize.to_oklab(np.array(self.palette, dtype=np.float64))
        dist = np.sqrt(((old[:, None] - new[None]) ** 2).sum(-1))
        used = set()
        for ki, pi in sorted(zip(*np.nonzero(dist < SWAP_MATCH)), key=lambda kp: dist[kp]):
            rgb = self.palette[pi]
            if rgb in self.color_map or ki in used:
                continue
            used.add(ki)
            self.color_map[rgb] = self.color_swaps[keys[ki]]
            self.swap_origin[rgb] = keys[ki]

    def final(self):
        """The rendered image with the user's palette swaps and pencil edits applied."""
        img = pixelize.recolor(self.result, self.color_map)
        if not self.edits:
            return img
        rgba = np.asarray(img.convert("RGBA")).copy()
        # Erasing means "back to empty": the background fill if the render has one, else transparent.
        erased = (*pixelize.parse_hex(self.result_bg), 255) if self.result_bg else (0, 0, 0, 0)
        where = np.array(list(self.edits), dtype=np.int64).reshape(-1, 2)
        values = np.array([erased if v == ERASE else v for v in self.edits.values()], dtype=np.uint8)
        inside = (where[:, 0] < rgba.shape[1]) & (where[:, 1] < rgba.shape[0])
        rgba[where[inside, 1], where[inside, 0]] = values[inside]
        return Image.fromarray(rgba, "RGBA")

    def draw_swatches(self):
        c = self.swatches
        c.delete("all")
        self.swatch_hits = []
        gap, w, n = px(3), c.winfo_width(), len(self.palette)
        # Shrink swatches a little when space is tight, then wrap onto more rows rather than hiding
        # colours: every colour must stay visible and clickable. Rows are right-aligned.
        size = max(px(10), min(px(14), (w + gap) // max(1, n) - gap))
        cols = max(1, (w + gap) // (size + gap))
        rows = max(1, -(-n // cols))
        height = max(px(18), rows * (size + gap) - gap)
        if int(c.cget("height")) != height:
            c.config(height=height)  # triggers <Configure> once more; the size is stable after that
        top = (height - (rows * (size + gap) - gap)) // 2
        for i, rgb in enumerate(self.palette):
            row, col = divmod(i, cols)
            in_row = min(cols, n - row * cols)
            x = w - in_row * (size + gap) + gap + col * (size + gap)
            y = top + row * (size + gap)
            shown = self.color_map.get(rgb, rgb)
            changed = shown != rgb
            c.create_rectangle(x, y, x + size - 1, y + size - 1, fill="#" + pixelize.to_hex(shown),
                               outline=ACCENT_HOVER if changed else BORDER, width=2 if changed else 1)
            self.swatch_hits.append((x, y, x + size, y + size, rgb))

    # ---------- palette swaps ----------

    def swatch_at(self, event):
        """Palette colour under the pointer (gaps count towards the nearest swatch), or None."""
        x, y = event.x, event.y
        return next((rgb for x0, y0, x1, y1, rgb in self.swatch_hits
                     if x0 - 1 <= x <= x1 + 1 and y0 - 1 <= y <= y1 + 1), None)

    def hover_swatch(self, event):
        rgb = self.swatch_at(event) if event else None
        self.swatches.config(cursor="hand2" if rgb else "")
        if rgb is None:
            if self.info_text and self.result is not None:
                self.info_label.config(text=self.info_text, fg=TEXT)
            return
        shown = self.color_map.get(rgb, rgb)
        if self.tool_var.get() in ("pencil", "fill"):
            self.info_label.config(text=f"#{pixelize.to_hex(shown)}   ·   click to paint with this colour",
                                   fg=ACCENT_HOVER)
            return
        text = f"#{pixelize.to_hex(shown)}   ·   click to change"
        if shown != rgb:
            text += f", right-click to restore #{pixelize.to_hex(rgb)}"
        self.info_label.config(text=text, fg=ACCENT_HOVER)

    def pick_swatch_color(self, event):
        rgb = self.swatch_at(event)
        if rgb is None:
            return
        if self.tool_var.get() in ("pencil", "fill"):
            self.set_brush(self.color_map.get(rgb, rgb))
            return
        current = "#" + pixelize.to_hex(self.color_map.get(rgb, rgb))
        chosen = colorchooser.askcolor(color=current, parent=self, title="Change colour")[1]
        if not chosen:
            return
        new = pixelize.parse_hex(chosen)
        self.color_swaps.pop(self.swap_origin.get(rgb, rgb), None)
        if new != rgb:
            self.color_swaps[rgb] = new
        self.apply_colors()

    def reset_swatch_color(self, event):
        rgb = self.swatch_at(event)
        if rgb is not None and rgb in self.color_map:
            self.color_swaps.pop(self.swap_origin[rgb], None)
            self.apply_colors()

    def reset_colors(self):
        self.color_swaps.clear()
        self.apply_colors()

    def apply_colors(self):
        self.match_swaps()
        if self.result is not None:
            self.preview.show(result=self.final())
        self.draw_swatches()
        self.update_reset_btn()

    def update_reset_btn(self):
        for btn, show in ((self.reset_colors_btn, bool(self.color_map)), (self.clear_paint_btn, bool(self.edits))):
            if show and not btn.winfo_ismapped():
                btn.pack(side="right", before=self.swatches, padx=(px(10), 0))
            elif not show and btn.winfo_ismapped():
                btn.pack_forget()

    # ---------- pencil ----------

    def update_tool(self):
        tool = self.tool_var.get()
        if tool != "view" and self.view_var.get() != "result":
            self.view_var.set("result")
        self.preview.painting = tool != "view"
        self.preview.tool_cursor = {"pencil": "pencil", "fill": "spraycan", "eraser": "dotbox"}.get(tool, "")
        self.preview.draw()

    def draw_brush(self):
        c = self.brush_box
        c.delete("all")
        n = px(22)
        c.create_rectangle(1, 1, n - 2, n - 2, fill="#" + pixelize.to_hex(self.brush), outline=BORDER)

    def set_brush(self, rgb):
        self.brush = tuple(rgb)
        self.draw_brush()
        if self.tool_var.get() not in ("pencil", "fill"):
            self.tool_var.set("pencil")

    def pick_brush(self):
        chosen = colorchooser.askcolor(color="#" + pixelize.to_hex(self.brush), parent=self,
                                       title="Pencil colour")[1]
        if chosen:
            self.set_brush(pixelize.parse_hex(chosen))

    def eyedrop(self, event):
        """Right-click a pixel to take its colour for the pencil."""
        xy = self.preview.pixel_at(event.x, event.y)
        if xy is None:
            return
        r, g, b, a = self.final().getpixel(xy)
        if a:
            self.set_brush((r, g, b))

    def paint_start(self, event):
        if self.tool_var.get() == "view":
            self.preview.pan_start(event)  # with View, a left drag moves a zoomed-in picture
            return
        if self.result is None:
            return
        if self.tool_var.get() == "fill":
            self.fill(event)
            return
        self.stroke = {}
        self.last_pixel = None
        self.paint_move(event)

    def paint_move(self, event):
        if self.preview.pan_from is not None:
            self.preview.pan_move(event)
            return
        if self.stroke is None:
            return
        xy = self.preview.pixel_at(event.x, event.y)
        if xy is None:
            self.last_pixel = None
            return
        # Fill the gap since the last event so fast drags draw a continuous line.
        points = line_points(self.last_pixel, xy) if self.last_pixel else [xy]
        self.last_pixel = xy
        value = (*self.brush, 255) if self.tool_var.get() == "pencil" else ERASE
        changed = False
        for p in points:
            if self.edits.get(p) == value:
                continue
            self.stroke.setdefault(p, self.edits.get(p))
            self.edits[p] = value
            changed = True
        if changed:
            self.preview.show(result=self.final())

    def paint_end(self, event):
        if self.preview.pan_from is not None:
            self.preview.pan_end()
        if self.stroke:
            self.push_step(self.stroke)
        self.stroke = None

    def fill(self, event):
        """Fill the connected area of the clicked colour (as shown, swaps and paint included)."""
        xy = self.preview.pixel_at(event.x, event.y)
        if xy is None:
            return
        shown = np.asarray(self.final())
        col, row = xy
        target = shown[row, col]
        if target[3] == 0:
            same = shown[..., 3] == 0  # every transparent pixel counts as one colour
        else:
            same = (shown == target).all(-1)
        value = (*self.brush, 255)
        if target[3] and tuple(int(v) for v in target) == value:
            return  # already this colour
        step = {}
        for r, c in zip(*np.nonzero(flood_region(same, col, row))):
            p = (int(c), int(r))
            step[p] = self.edits.get(p)
            self.edits[p] = value
        self.push_step(step)
        self.preview.show(result=self.final())

    def push_step(self, step):
        """Record a finished edit (stroke, fill or clear) for undo; a new edit ends the redo history."""
        self.undo_stack.append(step)
        self.redo_stack.clear()
        self.update_reset_btn()

    def apply_step(self, step):
        """Apply {pixel: edit or None}; return the step that reverses it."""
        inverse = {p: self.edits.get(p) for p in step}
        for p, value in step.items():
            if value is None:
                self.edits.pop(p, None)
            else:
                self.edits[p] = value
        return inverse

    def typing(self):
        """True while a text field has focus, so Ctrl+Z/Y edit the text instead of the paint."""
        try:
            w = self.focus_get()
        except KeyError:  # focus is in a combobox drop-down, which tkinter can't name
            return True
        if isinstance(w, ttk.Combobox) and w.instate(["readonly"]):
            return False  # pick-only lists (palette, downscale) have no text to undo
        return isinstance(w, (tk.Entry, ttk.Entry, ttk.Spinbox))

    def undo(self):
        if self.undo_stack and not self.typing():
            self.redo_stack.append(self.apply_step(self.undo_stack.pop()))
            self.after_step()

    def redo(self):
        if self.redo_stack and not self.typing():
            self.undo_stack.append(self.apply_step(self.redo_stack.pop()))
            self.after_step()

    def undo_or_redo(self, event):
        (self.redo if event.state & 0x1 else self.undo)()  # Shift held -> redo

    def after_step(self):
        self.preview.show(result=self.final())
        self.update_reset_btn()

    def clear_paint(self):
        if self.edits:
            self.push_step(self.apply_step({p: None for p in self.edits}))  # undoable
        self.after_step()

    # ---------- saving ----------

    def save(self):
        if self.result is None:
            return
        ext = "." + self.format_var.get()
        scale = 1 if ext == ".ico" else int(self.scale_var.get())
        w, h = self.result.width * scale, self.result.height * scale
        stem = self.source_path.stem if self.source_path else "pixel-art"
        folder = self.source_path.parent if self.source_path else Path.home()
        path = filedialog.asksaveasfilename(
            title="Save pixel art", initialdir=str(folder), initialfile=f"{stem}_{w}x{h}{ext}",
            defaultextension=ext, filetypes=[(FORMATS[ext[1:]], f"*{ext}"), ("All files", "*.*")])
        if not path:
            return
        path = Path(path)
        if path.suffix.lower() not in pixelize.SAVE_TYPES:
            path = path.with_name(path.name + ext)  # append, so "my.sprite" doesn't lose ".sprite"
        # The typed extension decides the format, so it also decides whether the export scale applies
        # (picking ICO and typing name.png must still honour the scale, and vice versa).
        scale = 1 if path.suffix.lower() == ".ico" else int(self.scale_var.get())
        try:
            pixelize.save(self.final(), path, scale)
        except Exception as e:
            messagebox.showerror("Save failed", str(e))
            return
        self.saved_path = path
        self.folder_btn.config(state="normal")
        self.info_label.config(text=f"Saved  →  {path.name}", fg=GOOD)

    # ---------- batch ----------

    def batch(self):
        """Convert many images with the current settings and export choices."""
        if self.batch_stop is not None:  # running: the button stops it after the current image
            self.batch_stop.set()
            self.batch_btn.config(text="Stopping…", state="disabled")
            return
        try:
            s = self.settings()
        except ValueError:
            messagebox.showerror("Batch", "Set an output size first.", parent=self)
            return
        start = self.source_path.parent if self.source_path else Path.home()
        files = filedialog.askopenfilenames(parent=self, title="Choose the images to convert",
                                            initialdir=str(start), filetypes=IMAGE_TYPES)
        if not files:
            return
        paths = [Path(f) for f in files]
        folder = filedialog.askdirectory(parent=self, title="Choose where to save the pixel art",
                                         initialdir=str(paths[0].parent), mustexist=False)
        if not folder:
            return
        folder = Path(folder)
        ext = "." + self.format_var.get()
        scale = 1 if ext == ".ico" else int(self.scale_var.get())
        # Colour swaps carry over only with a fixed palette, where every picture shares the colours.
        # Pencil edits belong to this picture alone.
        mapping = dict(self.color_map) if s.palette != "auto" else {}
        stop = self.batch_stop = threading.Event()
        self.batch_btn.config(text=f"Stop  1/{len(paths)}")

        def work():
            saved, failed, taken = [], [], set()
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self.events.put(("batch_done", ([], [(folder, f"can't create the folder: {e.strerror or e}")],
                                                len(paths), folder, False)))
                return
            for i, src in enumerate(paths, 1):
                if stop.is_set():
                    break
                self.events.put(("batch", (i, len(paths), src.name)))
                try:
                    saved.append(pixelize.run_one(src, s, mapping, scale, folder=folder, ext=ext, taken=taken)[3])
                except pixelize.Failed as e:
                    failed.append((src, str(e)))
                except Exception as e:  # one odd file shouldn't stop the rest
                    failed.append((src, f"{src.name}: {e.__class__.__name__}: {e}"))
            self.events.put(("batch_done", (saved, failed, len(paths), folder, stop.is_set())))

        threading.Thread(target=work, daemon=True).start()

    def batch_finished(self, saved, failed, n, folder, stopped):
        self.batch_stop = None
        self.batch_btn.config(text="Batch…", state="normal")
        if saved:
            self.saved_path = saved[0]
            self.folder_btn.config(state="normal")
        text = f"Batch: {len(saved)} of {n} saved to {folder.name or folder}"
        if stopped:
            text += ", stopped"
        if failed:
            text += f", {len(failed)} failed"
        self.info_label.config(text=text, fg=WARN if failed or stopped else GOOD)
        if failed:
            lines = [msg for _, msg in failed[:8]]
            if len(failed) > 8:
                lines.append(f"…and {len(failed) - 8} more")
            messagebox.showwarning("Batch", f"{len(failed)} of {n} couldn't be converted:\n\n" + "\n".join(lines),
                                   parent=self)

    def show_folder(self):
        if self.saved_path and self.saved_path.exists():
            reveal(self.saved_path)


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
        except Exception:
            pass
    arg = sys.argv[1] if len(sys.argv) > 1 and Path(sys.argv[1]).is_file() else None
    App(arg).mainloop()
