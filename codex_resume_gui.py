# Codex Auto-Resume
# Copyright (C) 2026 Mattia Sabatini
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY.
# See the LICENSE file for details.

"""Codex Auto-Resume - GUI for Windows and Linux.

Run:  pythonw codex_resume_gui.py              (Windows, normal window)
      python3 codex_resume_gui.py              (Linux)
      add --minimized to start next to the clock (used when it starts at sign-in)
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import car_core as core  # noqa: E402

try:  # robot icon and green check boxes (pip install pillow)
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None
try:  # tray icon next to the clock (pip install pystray)
    import pystray
except Exception:  # ImportError, or no tray backend (e.g. Linux without a desktop session)
    pystray = None
if Image is None:
    pystray = None

SCRIPT = Path(__file__).resolve()
ICON = SCRIPT.parent / "assets" / "robot.ico"
APP_ID = "CodexAutoResume.GUI"
CHECK_GREEN = "#2e9e44"
IS_WINDOWS = os.name == "nt"
UI_FONT = "Segoe UI" if IS_WINDOWS else "DejaVu Sans"
MONO_FONT = "Consolas" if IS_WINDOWS else "DejaVu Sans Mono"


def bold(size: int) -> tuple:
    return ("Segoe UI Semibold", size) if IS_WINDOWS else (UI_FONT, size, "bold")


# Palette taken from the robot icon: slate blue + teal, on a soft grey-blue background
C = {
    "bg": "#f3f6fb", "card": "#ffffff", "border": "#d8e0ec", "text": "#26344a", "muted": "#6b7a90",
    "primary": "#4f6d9a", "primary_dark": "#3e5880", "primary_light": "#e6edf7",
    "teal": "#5fb3ab", "header": "#45608a", "row_on": "#e9f6ee", "select": "#cfe0f5",
    "ok": "#2e7d4f", "paused": "#b26a00", "error": "#c62828", "log_bg": "#243044", "log_fg": "#d5e1f0",
}


def apply_theme(root: tk.Tk) -> None:
    st = ttk.Style(root)
    st.theme_use("clam")  # the only built-in theme that honours custom colours
    font = (UI_FONT, 10)
    root.configure(background=C["bg"])
    st.configure(".", background=C["bg"], foreground=C["text"], font=font, bordercolor=C["border"],
                 lightcolor=C["bg"], darkcolor=C["bg"], troughcolor=C["border"], focuscolor=C["primary"])
    st.configure("TFrame", background=C["bg"])
    st.configure("Card.TFrame", background=C["card"])
    st.configure("TLabel", background=C["bg"], foreground=C["text"])
    st.configure("Muted.TLabel", foreground=C["muted"])
    st.configure("TLabelframe", background=C["bg"], bordercolor=C["border"], relief="solid", borderwidth=1)
    st.configure("TLabelframe.Label", background=C["bg"], foreground=C["primary_dark"],
                 font=bold(10))
    st.configure("Header.TFrame", background=C["header"])
    st.configure("Header.TLabel", background=C["header"], foreground="#ffffff", font=bold(15))
    st.configure("Badge.TLabel", foreground="#ffffff", font=bold(9), padding=(10, 3))
    # buttons
    st.configure("TButton", background=C["card"], foreground=C["text"], bordercolor="#c3cddc",
                 lightcolor=C["card"], darkcolor=C["card"], padding=(12, 5), relief="solid", borderwidth=1)
    st.map("TButton", background=[("pressed", C["select"]), ("active", C["primary_light"])],
           bordercolor=[("active", C["primary"])])
    st.configure("Accent.TButton", background=C["primary"], foreground="#ffffff", bordercolor=C["primary"],
                 lightcolor=C["primary"], darkcolor=C["primary"])
    st.map("Accent.TButton", background=[("pressed", C["primary_dark"]), ("active", C["primary_dark"])],
           foreground=[("active", "#ffffff")])
    st.configure("Danger.TButton", foreground=C["error"])
    st.map("Danger.TButton", background=[("active", "#fdecec")], bordercolor=[("active", C["error"])])
    # inputs
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        st.configure(w, fieldbackground=C["card"], bordercolor=C["border"], lightcolor=C["card"],
                     darkcolor=C["card"], padding=4, arrowcolor=C["primary"])
        st.map(w, bordercolor=[("focus", C["primary"])], lightcolor=[("focus", C["primary"])])
    st.configure("TCheckbutton", background=C["bg"], indicatorbackground=C["card"],
                 indicatorforeground=CHECK_GREEN, indicatormargin=(0, 0, 6, 0))
    st.map("TCheckbutton", background=[("active", C["bg"])],
           indicatorbackground=[("selected", C["card"]), ("active", C["primary_light"])])
    st.configure("Card.TCheckbutton", background=C["card"])
    st.map("Card.TCheckbutton", background=[("active", C["card"])])
    # chat list
    st.configure("Treeview", background=C["card"], fieldbackground=C["card"], foreground=C["text"],
                 rowheight=28, bordercolor=C["border"], indent=0)
    st.map("Treeview", background=[("selected", C["select"])], foreground=[("selected", C["text"])])
    st.configure("Treeview.Heading", background=C["primary_light"], foreground=C["primary_dark"],
                 font=bold(10), relief="flat", padding=(6, 6), bordercolor=C["border"])
    st.map("Treeview.Heading", background=[("active", C["select"])])
    st.configure("Vertical.TScrollbar", background=C["primary_light"], arrowcolor=C["primary"],
                 bordercolor=C["bg"], troughcolor=C["bg"])
    st.configure("TPanedwindow", background=C["bg"])
    st.configure("Sash", sashthickness=8)
    # combobox drop-down list (a classic Tk widget)
    root.option_add("*TCombobox*Listbox.background", C["card"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["select"])
    root.option_add("*TCombobox*Listbox.selectForeground", C["text"])


def make_robot_images():
    """(normal, red) robot icons as Pillow images; red = every coloured pixel turned red."""
    if Image is None or not ICON.exists():
        return None, None
    raw = Image.open(ICON).convert("RGBA")
    # crop the transparent margin and centre on a square canvas, so the robot fills the icon
    x0, y0, x1, y1 = raw.getchannel("A").getbbox()
    side = max(x1 - x0, y1 - y0)
    normal = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    normal.paste(raw.crop((x0, y0, x1, y1)), ((side - (x1 - x0)) // 2, (side - (y1 - y0)) // 2))
    h, s, v = normal.convert("RGB").convert("HSV").split()
    # saturated pixels (body, ears, antenna) -> red hue; pale pixels (eyes, mouth) unchanged
    mask = s.point(lambda x: 255 if x > 50 else 0)
    h = Image.composite(Image.new("L", normal.size, 0), h, mask)
    s = Image.composite(s.point(lambda x: min(255, int(x * 1.8) + 60)), s, mask)
    red = Image.merge("HSV", (h, s, v)).convert("RGB").convert("RGBA")
    red.putalpha(normal.getchannel("A"))
    return normal, red


def icon_frame(square, size, stretch=1.15):
    """One icon frame: the head fills the full width and is made a little taller (not cropped),
    so it uses more of the taskbar slot, which is square while the head is wider than tall."""
    head = square.crop(square.getchannel("A").point(lambda a: 255 if a > 40 else 0).getbbox())
    w = size
    h = min(size, round(size * head.height / head.width * stretch))
    frame = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    frame.paste(head.resize((w, h), Image.LANCZOS), (0, (size - h) // 2))
    return frame


def taskbar_variant(img):
    """Robot head only (cut at the neck): fills the small taskbar and tray icon slots better."""
    alpha = img.getchannel("A")
    x0, y0, x1, y1 = alpha.getbbox()
    h = y1 - y0
    # the neck is the narrowest opaque row in the middle of the robot
    widths = [(sum(1 for x in range(x0, x1) if alpha.getpixel((x, y)) > 40), y)
              for y in range(y0 + int(h * 0.35), y0 + int(h * 0.75))]
    neck = min((w, y) for w, y in widths if w > 0)[1]
    cut = img.crop((x0, y0, x1, neck))
    x0, y0, x1, y1 = cut.getchannel("A").getbbox()
    cut = cut.crop((x0, y0, x1, y1))
    side = max(cut.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(cut, ((side - cut.width) // 2, (side - cut.height) // 2))
    return square


def make_check_images(master, size: int = 16, mixed: bool = False):
    """(checked, unchecked) square boxes, plus a "some checked" box (a dash) when mixed is True:
    drawn 4x larger, then scaled down for smooth edges."""
    if Image is None:  # Pillow missing: plain text-free images
        blank = tk.PhotoImage(master=master, width=size, height=size)
        return (blank, blank, blank) if mixed else (blank, blank)
    from PIL import ImageDraw, ImageTk
    big = size * 4
    m, r = big * 0.06, big * 0.16  # margin, corner radius

    def box(state: str):
        img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([m, m, big - m, big - m], radius=r, fill="#ffffff",
                            outline="#8a8a8a" if state == "off" else CHECK_GREEN, width=int(big * 0.08))
        if state == "on":
            d.line([(big * 0.24, big * 0.52), (big * 0.42, big * 0.70), (big * 0.77, big * 0.30)],
                   fill=CHECK_GREEN, width=int(big * 0.13), joint="curve")
        elif state == "mixed":
            d.line([(big * 0.28, big * 0.5), (big * 0.72, big * 0.5)], fill=CHECK_GREEN, width=int(big * 0.13))
        return ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS), master=master)

    return (box("on"), box("off"), box("mixed")) if mixed else (box("on"), box("off"))


def make_radio_images(master, size: int = 17):
    """(selected, unselected) round radio buttons in the same green style as the check boxes."""
    from PIL import ImageDraw, ImageTk
    big = size * 4
    m = big * 0.06

    def dot(on: bool):
        img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([m, m, big - m, big - m], fill="#ffffff", outline=CHECK_GREEN if on else "#8a8a8a",
                  width=int(big * 0.08))
        if on:
            c = big * 0.29
            d.ellipse([c, c, big - c, big - c], fill=CHECK_GREEN)
        return ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS), master=master)

    return dot(True), dot(False)


HOURS = [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]
RIGHT_W = 380  # width of the "Selected chat" panel


_LOCK = None


def single_instance() -> bool:
    global _LOCK
    if not IS_WINDOWS:  # Linux: hold a lock on a file for as long as the app runs
        import fcntl
        core.APP_DIR.mkdir(parents=True, exist_ok=True)
        _LOCK = open(core.APP_DIR / "gui.lock", "w")
        try:
            fcntl.flock(_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\CodexAutoResumeGUI")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def set_taskbar_identity() -> None:
    """Give the window its own taskbar entry/icon instead of pythonw's."""
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass


