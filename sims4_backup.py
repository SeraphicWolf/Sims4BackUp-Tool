#!/usr/bin/env python3
"""
Sims 4 Save Backup Tool (Windows + macOS)

GUI:   python sims4_backup.py
CLI:   python sims4_backup.py backup [--name "Before the wedding"] [--include-mods] [--keep N]
       python sims4_backup.py list
       python sims4_backup.py restore <backup-file.zip>
       python sims4_backup.py delete <part of a name> [--yes]

Only uses the Python standard library (Python 3.9+).

Your settings live in ~/.sims4_backup_config.json — a plain JSON file, so you can
also hand-edit it:

    {"theme": "dark",        // or "light"
     "backup_dir": "...",    // where backups are kept
     "tutorial_done": true}

Playing the game on a case-sensitive filesystem (Linux) is not supported: the
save folder name has a space in it ("The Sims 4").
"""

import argparse
import base64
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

APP_FOLDER = Path("Electronic Arts") / "The Sims 4"
DEFAULT_KEEP = 20
DEFAULT_LABEL = "saves"          # label used when you don't type a name
SAFETY_LABEL = "pre-restore"     # label for automatic safety copies
STAMP_FMT = "%Y-%m-%d_%H-%M-%S"

BACKUP_RE = re.compile(
    r"^(?P<label>.*?)_{1,2}(?P<stamp>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})(?P<mods>\+mods)?$"
)


# ---------- Locating folders ----------

def documents_folder() -> Path:
    """Find the user's Documents folder (handles OneDrive redirection on Windows)."""
    if platform.system() == "Windows":
        try:
            import ctypes
            from ctypes import wintypes

            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            # CSIDL_PERSONAL = 5 (My Documents), SHGFP_TYPE_CURRENT = 0
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:
                return Path(buf.value)
        except Exception:
            pass
    return Path.home() / "Documents"


def sims_folder() -> Path:
    return documents_folder() / APP_FOLDER


def saves_folder() -> Path:
    return sims_folder() / "saves"


def default_backup_dir() -> Path:
    return Path.home() / "Sims4Backups"


def open_in_file_manager(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    system = platform.system()
    if system == "Windows":
        os.startfile(path)  # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.run(["open", str(path)])
    else:
        subprocess.run(["xdg-open", str(path)])


# ---------- Naming helpers ----------

def clean_label(name: str) -> str:
    """Make a user-typed name safe to use in a file name."""
    name = re.sub(r"[^\w \-]", "_", name.strip())   # letters, digits, _, space, -
    name = re.sub(r"_{2,}", "_", name).strip(" _")
    return name[:50] or DEFAULT_LABEL


def parse_backup(path: Path) -> dict:
    """Pull the display name, date and contents out of a backup file name."""
    m = BACKUP_RE.match(path.stem)
    if m:
        label = m.group("label") or DEFAULT_LABEL
        when = datetime.strptime(m.group("stamp"), STAMP_FMT)
        has_mods = bool(m.group("mods"))
    else:
        label = path.stem
        when = datetime.fromtimestamp(path.stat().st_mtime)
        has_mods = False
    return {
        "path": path,
        "label": label,
        "when": when,
        "mods": has_mods,
        "size": path.stat().st_size,
    }


# ---------- Core operations ----------

def is_sims_running() -> bool:
    """Best-effort check so we don't copy files mid-write."""
    try:
        if platform.system() == "Windows":
            out = subprocess.run(
                ["tasklist"], capture_output=True, text=True, timeout=10
            ).stdout.lower()
            return "ts4_x64.exe" in out or "ts4.exe" in out
        out = subprocess.run(
            ["ps", "-A", "-o", "comm"], capture_output=True, text=True, timeout=10
        ).stdout.lower()
        return "the sims 4" in out
    except Exception:
        return False


def create_backup(backup_dir: Path, include_mods=False, keep=DEFAULT_KEEP, name="") -> Path:
    src = saves_folder()
    if not src.exists():
        raise FileNotFoundError(f"Couldn't find your Sims 4 saves folder at:\n{src}")

    label = clean_label(name) if name.strip() else DEFAULT_LABEL
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime(STAMP_FMT)
    suffix = "+mods" if include_mods else ""
    target = backup_dir / f"{label}__{stamp}{suffix}.zip"

    folders = [("saves", src)]
    if include_mods and (sims_folder() / "Mods").exists():
        folders.append(("Mods", sims_folder() / "Mods"))

    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for arc_root, folder in folders:
            for path in folder.rglob("*"):
                if path.is_file():
                    zf.write(path, Path(arc_root) / path.relative_to(folder))

    if keep:
        prune_old(backup_dir, keep)
    return target


def list_backups(backup_dir: Path):
    """Newest first."""
    if not backup_dir.exists():
        return []
    items = [parse_backup(p) for p in backup_dir.glob("*.zip")]
    return sorted(items, key=lambda b: b["when"], reverse=True)


def prune_old(backup_dir: Path, keep: int):
    """Only auto-delete unnamed backups. Named backups and safety copies are kept."""
    unnamed = [b for b in list_backups(backup_dir) if b["label"] == DEFAULT_LABEL]
    for old in unnamed[keep:]:
        old["path"].unlink(missing_ok=True)


def restore_backup(zip_path: Path, backup_dir: Path):
    """Restore a backup. Your current saves are backed up first, just in case."""
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("That file isn't a valid backup zip.")

    sims = sims_folder()
    sims.mkdir(parents=True, exist_ok=True)

    if saves_folder().exists():
        create_backup(backup_dir, keep=0, name=SAFETY_LABEL)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp).resolve()
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.namelist():  # guard against path traversal
                if not (tmp_path / member).resolve().is_relative_to(tmp_path):
                    raise ValueError("Backup contains unsafe file paths.")
            zf.extractall(tmp_path)

        for folder_name in ("saves", "Mods"):
            extracted = tmp_path / folder_name
            if extracted.exists():
                dest = sims / folder_name
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(extracted, dest)


# ---------- CLI ----------