class Tooltip:
    """Small help popup shown while the mouse is over a widget."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _event=None) -> None:
        if self.tip:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() - 10
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        tk.Label(self.tip, text=self.text, justify="left", wraplength=340, background="#ffffe0",
                 relief="solid", borderwidth=1, padx=6, pady=4).pack()
        self.tip.update_idletasks()
        self.tip.wm_geometry(f"+{x}+{y - self.tip.winfo_height()}")

    def hide(self, _event=None) -> None:
        if self.tip:
            self.tip.destroy()
            self.tip = None


class App(tk.Tk):
    def __init__(self, minimized: bool):
        super().__init__()
        self.title("Codex Auto-Resume")
        if ICON.exists() and IS_WINDOWS:
            self.iconbitmap(default=str(ICON))
        apply_theme(self)
        # size the window to the screen so the right-hand panel is always fully visible
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1440, sw - 80), min(820, sh - 100)
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - 20)}")
        self.minsize(min(1000, sw - 40), min(720, sh - 80))
        self.log_queue: "queue.Queue[str]" = queue.Queue()
        self.watcher = core.Watcher(log_cb=self.log_queue.put)
        self.chats: dict = {}
        self.selected = None
        self.tray = None
        self.robot_normal, self.robot_red = make_robot_images()
        self.icon_error = None  # unknown until the first refresh

        self._build()
        self.reload_chats()
        self.watcher.start()
        self.after(500, self._tick)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        if minimized:
            self.after(200, self.hide_to_tray if self.v_tray.get() else self.iconify)

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        cfg = self.watcher.cfg
        # ---- header: robot, title, status badge
        header = ttk.Frame(self, style="Header.TFrame", padding=(14, 10))
        header.pack(fill="x")
        if self.robot_normal is not None:
            self._header_imgs = {e: ImageTk.PhotoImage(img.resize((38, 38), Image.LANCZOS), master=self)
                                 for e, img in ((False, self.robot_normal), (True, self.robot_red))}
            self.header_robot = tk.Label(header, image=self._header_imgs[False], background=C["header"], borderwidth=0)
            self.header_robot.pack(side="left")
        ttk.Label(header, text="Codex Auto-Resume", style="Header.TLabel").pack(side="left", padx=(10, 0))
        self.status_var = tk.StringVar()
        self.status_lbl = tk.Label(header, textvariable=self.status_var, font=bold(10),
                                   foreground="#ffffff", background=C["ok"], padx=12, pady=4)
        self.status_lbl.pack(side="right")

        top = ttk.Frame(self, padding=(10, 10, 10, 0))
        top.pack(fill="x")
        b = ttk.Button(top, text="Check now", style="Accent.TButton", command=self.watcher.wake)
        b.pack(side="left", padx=(0, 2))
        Tooltip(b, "Check the Codex logs right away instead of waiting for the next check.")
        self.pause_btn = ttk.Button(top, command=self.toggle_pause)
        self.pause_btn.pack(side="left", padx=2)
        Tooltip(self.pause_btn, "Stop all automatic resumes for now. Usage limits are still detected; "
                                "resumes that came due during the pause start when you resume.")
        b = ttk.Button(top, text="Exit", style="Danger.TButton", command=self.quit_app)
        b.pack(side="left", padx=2)
        Tooltip(b, "Quit the app. Chats will no longer be resumed until you start it again.")

        bar = ttk.Frame(self, padding=(10, 8))
        bar.pack(fill="x")
        ttk.Label(bar, text="Search:").pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.fill_tree())
        ttk.Entry(bar, textvariable=self.search_var, width=30).pack(side="left", padx=4)
        b = ttk.Button(bar, text="Refresh chat list", command=self.reload_chats)
        b.pack(side="left", padx=(0, 4))
        Tooltip(b, "Reload the chats from Codex, to see chats created, renamed or archived since the app started.")
        self.only_enabled = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Show only auto-resume chats", variable=self.only_enabled,
                        command=self.fill_tree).pack(side="left", padx=8)
        self.show_archived = tk.BooleanVar(value=cfg.get("show_archived", False))
        ttk.Checkbutton(bar, text="Show archived", variable=self.show_archived,
                        command=self._archived_changed).pack(side="left")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=10)

        # ---- chat list
        left = ttk.Frame(body)
        cols = ("name", "window", "status", "updated", "cwd")
        self.check_img, self.blank_img, self.mixed_img = make_check_images(self, mixed=True)
        self._box_on, self._box_off = make_check_images(self, size=17)
        if Image is not None:  # same green-check boxes for every checkbox in the window
            st = ttk.Style(self)
            st.element_create("Box.indicator", "image", self._box_off, ("selected", self._box_on),
                              width=25, sticky="w")
            st.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
                ("Box.indicator", {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w",
                                       "children": [("Checkbutton.label", {"sticky": "nswe"})]})]})])
            st.configure("TCheckbutton", padding=(0, 2))
            self._radio_on, self._radio_off = make_radio_images(self)
            st.element_create("Dot.indicator", "image", self._radio_off, ("selected", self._radio_on),
                              width=25, sticky="w")
            st.layout("TRadiobutton", [("Radiobutton.padding", {"sticky": "nswe", "children": [
                ("Dot.indicator", {"side": "left", "sticky": ""}),
                ("Radiobutton.focus", {"side": "left", "sticky": "w",
                                       "children": [("Radiobutton.label", {"sticky": "nswe"})]})]})])
            st.configure("TRadiobutton", padding=(0, 2), background=C["bg"])
            st.map("TRadiobutton", background=[("active", C["bg"])])
        self.tree = ttk.Treeview(left, columns=cols, show="tree headings", selectmode="browse")
        # the box in the header turns auto-resume on/off for all the chats shown in the list
        # (box on the left of the text, like the boxes in the rows below)
        ttk.Style(self).layout("Treeview.Heading", [("Treeheading.cell", {"sticky": "nswe"}), (
            "Treeheading.border", {"sticky": "nswe", "children": [("Treeheading.padding", {"sticky": "nswe", "children": [
                ("Treeheading.image", {"side": "left", "sticky": ""}), ("Treeheading.text", {"sticky": "we"})]})]})])
        self.tree.heading("#0", text=" Auto", image=self.blank_img, anchor="w", command=self.toggle_all)
        self.tree.column("#0", width=72, minwidth=72, stretch=False, anchor="center")
        for col, text, width, anchor in (
            ("name", "Chat", 260, "w"), ("window", "Time window", 140, "center"),
            ("status", "Status", 210, "w"), ("updated", "Last activity", 105, "center"), ("cwd", "Folder", 140, "w"),
        ):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor, stretch=col in ("name", "status", "cwd"))
        ysb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.bind("<Button-1>", self.on_tree_click, add="+")
        self.tree.tag_configure("enabled", background=C["row_on"])
        left.pack(side="left", fill="both", expand=True)

        # ---- detail panel (fixed width, always fully visible)
        right = ttk.LabelFrame(body, text="Selected chat", padding=12, width=RIGHT_W)
        right.pack(side="right", fill="y", padx=(10, 0), before=left)
        right.pack_propagate(False)  # fixed width: never squeezed by the chat list
        self.d_name = ttk.Label(right, text="Select a chat on the left", wraplength=RIGHT_W - 40,
                                font=bold(11))
        self.d_name.pack(anchor="w", pady=(0, 10))

        self.detail = ttk.Frame(right)  # hidden until a chat is selected
        self.v_enabled = tk.BooleanVar()
        ttk.Checkbutton(self.detail, text="Auto-resume", variable=self.v_enabled,
                        command=self.save_detail).pack(anchor="w")

        # options shown only when auto-resume is on
        self.opts = ttk.Frame(self.detail, padding=(18, 4, 0, 0))
        self.v_once = tk.StringVar(value="always")
        how = ttk.Frame(self.opts)
        how.pack(anchor="w", pady=(0, 6))
        rb = ttk.Radiobutton(how, text="Every time", value="always", variable=self.v_once, command=self.save_detail)
        rb.pack(side="left", padx=(0, 14))
        Tooltip(rb, "Resume this chat every time it hits the usage limit.")
        rb = ttk.Radiobutton(how, text="Only once", value="once", variable=self.v_once, command=self.save_detail)
        rb.pack(side="left")
        Tooltip(rb, "Resume this chat the next time its limit resets, then turn auto-resume off for it.")
        self.v_window = tk.BooleanVar()
        self.window_cb = ttk.Checkbutton(self.opts, text="Only within a time window", variable=self.v_window,
                                         command=self.save_detail)
        self.window_cb.pack(anchor="w")
        self.win_frame = ttk.Frame(self.opts, padding=(18, 2, 0, 0))  # shown only when the window is on
        row = ttk.Frame(self.win_frame)
        row.pack(anchor="w")
        self.v_start, self.v_end = tk.StringVar(), tk.StringVar()
        ttk.Label(row, text="from").pack(side="left")
        cb1 = ttk.Combobox(row, textvariable=self.v_start, values=HOURS, width=6)
        cb1.pack(side="left", padx=3)
        ttk.Label(row, text="to").pack(side="left")
        cb2 = ttk.Combobox(row, textvariable=self.v_end, values=HOURS, width=6)
        cb2.pack(side="left", padx=3)
        for cb in (cb1, cb2):
            cb.bind("<<ComboboxSelected>>", lambda e: self.save_detail())
            cb.bind("<FocusOut>", lambda e: self.save_detail())

        ttk.Label(self.opts, text="Message sent when resuming:").pack(anchor="w", pady=(10, 0))
        self.v_prompt = tk.StringVar()
        pe = ttk.Entry(self.opts, textvariable=self.v_prompt, width=38)
        pe.pack(anchor="w", fill="x")
        pe.bind("<FocusOut>", lambda e: self.save_detail())
        pe.bind("<Return>", lambda e: self.save_detail())

        self.d_status = ttk.Label(self.detail, text="", wraplength=RIGHT_W - 40, foreground=C["ok"],
                                  font=bold(10))
        btns = ttk.Frame(self.detail)
        btns.pack(fill="x", pady=(14, 0))
        self.d_status.pack(anchor="w", pady=10)
        btns.columnconfigure((0, 1), weight=1, uniform="b")
        ttk.Button(btns, text="Resume now", style="Accent.TButton",
                   command=self.resume_now).grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=(0, 6))
        ttk.Button(btns, text="Last run log", command=self.open_run_log).grid(row=0, column=1, sticky="ew",
                                                                            padx=(3, 0), pady=(0, 6))
        ttk.Button(btns, text="Cancel scheduled resume", command=self.cancel_job).grid(row=1, column=0, columnspan=2,
                                                                                       sticky="ew")

        # ---- settings
        st_box = ttk.LabelFrame(self, text="Settings", padding=(10, 6))
        st_box.pack(fill="x", padx=10, pady=(8, 0))
        st = ttk.Frame(st_box)
        st.pack(fill="x")
        self.v_autostart = tk.BooleanVar(value=core.autostart_enabled())
        ttk.Checkbutton(st, text="Start when I sign in to Windows" if IS_WINDOWS else "Start when I log in",
                        variable=self.v_autostart,
                        command=self.toggle_autostart).pack(side="left")
        self.v_tray = tk.BooleanVar(value=cfg.get("minimize_to_tray", True))
        cb = ttk.Checkbutton(st, text="Minimize to tray instead of closing", variable=self.v_tray,
                             command=self.save_settings)
        cb.pack(side="left", padx=12)
        Tooltip(cb, "On: the X button hides the window and leaves a small robot icon next to the clock; "
                    "chats keep being resumed. Click the icon to open the window again, right-click it to exit.\n\n"
                    "Off: the X button exits the app.")
        self.v_bypass = tk.BooleanVar(value=cfg.get("bypass_sandbox", False))
        cb = ttk.Checkbutton(st, text="Full access when resuming", variable=self.v_bypass,
                             command=self.save_settings)
        cb.pack(side="left", padx=12)
        Tooltip(cb, "Off (recommended): a resumed chat keeps its own sandbox, and any action that would "
                    "need your approval is refused, because nobody is there to approve it.\n\n"
                    "On: the resumed chat runs with no sandbox and no approvals, so it can run any command "
                    "and change any file on this PC. Use only for chats you trust.")
        lbl = ttk.Label(st, text="Check every")
        lbl.pack(side="left", padx=(12, 2))
        self.v_poll = tk.StringVar(value=str(cfg.get("poll_seconds", 60)))
        sp = ttk.Spinbox(st, from_=10, to=3600, increment=10, textvariable=self.v_poll, width=5,
                         command=self.save_settings)
        sp.pack(side="left")
        sp.bind("<FocusOut>", lambda e: self.save_settings())
        sp.bind("<Return>", lambda e: self.save_settings())
        ttk.Label(st, text="seconds").pack(side="left", padx=(2, 0))
        for w in (lbl, sp):
            Tooltip(w, "How often the Codex logs are checked for chats that hit the usage limit "
                       "(10-3600 s, default 60). Scheduled resumes always start on time, whatever this value.")
        self.v_close_codex = tk.BooleanVar(value=cfg.get("close_codex_app", False))
        self.v_timing = {k: tk.StringVar(value=str(core.timing(cfg, k))) for k in core.TIMINGS}

        def number(parent, key, tip):
            low, high = core.TIMINGS[key]
            sp = ttk.Spinbox(parent, from_=low, to=high, textvariable=self.v_timing[key], width=4,
                             command=self.save_settings)
            sp.pack(side="left", padx=2)
            sp.bind("<FocusOut>", lambda e: self.save_settings())
            sp.bind("<Return>", lambda e: self.save_settings())
            Tooltip(sp, tip + f" ({low}-{high}, default {core.DEFAULT_CONFIG[key]})")
            return sp

        def text(parent, value, pad=(0, 0)):
            ttk.Label(parent, text=value).pack(side="left", padx=pad)

        def line(parent, indent=0):
            f = ttk.Frame(parent)
            f.pack(fill="x", pady=(2, 0), padx=(indent, 0))
            return f

        boxes = ttk.Frame(self)
        boxes.pack(fill="x", padx=10, pady=(6, 0))
        retry = ttk.LabelFrame(boxes, text="When a resume cannot start yet", padding=(10, 4))
        retry.pack(side="left", fill="both", expand=True)
        r = line(retry)
        text(r, "Limit not lifted yet at the reset time: try again every")
        number(r, "quick_retry_seconds", "Seconds to wait when Codex still reports the limit at the "
                                         "reset time (after 10 minutes it waits at least 5 minutes)")
        text(r, "seconds")
        r = line(retry)
        text(r, "Chat open in the Codex app: try again every")
        number(r, "busy_retry_minutes", "Minutes to wait when the Codex app keeps the chat open "
                                        "(or cannot be closed yet)")
        text(r, "minutes")
        if IS_WINDOWS:
            app_box = ttk.LabelFrame(boxes, text="Codex app", padding=(10, 4))
            app_box.pack(side="left", fill="both", expand=True, padx=(8, 0))
            cb = ttk.Checkbutton(app_box, text="Close Codex to resume a chat it keeps open, then reopen it",
                                 variable=self.v_close_codex, command=self.save_settings)
            cb.pack(anchor="w")
            Tooltip(cb, "The Codex app keeps the chats you used open, and while it does Codex refuses "
                        "to resume them from outside.\n\n"
                        "Off: the resume waits and tries again; close the Codex app yourself to let it start.\n\n"
                        "On: the Codex app is closed, the chats are resumed, and the app is opened again. "
                        "Only when both conditions below are met; otherwise it tries again later.")
            r = line(app_box, 24)
            text(r, "only if no Codex chat was active for")
            self._idle_spins = [number(r, "codex_idle_minutes", "Minutes with no activity in any Codex chat")]
            text(r, "minutes")
            r = line(app_box, 24)
            text(r, "and nobody used the PC for")
            self._idle_spins.append(number(r, "pc_idle_minutes", "Minutes without keyboard or mouse input; "
                                                                 "0 = do not check"))
            text(r, "minutes (0 = don't check)")
            self._sync_close_codex()

        # ---- log
        lf = ttk.LabelFrame(self, text="Activity log", padding=6)
        lf.pack(fill="both", padx=10, pady=10)
        self.log_text = tk.Text(lf, height=4, state="disabled", font=(MONO_FONT, 9), wrap="none",
                                background=C["log_bg"], foreground=C["log_fg"], relief="flat",
                                padx=8, pady=6, borderwidth=0, highlightthickness=0)
        self.log_text.pack(fill="both", expand=True)
        try:
            for line in core.LOG_PATH.read_text(encoding="utf-8").splitlines()[-50:]:
                self._append_log(line)
        except OSError:
            pass

    def _update_visibility(self) -> None:
        if self.v_enabled.get():
            self.opts.pack(anchor="w", fill="x", after=self.detail.winfo_children()[0])
        else:
            self.opts.pack_forget()
        if self.v_window.get():
            self.win_frame.pack(anchor="w", fill="x", after=self.window_cb)
        else:
            self.win_frame.pack_forget()

    # ------------------------------------------------------------------ data
    def _archived_changed(self) -> None:
        with self.watcher.lock:
            self.watcher.cfg["show_archived"] = self.show_archived.get()
        self.watcher.save()
        self.reload_chats()

    def reload_chats(self) -> None:
        try:
            chats = core.list_chats(include_archived=self.show_archived.get())
        except Exception as exc:
            messagebox.showerror("Error", f"Could not read the Codex chats:\n{exc}")
            return
        self.chats = {c.id: c for c in chats}
        self.fill_tree()

    def fill_tree(self) -> None:
        q = self.search_var.get().lower().strip()
        self.tree.delete(*self.tree.get_children())
        cfg = self.watcher.cfg
        for c in self.chats.values():
            s = core.chat_settings(cfg, c.id)
            if self.only_enabled.get() and not s["enabled"]:
                continue
            if q and q not in c.name.lower() and q not in c.cwd.lower() and q not in c.id:
                continue
            self.tree.insert("", "end", iid=c.id, values=self._row(c, s), image=self._check(s),
                             tags=("enabled",) if s["enabled"] else ())
        if self.selected and self.tree.exists(self.selected):
            self.tree.selection_set(self.selected)
            self.tree.see(self.selected)
        self._update_header_box()

    def _update_header_box(self) -> None:
        """Header box: ticked if every chat shown is on, a dash if only some are, empty if none."""
        shown = self.tree.get_children()
        on = sum(core.chat_settings(self.watcher.cfg, t)["enabled"] for t in shown)
        img = self.check_img if shown and on == len(shown) else self.mixed_img if on else self.blank_img
        self.tree.heading("#0", image=img)

    def toggle_all(self) -> None:
        """Turn auto-resume on for every chat shown (or off, if they are all on already).
        Chats that are already on keep their own settings; the others are set to every time, any hour."""
        shown = self.tree.get_children()
        if not shown:
            return
        cfg = self.watcher.cfg
        off = [t for t in shown if not core.chat_settings(cfg, t)["enabled"]]
        filtered = " shown in the list" if self.search_var.get().strip() or self.only_enabled.get() else ""
        if off:
            msg = (f"Turn on auto-resume for {len(off)} chat{'s' * (len(off) != 1)}{filtered}?\n\n"
                   "They will be resumed every time, at any hour. You can change each chat afterwards.")
            if len(off) < len(shown):
                msg += "\nChats that are already on keep their settings."
            if not messagebox.askyesno("Turn on all", msg):
                return
            with self.watcher.lock:
                for t in off:
                    s = core.chat_settings(cfg, t)
                    s.update(enabled=True, once=False, window_enabled=False)
                    cfg["chats"][t] = s
        else:
            if not messagebox.askyesno("Turn off all", f"Turn off auto-resume for all {len(shown)} chat"
                                       f"{'s' * (len(shown) != 1)}{filtered}?\n\nTheir settings are kept."):
                return
            with self.watcher.lock:
                for t in shown:
                    s = core.chat_settings(cfg, t)
                    s["enabled"] = False
                    cfg["chats"][t] = s
        self.watcher.save()
        self.watcher.wake()
        self.fill_tree()
        if self.selected and self.tree.exists(self.selected):
            self.on_select()

    def _named(self, text: str) -> str:
        """Show chat names instead of chat ids in messages."""
        for c in self.chats.values():
            if c.id[:8] in text:
                text = text.replace(f"chat {c.id[:8]}", f'"{c.name[:40]}"')
        return text

    def _check(self, s: dict):
        return self.check_img if s["enabled"] else self.blank_img

    def _row(self, c: core.Chat, s: dict) -> tuple:
        if not s["enabled"]:
            window = ""
        elif s["window_enabled"]:
            window = f"{s['window_start']}-{s['window_end']}"
        else:
            window = "any time"
        if s["enabled"] and s.get("once"):
            window += ", once"
        name = ("[archived] " if c.archived else "") + c.name
        return (name, window, self.watcher.describe(c.id),
                datetime.fromtimestamp(c.updated_at).strftime("%d/%m %H:%M"), c.cwd)

    def refresh_rows(self) -> None:
        for iid in self.tree.get_children():
            c = self.chats.get(iid)
            if c:
                s = core.chat_settings(self.watcher.cfg, iid)
                self.tree.item(iid, values=self._row(c, s), image=self._check(s))
        self._update_header_box()

    # ------------------------------------------------------------------ detail panel
    def on_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.selected = sel[0]
        c = self.chats[self.selected]
        s = core.chat_settings(self.watcher.cfg, c.id)
        self.d_name.config(text=c.name)
        self.v_enabled.set(s["enabled"])
        self.v_window.set(s["window_enabled"])
        self.v_once.set("once" if s.get("once") else "always")
        self.v_start.set(s["window_start"])
        self.v_end.set(s["window_end"])
        self.v_prompt.set(s["prompt"])
        self.d_status.config(text=self.watcher.describe(c.id))
        self.detail.pack(fill="both", expand=True)
        self._update_visibility()

    def on_tree_click(self, event) -> None:
        """A click on the box in the Auto column turns auto-resume on/off for that chat."""
        if self.tree.identify_column(event.x) != "#0" or self.tree.identify_region(event.x, event.y) not in ("tree", "cell"):
            return
        tid = self.tree.identify_row(event.y)
        if not tid:
            return
        with self.watcher.lock:
            s = core.chat_settings(self.watcher.cfg, tid)
            s["enabled"] = not s["enabled"]
            self.watcher.cfg["chats"][tid] = s
        self.watcher.save()
        self.watcher.wake()
        self.selected = tid
        self.fill_tree()
        self.on_select()

    def save_detail(self) -> None:
        if not self.selected:
            return
        self._update_visibility()
        start, end = self.v_start.get().strip(), self.v_end.get().strip()
        if self.v_window.get() and (not core.parse_hhmm(start) or not core.parse_hhmm(end)):
            messagebox.showwarning("Invalid time", "Use the HH:MM format, for example 08:30.")
            return
        with self.watcher.lock:
            self.watcher.cfg["chats"][self.selected] = {
                "enabled": self.v_enabled.get(),
                "window_enabled": self.v_window.get(),
                "once": self.v_once.get() == "once",
                "window_start": start or "08:00",
                "window_end": end or "23:00",
                "prompt": self.v_prompt.get().strip() or core.DEFAULT_PROMPT,
            }
        self.watcher.save()
        self.fill_tree()
        self.watcher.wake()

    def resume_now(self) -> None:
        if not self.selected:
            return
        c = self.chats[self.selected]
        if not messagebox.askyesno("Resume now", f"Send \"{self.v_prompt.get()}\" to this chat now?\n\n{c.name}"):
            return
        if not self.watcher.launch_resume(c.id, manual=True):
            messagebox.showwarning("Resume now", "Resume not started (already running, or Codex not found). See the activity log.")

    def cancel_job(self) -> None:
        if self.selected:
            self.watcher.cancel_job(self.selected)
            self.refresh_rows()

    def open_run_log(self) -> None:
        job = self.watcher.cfg["jobs"].get(self.selected or "", {})
        path = job.get("run_log")
        if path and Path(path).exists():
            core.open_file(path)
        else:
            messagebox.showinfo("Run log", "This chat has not been resumed yet.")

    # ------------------------------------------------------------------ settings
    def toggle_pause(self) -> None:
        with self.watcher.lock:
            self.watcher.cfg["paused"] = not self.watcher.cfg.get("paused")
        self.watcher.save()
        self.watcher.wake()

    def toggle_autostart(self) -> None:
        try:
            core.set_autostart(self.v_autostart.get(), SCRIPT)
        except Exception as exc:
            messagebox.showerror("Start at sign-in", f"Could not change the setting:\n{exc}")
        self.v_autostart.set(core.autostart_enabled())

    def _sync_close_codex(self) -> None:
        for sp in getattr(self, "_idle_spins", []):
            sp.configure(state="normal" if self.v_close_codex.get() else "disabled")

    def save_settings(self) -> None:
        try:
            poll = max(10, min(3600, int(self.v_poll.get())))
        except ValueError:
            poll = 60
        self.v_poll.set(str(poll))
        with self.watcher.lock:
            self.watcher.cfg["bypass_sandbox"] = self.v_bypass.get()
            self.watcher.cfg["minimize_to_tray"] = self.v_tray.get()
            self.watcher.cfg["close_codex_app"] = self.v_close_codex.get()
            for key, var in self.v_timing.items():
                try:
                    self.watcher.cfg[key] = int(var.get())
                except ValueError:
                    pass
                value = core.timing(self.watcher.cfg, key)
                self.watcher.cfg[key] = value
                var.set(str(value))
            changed = self.watcher.cfg.get("poll_seconds") != poll
            self.watcher.cfg["poll_seconds"] = poll
        self._sync_close_codex()
        if changed:
            self.watcher.wake()  # apply the new interval right away
        self.watcher.save()

    # ------------------------------------------------------------------ periodic UI refresh
    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        if int(self.log_text.index("end-1c").split(".")[0]) > 500:
            self.log_text.delete("1.0", "100.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _tick(self) -> None:
        while not self.log_queue.empty():
            self._append_log(self.log_queue.get_nowait())
        cfg = self.watcher.cfg
        paused = cfg.get("paused")
        n = sum(1 for s in cfg["chats"].values() if s.get("enabled"))
        status = ("PAUSED" if paused else "RUNNING") + f"  |  auto-resume chats: {n}"
        errors = [self._named(e) for e in self.watcher.errors()]
        notices = [] if errors else [self._named(n) for n in self.watcher.notices()]
        if errors:
            status += f"  |  ERROR: {errors[0]}" + (f" (+{len(errors) - 1} more)" if len(errors) > 1 else "")
        elif notices:
            status += f"  |  {notices[0]}"
        self.status_var.set(status)
        self.status_lbl.configure(background=C["error"] if errors else C["paused"] if paused or notices else C["ok"])
        self._set_error_icon(bool(errors), errors)
        self.pause_btn.config(text="Resume watcher" if paused else "Pause")
        self.refresh_rows()
        if self.selected:
            self.d_status.config(text=self.watcher.describe(self.selected))
            # the watcher may have turned auto-resume off ("Only once"): keep the panel in sync
            if core.chat_settings(cfg, self.selected)["enabled"] != self.v_enabled.get():
                self.on_select()
        self.after(2000, self._tick)

    # ------------------------------------------------------------------ icons
    def _set_error_icon(self, error: bool, errors=()) -> None:
        """Robot turns red (window, taskbar and tray) while there are errors."""
        title = "Codex Auto-Resume" + (f" - ERROR: {errors[0]}"[:120] if error else "")
        if self.tray is not None and self.tray.title != title:
            self.tray.title = title
        if error == self.icon_error or self.robot_normal is None:
            return
        self.icon_error = error
        src = self.robot_red if error else self.robot_normal
        try:
            if IS_WINDOWS:
                # A real multi-size .ico: Windows shows it edge to edge (Tk's iconphoto adds a margin)
                ico = core.APP_DIR / "icons" / ("taskbar-red.ico" if error else "taskbar.ico")
                ico.parent.mkdir(parents=True, exist_ok=True)
                frames = [icon_frame(taskbar_variant(src), n) for n in (256, 128, 64, 48, 40, 32, 24, 20, 16)]
                frames[0].save(ico, format="ICO", sizes=[f.size for f in frames], append_images=frames[1:])
                self.iconbitmap(default=str(ico))
            else:  # Linux: the window manager picks the best of these sizes
                self._win_icons = [ImageTk.PhotoImage(icon_frame(taskbar_variant(src), n), master=self)
                                   for n in (128, 64, 48, 32, 16)]
                self.iconphoto(True, *self._win_icons)
        except (OSError, tk.TclError):
            pass
        self.header_robot.configure(image=self._header_imgs[error])
        if self.tray is not None:
            self.tray.icon = taskbar_variant(src).resize((64, 64), Image.LANCZOS)

    # ------------------------------------------------------------------ tray / close
    def _make_tray(self) -> None:
        if self.tray is not None or pystray is None:
            return
        src = self.robot_red if self.icon_error else self.robot_normal
        image = taskbar_variant(src).resize((64, 64), Image.LANCZOS) if src is not None else Image.new("RGBA", (64, 64), "#5b6cae")
        menu = pystray.Menu(
            pystray.MenuItem("Open Codex Auto-Resume", lambda *_: self.after(0, self.show_window), default=True),
            pystray.MenuItem(lambda _i: "Resume watcher" if self.watcher.cfg.get("paused") else "Pause",
                             lambda *_: self.after(0, self.toggle_pause)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", lambda *_: self.after(0, self.quit_app)),
        )
        self.tray = pystray.Icon("CodexAutoResume", image, "Codex Auto-Resume", menu)
        self.tray.run_detached()
        errors = [self._named(e) for e in self.watcher.errors()]
        self._set_error_icon(bool(errors), errors)  # hover text shows the current error

    def _remove_tray(self) -> None:
        if self.tray is not None:
            self.tray.stop()
            self.tray = None

    def hide_to_tray(self) -> None:
        if pystray is None:  # tray library missing: fall back to the taskbar
            self.iconify()
            return
        self._make_tray()
        self.withdraw()

    def show_window(self) -> None:
        self._remove_tray()
        self.deiconify()
        self.lift()
        self.focus_force()

    def on_close(self) -> None:
        if self.v_tray.get():
            self.hide_to_tray()
        else:
            self.quit_app()

    def quit_app(self) -> None:
        if self.state() == "withdrawn":
            self.show_window()
        if not messagebox.askyesno("Exit", "Exit Codex Auto-Resume?\n\nChats will no longer be resumed automatically."):
            return
        if self.watcher.running and not messagebox.askyesno(
                "Resumes in progress", "Some resumes are still running: they will finish in the background "
                                       "without being tracked. Exit anyway?"):
            return
        self._remove_tray()
        self.watcher.stop()
        self.watcher.save()
        self.destroy()


def main() -> None:
    set_taskbar_identity()
    if not single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("Codex Auto-Resume", "Codex Auto-Resume is already running (check the taskbar).")
        return
    App(minimized="--minimized" in sys.argv).mainloop()


if __name__ == "__main__":
    main()