def run_cli(argv):
    p = argparse.ArgumentParser(description="Sims 4 save backup tool")
    p.add_argument("--backup-dir", type=Path, default=default_backup_dir())
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backup")
    b.add_argument("--name", default="", help="Give this backup a name")
    b.add_argument("--include-mods", action="store_true")
    b.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    sub.add_parser("list")
    r = sub.add_parser("restore")
    r.add_argument("file", type=Path)
    d = sub.add_parser("delete")
    d.add_argument("match", help="Part of a backup's file name")
    d.add_argument("--yes", action="store_true", help="Don't ask for confirmation")

    args = p.parse_args(argv)
    try:
        if args.cmd == "backup":
            if is_sims_running():
                print("Warning: The Sims 4 seems to be running. Close it for the safest backup.")
            print("Created:", create_backup(args.backup_dir, args.include_mods, args.keep, args.name))
        elif args.cmd == "list":
            for b in list_backups(args.backup_dir):
                contents = "saves + mods" if b["mods"] else "saves"
                print(f"{b['label']:<30} {b['when']:%Y-%m-%d %H:%M}  "
                      f"{b['size'] / 1e6:6.1f} MB  {contents}")
        elif args.cmd == "restore":
            if is_sims_running():
                sys.exit("Please close The Sims 4 before restoring.")
            restore_backup(args.file, args.backup_dir)
            print("Restored!")
        elif args.cmd == "delete":
            found = [b for b in list_backups(args.backup_dir)
                     if args.match.lower() in b["path"].name.lower()]
            if not found:
                sys.exit(f"No backup matches {args.match!r}")
            for b in found:
                print("Matched:", b["path"].name)
            if not args.yes:
                if input(f"Delete {len(found)} backup(s) permanently? [y/N] ").strip().lower()                         not in ("y", "yes"):
                    sys.exit("Cancelled.")
            for b in found:
                b["path"].unlink(missing_ok=True)
                print("Deleted:", b["path"].name)
    except Exception as e:
        sys.exit(f"Error: {e}")


# ---------- GUI ----------

def _config_path() -> Path:
    """Where the settings file lives.

    A "." file in the home folder is fine on macOS and Linux, but Windows never
    shows dot-files, so it would be invisible and impossible to hand-edit there.
    Use the AppData folder instead (a hidden folder, but an editable one).
    """
    if platform.system() == "Windows":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / "Sims4Backup" / "config.json"
    return Path.home() / ".sims4_backup_config.json"


CONFIG_PATH = _config_path()

# ---------- Colour helpers ----------

def hex_to_rgb(h: str):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def rgb_to_hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


PALETTES = {
    "light": dict(
        bg="#F4F6FB", card="#FFFFFF", text="#1F2937", muted="#6B7280",
        border="#E3E7EE", shadow="#DCE1EC",
        grad_top="#FCFDFF", grad_bottom="#EBF0F9", footer_bg="#EBF0F9",
        accent="#2FA36B", accent_dark="#258658", danger="#D64545", danger_bg="#FBE9E9",
        danger_hover="#F6D5D5", soft="#EEF1F6", soft_hover="#E1E6EE", header="#1F2A44",
        header_muted="#AAB4CC", select="#DDF3E8", odd="#FAFBFD", ok="#6EE7A8", bad="#FCA5A5",
        tile="#FFFFFF",
    ),
    "dark": dict(
        bg="#0E1421", card="#182033", text="#E5E9F2", muted="#8B95AB",
        border="#263049", shadow="#070B14",
        grad_top="#182036", grad_bottom="#0A0F1A", footer_bg="#0A0F1A",
        accent="#34C27F", accent_dark="#2AA06A", danger="#F27C7C", danger_bg="#3A2530",
        danger_hover="#4A2D3A", soft="#243049", soft_hover="#2E3D5C", header="#0B101B",
        header_muted="#7C879F", select="#1F3B31", odd="#1B2438", ok="#6EE7A8", bad="#FCA5A5",
        tile="#182033",
    ),
}


def load_config() -> dict:
    import json
    try:
        return json.loads(CONFIG_PATH.read_text())
    except Exception:
        return {}


def save_config(cfg: dict):
    import json
    tmp = CONFIG_PATH.with_suffix(".tmp")
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(cfg, indent=2))
        os.replace(tmp, CONFIG_PATH)       # atomic: never leaves a half file
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def human_size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB"


def time_ago(dt: datetime) -> str:
    s = int((datetime.now() - dt).total_seconds())
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        h = s // 3600
        return f"{h} hour{'s' if h != 1 else ''} ago"
    d = s // 86400
    return f"{d} day{'s' if d != 1 else ''} ago"


# ---------- Drawing helpers ----------

def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _png_rgb(raw, w, h, level=6):
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += _png_chunk(b"IDAT", zlib.compress(bytes(raw), level))
    png += _png_chunk(b"IEND", b"")
    return png


def backdrop_png(width, height, palette) -> bytes:
    """Paint the backdrop gradient as a PNG (stdlib only).

    Every pixel is computed here rather than drawing a small image and
    letting Tk blow it up: Tk's zoom is nearest-neighbour, so an upscaled
    image leaves visible blocky steps in the gradient.
    """
    w = max(4, int(width))
    h = max(4, int(height))
    top = hex_to_rgb(palette["grad_top"])
    bot = hex_to_rgb(palette["grad_bottom"])

    raw = bytearray()
    for y in range(h):
        raw.append(0)                       # PNG filter type 0 (None)
        t = y / (h - 1)
        t = t * t * (3 - 2 * t)             # smoothstep: no gradient banding
        r = int(top[0] + (bot[0] - top[0]) * t + 0.5)
        g = int(top[1] + (bot[1] - top[1]) * t + 0.5)
        b = int(top[2] + (bot[2] - top[2]) * t + 0.5)
        raw += bytes((r, g, b)) * w
    return _png_rgb(raw, w, h)


def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter import font as tkfont

    # Show the app first so this message can't pop up behind an empty desktop.
    # Sims saved on another drive (C: install, D: Documents) are the usual cause.
    if not saves_folder().is_dir():
        _pre = tk.Tk()
        _pre.withdraw()
        messagebox.showwarning(
            "Sims 4 save folder not found",
            f"Couldn't find:\n{saves_folder()}\n\n"
            "If the game isn't installed yet you can ignore this.\n"
            "If you installed it somewhere unusual, use Change in the footer "
            "to point the app at it.",
            parent=_pre,
        )
        _pre.destroy()

    # ---- High-DPI awareness: crisp text on Retina/HiDPI screens ----
    if platform.system() == "Windows":
        try:
            import ctypes
            try:                                         # Win 8.1+
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except (AttributeError, OSError):           # Older Windows
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    cfg = load_config()
    theme = cfg.get("theme", "light") if cfg.get("theme") in PALETTES else "light"
    THEME_ORDER = ("light", "dark")
    THEME_LABELS = {"light": "☀  Light", "dark": "☾  Dark"}

    root = tk.Tk()
    root.title("Sims 4 Save Backup")
    root.geometry("820x760")
    root.minsize(740, 640)

    def _sync_macos_titlebar():
        # Match the macOS window chrome to the in-app theme so it doesn't
        # look out of place. No-op on Windows / Linux.
        if platform.system() != "Darwin":
            return
        try:
            root.tk.call("tk::mac::style", "theme",
                         "Dark" if theme == "dark" else "Light")
        except tk.TclError:
            pass

    _sync_macos_titlebar()

    def pick_ui_font() -> str:
        """Pick the most native-looking UI font available on this OS."""
        candidates = {
            "Windows": ("Segoe UI Variable", "Segoe UI", "Calibri"),
            "Darwin":  ("SF Pro Text", "SF Pro Display",
                        "Helvetica Neue", "Helvetica"),
            "Linux":   ("Inter", "Ubuntu", "Cantarell", "DejaVu Sans"),
        }.get(platform.system(), ())
        available = set(tkfont.families())
        for name in candidates:
            if name in available:
                return name
        return "TkDefaultFont"

    base = pick_ui_font()
    f_body, f_small = (base, 11), (base, 10)
    f_bold, f_title = (base, 11, "bold"), (base, 22, "bold")
    f_card, f_stat = (base, 13, "bold"), (base, 18, "bold")

    # Shared ttk.Style so set_status() can drive Status.TLabel animations.
    s = ttk.Style()
    s.theme_use("clam")

    # ----- Backdrop: the painted gradient the whole app sits on -----
    class Backdrop(tk.Canvas):
        """A canvas that paints the background gradient. The panels are
        packed into it, so the gradient shows around them and runs down
        to meet the footer band without a seam."""

        def __init__(self, parent, **kw):
            super().__init__(parent, highlightthickness=0, bd=0,
                             bg=PALETTES[theme]["grad_top"], **kw)
            self._art = None          # the backdrop image (must be kept alive)
            self._size = (0, 0)
            self._resize_id = None
            self.bind("<Configure>", self._on_resize)

        def _alive(self):
            """False once the canvas has been destroyed by a rebuild."""
            try:
                return bool(self.winfo_exists())
            except tk.TclError:
                return False

        def _on_resize(self, _e=None):
            w, h = self.winfo_width(), self.winfo_height()
            if w < 4 or h < 4 or (w, h) == self._size:
                return
            self._size = (w, h)
            # Wait for the resize to settle before repainting, otherwise
            # every mouse-drag pixel starts a fresh render.
            try:
                if self._resize_id is not None:
                    root.after_cancel(self._resize_id)
            except Exception:
                pass
            try:
                self._resize_id = root.after(120, self.render)
            except tk.TclError:
                pass

        def render(self):
            if not self._alive():
                return
            w, h = self._size
            if w < 4 or h < 4:
                return
            try:
                self.delete("all")
                data = backdrop_png(w, h, PALETTES[theme])
                self._art = tk.PhotoImage(
                    master=self,
                    data=base64.b64encode(data).decode("ascii"))
                self.create_image(0, 0, image=self._art, anchor="nw")
            except tk.TclError:
                pass

    # ----- RoundedButton: a soft, rounded replacement for ttk.Button -----
    live_buttons = []          # so we can repaint them after a theme change

    class RoundedButton(tk.Canvas):
        def __init__(self, parent, text, command=None,
                     style="Accent", radius=10, font=None,
                     pad_x=None, pad_y=None, surface="card", **kw):
            # NOTE: we deliberately avoid the names _w and _h — tkinter's
            # Widget base class already uses them for the widget's Tk path
            # and the master interpreter, so clobbering them breaks Tk.
            P = PALETTES[theme]
            surface_color = P["card"] if surface == "card" else P["bg"]
            self.command = command
            self._text = text
            self.style_name = style
            self._surface = surface
            self.radius = max(0, radius)
            self._font = font or f_bold
            self.pad_x = pad_x if pad_x is not None else (20 if style == "Accent" else 16)
            self.pad_y = pad_y if pad_y is not None else (11 if style == "Accent" else 10)
            self._hover = False
            self._pressed = False

            self._compute_size()
            # Pass width/height into Tk at creation time so we don't have to
            # call configure() in __init__ — that's brittle on newer tkinter
            # builds where the widget isn't fully registered with Tcl yet.
            super().__init__(parent, highlightthickness=0, bd=0,
                             bg=surface_color, cursor="hand2",
                             width=self._width, height=self._height, **kw)
            self._draw()

            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._on_release)
            self.bind("<space>", lambda _e: self._invoke())
            self.bind("<Return>", lambda _e: self._invoke())

        def _compute_size(self):
            font_obj = tkfont.Font(font=self._font)
            self._width = int(font_obj.measure(self._text)) + self.pad_x * 2
            self._height = int(font_obj.metrics("linespace")) + self.pad_y * 2

        def _colors(self):
            P = PALETTES[theme]
            if self.style_name == "Accent":
                normal, hot, fg = P["accent"], P["accent_dark"], "white"
            elif self.style_name == "Soft":
                normal, hot, fg = P["soft"], P["soft_hover"], P["text"]
            elif self.style_name == "Danger":
                normal, hot, fg = P["danger_bg"], P["danger_hover"], P["danger"]
            else:
                normal, hot, fg = P["card"], P["soft"], P["text"]
            if self._pressed or self._hover:
                return hot, fg
            return normal, fg

        def _draw(self):
            # A widget can be destroyed between an event being queued and it
            # being delivered (e.g. a theme rebuild). Drawing into a dead
            # widget raises TclError, so just bail out quietly.
            try:
                self.delete("all")
                bg, fg = self._colors()
                w, h, r = self._width, self._height, self.radius
                if r <= 0 or r * 2 >= w or r * 2 >= h:
                    # No room for rounding — fall back to a regular rectangle.
                    self.create_rectangle(0, 0, w, h, fill=bg, outline="")
                else:
                    # Body (two rectangles that overlap on the corners)
                    self.create_rectangle(r, 0, w - r, h, fill=bg, outline="")
                    self.create_rectangle(0, r, w, h - r, fill=bg, outline="")
                    # Quarter-circle corners
                    self.create_arc(0, 0, 2 * r, 2 * r, start=90, extent=90,
                                    fill=bg, outline="", style=tk.PIESLICE)
                    self.create_arc(w - 2 * r, 0, w, 2 * r, start=0, extent=90,
                                    fill=bg, outline="", style=tk.PIESLICE)
                    self.create_arc(0, h - 2 * r, 2 * r, h, start=180, extent=90,
                                    fill=bg, outline="", style=tk.PIESLICE)
                    self.create_arc(w - 2 * r, h - 2 * r, w, h, start=270, extent=90,
                                    fill=bg, outline="", style=tk.PIESLICE)
                self.create_text(w / 2, h / 2, text=self._text, fill=fg,
                                 font=self._font, anchor="center")
            except tk.TclError:
                pass

        def repaint(self):
            """Re-render with the current theme colours."""
            try:
                self.configure(bg=PALETTES[theme]["card"]
                               if self._surface == "card" else PALETTES[theme]["bg"])
            except tk.TclError:
                pass
            self._draw()

        def _on_enter(self, _e):
            self._hover = True
            self._draw()

        def _on_leave(self, _e):
            self._hover = False
            self._pressed = False
            self._draw()

        def _on_press(self, _e):
            self._pressed = True
            self._draw()

        def _on_release(self, e):
            was_pressed = self._pressed
            self._pressed = False
            inside = 0 <= e.x < self._width and 0 <= e.y < self._height
            self._hover = inside
            self._draw()
            if was_pressed and inside and self.command:
                self.command()

        def _invoke(self):
            if self.command:
                self.command()

        def set_text(self, text):
            self._text = text
            self._compute_size()
            try:
                self.configure(width=self._width, height=self._height)
            except tk.TclError:
                pass  # Configure can fail right after creation on newer tkinter
            self._draw()

    def RB(parent, text, command=None, style="Accent", **kw):
        """Tiny helper so call sites read like ttk.Button."""
        btn = RoundedButton(parent, text, command=command, style=style, **kw)
        live_buttons.append(btn)
        return btn

    backup_dir = tk.StringVar(value=cfg.get("backup_dir", str(default_backup_dir())))
    include_mods = tk.BooleanVar(value=False)
    status = tk.StringVar(value="")
    stat_count, stat_size, stat_last = tk.StringVar(), tk.StringVar(), tk.StringVar()
    ui = {"items": {}}
    after_id = {"id": None}
    fade_after = {"id": None}        # tracks the running color-fade animation
    PLACEHOLDER = "Backup name (optional)"

    # ----- styling -----
    def apply_theme():
        P = PALETTES[theme]
        root.configure(bg=P["bg"])
        s.configure("TFrame", background=P["bg"])
        s.configure("Footer.TFrame", background=P["footer_bg"])
        s.configure("Card.TFrame", background=P["card"])
        s.configure("TLabel", background=P["bg"], foreground=P["text"], font=f_body)
        s.configure("Card.TLabel", background=P["card"], foreground=P["text"], font=f_body)
        s.configure("Muted.TLabel", background=P["card"], foreground=P["muted"], font=f_small)
        s.configure("CardTitle.TLabel", background=P["card"], foreground=P["text"], font=f_card)
        s.configure("Status.TLabel", background=P["footer_bg"], foreground=P["accent"], font=f_bold)
        s.configure("Footer.TLabel", background=P["footer_bg"], foreground=P["muted"], font=f_small)
        s.configure("TCheckbutton", background=P["card"], foreground=P["text"], font=f_body)
        s.map("TCheckbutton", background=[("active", P["card"])],
              indicatorcolor=[("selected", P["accent"]), ("!selected", P["soft"])])
        s.configure("TEntry", fieldbackground=P["soft"], foreground=P["text"],
                    insertcolor=P["text"], bordercolor=P["border"], lightcolor=P["border"],
                    darkcolor=P["border"], padding=9)
        s.map("TEntry", bordercolor=[("focus", P["accent"])], lightcolor=[("focus", P["accent"])],
              darkcolor=[("focus", P["accent"])])
        s.configure("Treeview", background=P["card"], fieldbackground=P["card"],
                    foreground=P["text"], font=f_body, rowheight=36, borderwidth=0)
        s.configure("Treeview.Heading", background=P["card"], foreground=P["muted"],
                    font=f_small, padding=(8, 8), borderwidth=0, relief="flat")
        s.map("Treeview", background=[("selected", P["select"])],
              foreground=[("selected", P["text"])])
        s.map("Treeview.Heading", background=[("active", P["soft"])])
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        for orient in ("Vertical", "Horizontal"):
            s.configure(f"{orient}.TScrollbar",
                        background=P["border"], troughcolor=P["card"],
                        bordercolor=P["card"],
                        lightcolor=P["border"], darkcolor=P["border"],
                        arrowcolor=P["muted"], gripcount=0)

    # ----- actions -----
    def _hex_to_rgb(hex_color):
        h = hex_color.lstrip("#")
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

    def _rgb_to_hex(rgb):
        return "#{:02x}{:02x}{:02x}".format(
            max(0, min(255, int(rgb[0]))),
            max(0, min(255, int(rgb[1]))),
            max(0, min(255, int(rgb[2]))),
        )

    def _cancel_fade():
        if fade_after["id"]:
            try:
                root.after_cancel(fade_after["id"])
            except Exception:
                pass
            fade_after["id"] = None

    def _fade_status_to(target_hex, on_done=None, steps=10, interval=22):
        """Smoothly tween Status.TLabel's foreground to target_hex."""
        _cancel_fade()
        P = PALETTES[theme]
        cur = s.lookup("Status.TLabel", "foreground") or P["muted"]
        try:
            cur_rgb = _hex_to_rgb(cur)
        except Exception:
            cur_rgb = _hex_to_rgb(P["muted"])
        tgt_rgb = _hex_to_rgb(target_hex)

        def step(i=0):
            if i > steps:
                fade_after["id"] = None
                if on_done:
                    on_done()
                return
            t = i / steps
            c = (
                cur_rgb[0] + (tgt_rgb[0] - cur_rgb[0]) * t,
                cur_rgb[1] + (tgt_rgb[1] - cur_rgb[1]) * t,
                cur_rgb[2] + (tgt_rgb[2] - cur_rgb[2]) * t,
            )
            s.configure("Status.TLabel", foreground=_rgb_to_hex(c))
            fade_after["id"] = root.after(interval, step, i + 1)

        fade_after["id"] = root.after(0, step)

    def set_status(msg, clear_after=7000):
        """Show msg in the status bar with a soft fade-in (and fade-out after clear_after)."""
        P = PALETTES[theme]

        # Cancel any in-flight timers / animations
        if after_id["id"]:
            try:
                root.after_cancel(after_id["id"])
            except Exception:
                pass
            after_id["id"] = None
        _cancel_fade()

        if not msg:
            # Fade out, then clear
            _fade_status_to(
                P["muted"],
                on_done=lambda: (
                    status.set(""),
                    s.configure("Status.TLabel", foreground=P["muted"]),
                ),
            )
            return

        # Set text immediately and fade in from muted → accent
        status.set(msg)
        s.configure("Status.TLabel", foreground=P["muted"])
        _fade_status_to(P["accent"])

        if clear_after:
            after_id["id"] = root.after(
                clear_after,
                lambda: _fade_status_to(
                    P["muted"], on_done=lambda: status.set(""),
                ),
            )

    def bdir() -> Path:
        return Path(backup_dir.get())

    # Deleting a backup moves it into a Trash folder instead of unlinking it, so a
    # mis-click can be undone. The Trash is emptied on the next launch, which is how
    # long the Undo link in the footer lasts.
    undo_state = {"files": []}

    def _trash_dir() -> Path:
        return bdir() / ".deleted"

    def _unique_path(folder: Path, name: str) -> Path:
        stem, ext = Path(name).stem, Path(name).suffix
        target, n = folder / name, 1
        while target.exists():
            target = folder / f"{stem} ({n}){ext}"
            n += 1
        return target

    def empty_trash():
        try:
            for p in _trash_dir().glob("*.zip"):
                p.unlink(missing_ok=True)
        except OSError:
            pass

    def sync_undo_link():
        lbl = ui.get("undo_link")
        if lbl is None:
            return
        n = len(undo_state["files"])
        try:
            lbl.configure(text=f"↶  Undo delete ({n})" if n else "")
        except tk.TclError:
            pass

    def refresh():
        tree, items = ui["tree"], ui["items"]
        items.clear()
        tree.delete(*tree.get_children())
        backups = list_backups(bdir())
        for i, b in enumerate(backups):
            label = b["label"]
            if label == DEFAULT_LABEL:
                label = "Unnamed backup"
            elif label == SAFETY_LABEL:
                label = "Safety copy (before a restore)"
            iid = tree.insert(
                "", "end",
                values=(label, f"{b['when']:%b %d, %Y  %I:%M %p}",
                        "Saves + Mods" if b["mods"] else "Saves", human_size(b["size"])),
                tags=("odd",) if i % 2 else (),
            )
            items[iid] = b["path"]
        tree.tag_configure("odd", background=PALETTES[theme]["odd"])
        if backups:
            ui["empty"].place_forget()
        else:
            ui["empty"].place(relx=0.5, rely=0.4, anchor="center")
        stat_count.set(str(len(backups)))
        stat_size.set(human_size(sum(b["size"] for b in backups)) if backups else "0 MB")
        stat_last.set(time_ago(backups[0]["when"]) if backups else "never")

    def selected_path():
        sel = ui["tree"].selection()
        return ui["items"].get(sel[0]) if sel else None

    def do_backup():
        if is_sims_running() and not messagebox.askyesno(
            "The Sims 4 is running",
            "The game seems to be open. Backing up now could capture a half-written save.\n\n"
            "Back up anyway?",
        ):
            return
        entry = ui["name_entry"]
        name = entry.get()
        if name == PLACEHOLDER:
            name = ""
        try:
            set_status("Backing up… please wait", clear_after=0)
            out = create_backup(bdir(), include_mods.get(), name=name)
            entry.delete(0, "end")
            ui["focus_out"](None)
            refresh()
            set_status(f"✓ Backup saved: {out.name}")
        except Exception as e:
            set_status("")
            messagebox.showerror("Something went wrong", str(e))

    def do_restore(zp: Path = None):
        if not isinstance(zp, Path):
            zp = selected_path()
        if not zp:
            messagebox.showinfo("Pick a backup", "Select a backup from the list first, "
                                                 "or use “Restore from file…”.")
            return
        if is_sims_running():
            messagebox.showwarning("Close the game first",
                                   "Please close The Sims 4 before restoring a backup.")
            return
        try:
            with zipfile.ZipFile(zp) as zf:
                has_mods = any(n.startswith("Mods/") for n in zf.namelist())
        except Exception:
            messagebox.showerror("Not a backup", "That file couldn't be read as a backup zip.")
            return
        contents = "saves and your Mods folder" if has_mods else "saves"
        if messagebox.askyesno(
            "Restore this backup?",
            f"This will replace your current {contents} with:\n\n{zp.name}\n\n"
            "Your current saves will be backed up first as a safety copy.",
        ):
            try:
                set_status("Restoring… please wait", clear_after=0)
                restore_backup(zp, bdir())
                refresh()
                set_status("✓ Restore complete. You can open The Sims 4 now.", clear_after=12000)
            except Exception as e:
                set_status("")
                messagebox.showerror("Something went wrong", str(e))

    def do_restore_from_file():
        f = filedialog.askopenfilename(title="Choose a backup to restore",
                                       filetypes=[("Backup zip", "*.zip"), ("All files", "*.*")])
        if f:
            do_restore(Path(f))

    def do_delete():
        tree, items = ui["tree"], ui["items"]
        picked = [iid for iid in tree.selection() if iid in items]
        if not picked:
            messagebox.showinfo("Nothing selected",
                                "Pick a backup in the list first.\n\n"
                                "Hold Ctrl (Command on a Mac) or Shift to choose several.")
            return

        lines, total = [], 0
        for iid in picked:
            vals = tree.item(iid, "values")
            name = vals[0] if vals else items[iid].name
            when = vals[1] if len(vals) > 1 else ""
            size = vals[3] if len(vals) > 3 else ""
            lines.append(f"  •  {name} — {when} ({size})")
            try:
                total += items[iid].stat().st_size
            except OSError:
                pass
        shown = "\n".join(lines[:6])
        if len(lines) > 6:
            shown += f"\n  …and {len(lines) - 6} more"
        plural = "s" if len(picked) > 1 else ""
        if not messagebox.askyesno(
            f"Delete {len(picked)} backup{plural}?",
            f"{'These backups' if plural else 'This backup'} will be moved to the Trash "
            f"folder ({human_size(total)}):\n\n{shown}\n\n"
            "Nothing is lost straight away — Undo appears in the footer until you close the app.",
        ):
            return

        try:
            _trash_dir().mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Couldn't delete", f"The Trash folder couldn't be created:\n{e}")
            return

        trashed, failed = [], []
        for iid in picked:
            zp = items[iid]
            try:
                dest = _unique_path(_trash_dir(), f"{datetime.now():%Y%m%d%H%M%S%f}__{zp.name}")
                zp.replace(dest)                  # same volume, so this is atomic
                trashed.append((dest, zp))
            except OSError as e:
                failed.append(f"{zp.name}: {e.strerror or e}")
        undo_state["files"].extend(trashed)
        refresh()
        sync_undo_link()
        if trashed:
            set_status(f"✓ Deleted {len(trashed)} backup{'s' if len(trashed) > 1 else ''}.",
                       clear_after=0)
        if failed:
            messagebox.showerror("Some backups couldn't be deleted",
                                 "They may be open in another program.\n\n" + "\n".join(failed))

    def undo_delete():
        still, restored = [], 0
        for dest, orig in undo_state["files"]:
            try:
                dest.replace(_unique_path(orig.parent, orig.name))
                restored += 1
            except OSError:
                still.append((dest, orig))
        undo_state["files"] = still
        refresh()
        sync_undo_link()
        if restored:
            set_status(f"✓ Restored {restored} backup{'s' if restored > 1 else ''}.")
        if still:
            messagebox.showerror("Couldn't undo everything",
                                 f"{len(still)} backup(s) are still in the Trash folder.")

    def change_folder():
        d = filedialog.askdirectory(initialdir=backup_dir.get())
        if d:
            backup_dir.set(d)
            cfg["backup_dir"] = d
            save_config(cfg)
            refresh()

    def toggle_theme():
        nonlocal theme
        theme = THEME_ORDER[(THEME_ORDER.index(theme) + 1) % len(THEME_ORDER)]
        cfg["theme"] = theme
        save_config(cfg)
        _sync_macos_titlebar()
        build()
        # Buttons that live outside the rebuilt layout (e.g. the tutorial)
        # need repainting to pick up the new colours. Drop any that the
        # rebuild destroyed.
        alive = []
        for b in live_buttons:
            try:
                if b.winfo_exists():
                    b.repaint()
                    alive.append(b)
            except tk.TclError:
                pass
        live_buttons[:] = alive

    # ----- first-run tutorial -----
    TUTORIAL_STEPS = [
        ("👋", "Welcome!",
         "This little tool keeps your Sims, families and worlds safe by making backups of "
         "your Sims 4 saves.\n\nThis quick tour takes about 30 seconds."),
        ("💾", "Make a backup",
         "Type a name like “Before the wedding” (optional), tick “Include Mods folder too” "
         "if you want your mods saved as well, then press Back up now.\n\n"
         "Backups are zip files kept in the folder shown at the bottom of the window."),
        ("↺", "Restore a backup",
         "Pick a backup in the list and press Restore selected, or just double-click it.\n\n"
         "Have a backup zip from somewhere else, like a USB stick? Use Restore from file…\n\n"
         "Tip: close The Sims 4 before restoring.\n\n"
         "To tidy up, select backups (Ctrl-click or Shift-click for several) and press Delete — "
         "they go to a Trash you can undo until you close the app."),
        ("🛡", "You're protected",
         "Every restore first saves your current progress as a “Safety copy”, so you can "
         "always undo it.\n\n"
         "Named backups are never deleted automatically. Unnamed ones keep the latest 20.\n\n"
         "You can replay this tour anytime with “? Help” at the top."),
    ]

    def show_tutorial():
        P = PALETTES[theme]
        win = tk.Toplevel(root)
        win.withdraw()                      # stay hidden until sized and positioned
        win.title("Welcome to Sims 4 Save Backup")
        win.configure(bg=P["card"])
        win.transient(root)
        w = 520                             # minimum width; also used for text wrapping

        step = {"i": 0}

        icon_lbl = tk.Label(win, bg=P["card"], fg=P["accent"], font=(base, 44))
        icon_lbl.pack(pady=(28, 4))
        title_lbl = tk.Label(win, bg=P["card"], fg=P["text"], font=(base, 18, "bold"))
        title_lbl.pack()
        text_lbl = tk.Label(win, bg=P["card"], fg=P["muted"], font=f_body,
                            wraplength=w - 80, justify="center")
        text_lbl.pack(padx=40, pady=(12, 0), expand=True)
        dots_lbl = tk.Label(win, bg=P["card"], font=(base, 14))
        dots_lbl.pack(pady=(0, 10))

        bar = tk.Frame(win, bg=P["card"])
        bar.pack(fill="x", padx=24, pady=(0, 22))
        skip_lbl = tk.Label(bar, text="Skip tour", bg=P["card"], fg=P["muted"],
                            font=f_small, cursor="hand2")
        skip_lbl.pack(side="left")
        next_btn = RB(bar, "Next", style="Accent")
        next_btn.pack(side="right")
        back_btn = RB(bar, "Back", style="Soft")
        back_btn.pack(side="right", padx=8)

        def finish(_e=None):
            cfg["tutorial_done"] = True
            save_config(cfg)
            win.grab_release()
            win.destroy()

        def render():
            i = step["i"]
            icon, title, text = TUTORIAL_STEPS[i]
            icon_lbl.configure(text=icon)
            title_lbl.configure(text=title)
            text_lbl.configure(text=text)
            dots_lbl.configure(
                text="  ".join("●" if n == i else "○" for n in range(len(TUTORIAL_STEPS))),
                fg=P["accent"])
            last = i == len(TUTORIAL_STEPS) - 1
            next_btn.set_text("Get started" if last else "Next")
            back_btn.pack_forget()
            if i > 0:
                back_btn.pack(side="right", padx=8)
            skip_lbl.configure(text="" if last else "Skip tour")

        def go_next():
            if step["i"] >= len(TUTORIAL_STEPS) - 1:
                finish()
            else:
                step["i"] += 1
                render()

        def go_back():
            if step["i"] > 0:
                step["i"] -= 1
                render()

        next_btn.command = go_next
        back_btn.command = go_back
        skip_lbl.bind("<Button-1>", finish)
        win.protocol("WM_DELETE_WINDOW", finish)
        win.bind("<Return>", lambda _e: go_next())
        win.bind("<Right>", lambda _e: go_next())
        win.bind("<Left>", lambda _e: go_back())
        # Measure every step so the window is tall enough for the longest one
        # and doesn't jump in size when you click Next.
        win_w, win_h = w, 460
        for n in range(len(TUTORIAL_STEPS)):
            step["i"] = n
            render()
            win.update_idletasks()
            win_w = max(win_w, win.winfo_reqwidth())
            win_h = max(win_h, win.winfo_reqheight())
        step["i"] = 0
        render()

        # Center over the app window; fall back to the screen center if the
        # app window's position isn't known yet.
        root.update_idletasks()
        if root.winfo_width() > 100:
            x = root.winfo_rootx() + (root.winfo_width() - win_w) // 2
            y = root.winfo_rooty() + (root.winfo_height() - win_h) // 2
        else:
            x = (win.winfo_screenwidth() - win_w) // 2
            y = (win.winfo_screenheight() - win_h) // 2
        x, y = max(x, 0), max(y, 0)

        win.geometry(f"{win_w}x{win_h}+{x}+{y}")
        win.resizable(False, False)
        win.deiconify()
        win.update_idletasks()
        win.lift()
        win.focus_force()
        try:
            win.grab_set()
        except tk.TclError:
            pass

    # ----- layout -----
    def link(parent, text, command, bg, fg):
        lbl = tk.Label(parent, text=text, bg=bg, fg=fg, font=f_small, cursor="hand2")
        lbl.bind("<Button-1>", lambda _e: command())
        return lbl

    def make_card(parent, **pack_kw):
        P = PALETTES[theme]
        # The wrapper holds a soft bottom+right drop shadow and the card itself.
        wrapper = tk.Frame(parent, bg=P["bg"])
        wrapper.pack(**pack_kw)
        # Subtle drop shadow (2px on the bottom and right)
        tk.Frame(wrapper, bg=P["shadow"], height=2).pack(side="bottom", fill="x")
        tk.Frame(wrapper, bg=P["shadow"], width=2).pack(side="right", fill="y")
        outer = tk.Frame(wrapper, bg=P["border"])
        outer.pack(side="left", fill="both", expand=True)
        inner = ttk.Frame(outer, style="Card.TFrame", padding=18)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return inner

    def build():
        P = PALETTES[theme]
        typed = ""
        if "name_entry" in ui:
            try:
                typed = ui["name_entry"].get()
            except tk.TclError:
                typed = ""
        # Cancel any in-flight timers / animations so they don't outlive the rebuild
        if after_id["id"]:
            try: root.after_cancel(after_id["id"])
            except Exception: pass
            after_id["id"] = None
        _cancel_fade()
        for w in root.winfo_children():
            # Leave pop-ups (like the tutorial) alone — they aren't part of
            # the main layout and shouldn't be nuked by a theme rebuild.
            if isinstance(w, tk.Toplevel):
                continue
            w.destroy()
        apply_theme()

        # Header
        header = tk.Frame(root, bg=P["header"])
        header.pack(fill="x")
        top = tk.Frame(header, bg=P["header"])
        top.pack(fill="x", padx=24, pady=(18, 0))
        tk.Label(top, text="Sims 4 Save Backup", bg=P["header"], fg="white",
                 font=f_title).pack(side="left")
        nxt = THEME_ORDER[(THEME_ORDER.index(theme) + 1) % len(THEME_ORDER)]
        toggle = tk.Label(top, text=THEME_LABELS[nxt],
                          bg=P["header"], fg=P["header_muted"], font=f_small, cursor="hand2")
        toggle.bind("<Button-1>", lambda _e: toggle_theme())
        toggle.pack(side="right")
        help_lbl = tk.Label(top, text="?  Help", bg=P["header"], fg=P["header_muted"],
                            font=f_small, cursor="hand2")
        help_lbl.bind("<Button-1>", lambda _e: show_tutorial())
        help_lbl.pack(side="right", padx=(0, 18))
        found = saves_folder().exists()
        tk.Label(header, text="● Saves folder found" if found else "● Saves folder NOT found",
                 bg=P["header"], fg=P["ok"] if found else P["bad"],
                 font=f_bold).pack(anchor="w", padx=24, pady=(2, 0))
        tk.Label(header, text=str(saves_folder()), bg=P["header"], fg=P["header_muted"],
                 font=f_small).pack(anchor="w", padx=24, pady=(0, 16))

        # Footer is packed to the bottom BEFORE the body. The body expands to
        # fill the window, so if it were packed first it would swallow the
        # whole cavity and clip the footer out of existence.
        fbg = P["footer_bg"]
        footer = ttk.Frame(root, padding=(24, 6, 24, 12), style="Footer.TFrame")
        footer.pack(side="bottom", fill="x")
        # Packed first on the left so a long folder path can never squeeze it out.
        ui["undo_link"] = link(footer, "", undo_delete, fbg, P["accent"])
        ui["undo_link"].pack(side="left", padx=(0, 16))
        ttk.Label(footer, textvariable=status, style="Status.TLabel").pack(side="left")
        link(footer, "Change", change_folder, fbg, P["accent"]).pack(side="right")
        tk.Label(footer, text="  ·  ", bg=fbg, fg=P["muted"], font=f_small).pack(side="right")
        link(footer, "Open", lambda: open_in_file_manager(bdir()),
             fbg, P["accent"]).pack(side="right")
        ttk.Label(footer, textvariable=backup_dir, style="Footer.TLabel").pack(side="right",
                                                                                padx=(0, 6))
        sync_undo_link()

        # The body paints the backdrop; the panels sit on top of it.
        body = Backdrop(root)
        body.pack(fill="both", expand=True)
        PAD_X, PAD_TOP, PAD_BOT = 20, 16, 4

        # Stats strip
        stats = ttk.Frame(body)
        stats.pack(fill="x", padx=PAD_X, pady=(PAD_TOP, 14))
        for i, (var, caption) in enumerate(
            ((stat_count, "Backups"), (stat_size, "Space used"), (stat_last, "Last backup"))
        ):
            outer = tk.Frame(stats, bg=P["border"])
            outer.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 10, 0))
            tile = tk.Frame(outer, bg=P["tile"])
            tile.pack(fill="both", expand=True, padx=1, pady=1)
            tk.Label(tile, textvariable=var, bg=P["tile"], fg=P["text"],
                     font=f_stat).pack(anchor="w", padx=16, pady=(10, 0))
            tk.Label(tile, text=caption, bg=P["tile"], fg=P["muted"],
                     font=f_small).pack(anchor="w", padx=16, pady=(0, 10))
            stats.columnconfigure(i, weight=1, uniform="stat")

        # Card 1: create
        c1 = make_card(body, fill="x", padx=PAD_X, pady=(0, 14))
        ttk.Label(c1, text="1.  Create a backup", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(c1, text="Give it a name so it's easy to find later, "
                           "like “Before the wedding”.",
                  style="Muted.TLabel").pack(anchor="w", pady=(2, 10))
        entry = ttk.Entry(c1, font=f_body)
        entry.pack(fill="x")
        if typed and typed != PLACEHOLDER:
            entry.insert(0, typed)
        else:
            entry.insert(0, PLACEHOLDER)
            entry.configure(foreground=P["muted"])

        def focus_in(_):
            if entry.get() == PLACEHOLDER:
                entry.delete(0, "end")
                entry.configure(foreground=P["text"])

        def focus_out(_):
            if not entry.get().strip():
                entry.delete(0, "end")
                entry.insert(0, PLACEHOLDER)
                entry.configure(foreground=P["muted"])

        entry.bind("<FocusIn>", focus_in)
        entry.bind("<FocusOut>", focus_out)
        entry.bind("<Return>", lambda _e: do_backup())
        ui["name_entry"], ui["focus_out"] = entry, focus_out

        row = ttk.Frame(c1, style="Card.TFrame")
        row.pack(fill="x", pady=(14, 0))
        ttk.Checkbutton(row, text="Include Mods folder too", variable=include_mods).pack(side="left")
        RB(row, "Back up now", command=do_backup, style="Accent").pack(side="right")

        # Card 2: list + restore
        c2 = make_card(body, fill="both", expand=True, padx=PAD_X, pady=(0, PAD_BOT))
        ttk.Label(c2, text="2.  Restore a backup", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(c2, text="Pick a backup below and press Restore (or double-click it). "
                           "Your current saves are copied first, so nothing is lost.",
                  style="Muted.TLabel", wraplength=700, justify="left").pack(anchor="w",
                                                                              pady=(2, 10))
        tf = ttk.Frame(c2, style="Card.TFrame")
        tf.pack(fill="both", expand=True)
        tree = ttk.Treeview(tf, columns=("name", "date", "contents", "size"),
                            show="headings", selectmode="extended")
        for col, text, width, anchor in (("name", "Name", 250, "w"), ("date", "Date", 180, "w"),
                                         ("contents", "Contents", 110, "w"),
                                         ("size", "Size", 80, "e")):
            tree.heading(col, text=text, anchor=anchor)
            tree.column(col, width=width, anchor=anchor, stretch=(col == "name"))
        sb = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tree.bind("<Double-1>", lambda _e: do_restore())

        # Delete feature: the Delete key, a right-click menu, and multi-select
        # (Ctrl / Shift) so several backups can go at once.
        tree.bind("<Delete>", lambda _e: do_delete())
        tree.bind("<BackSpace>", lambda _e: do_delete())

        def select_all(_e=None):
            tree.selection_set(tree.get_children())
            return "break"

        tree.bind("<Control-a>", select_all)
        tree.bind("<Control-A>", select_all)

        menu = tk.Menu(tree, tearoff=0, bg=P["card"], fg=P["text"], bd=0,
                       activebackground=P["accent"], activeforeground="white")
        menu.add_command(label="Restore this backup", command=lambda: do_restore())
        menu.add_separator()
        menu.add_command(label="Delete…", command=do_delete)

        def popup(event):
            row = tree.identify_row(event.y)
            if row and row not in tree.selection():
                tree.selection_set(row)          # act on the row that was clicked
            if not tree.selection():
                return
            menu.tk_popup(event.x_root, event.y_root)
            menu.grab_release()

        tree.bind("<Button-3>", popup)           # right-click (Windows / Linux)
        tree.bind("<Button-2>", popup)           # right-click (macOS)
        tree.bind("<Control-Button-1>", popup)   # trackpad two-finger click
        ui["tree"] = tree
        # Polished empty state: icon + headline + helper text
        ui["empty"] = ttk.Frame(tf, style="Card.TFrame")
        empty_box = ttk.Frame(ui["empty"], style="Card.TFrame")
        empty_box.pack(expand=True)
        tk.Label(empty_box, text="🗂", bg=P["card"], fg=P["muted"],
                 font=(base, 40, "bold")).pack(pady=(0, 4))
        ttk.Label(empty_box, text="No backups yet", style="CardTitle.TLabel").pack()
        ttk.Label(empty_box, text="Create your first one above — it'll only take a moment.",
                  style="Muted.TLabel", justify="center").pack(pady=(2, 0))

        btns = ttk.Frame(c2, style="Card.TFrame")
        btns.pack(fill="x", pady=(14, 0))
        RB(btns, "↺  Restore selected", command=do_restore, style="Accent").pack(side="left")
        RB(btns, "Delete…", command=do_delete, style="Danger").pack(side="left", padx=10)
        RB(btns, "Restore from file…", command=do_restore_from_file,
           style="Soft").pack(side="right")
        refresh()

    empty_trash()
    build()
    if not cfg.get("tutorial_done"):
        root.after(400, show_tutorial)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_cli(sys.argv[1:])
    else:
        run_gui()