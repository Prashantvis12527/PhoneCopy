"""UI kit for Phone Copy: design tokens, light and dark themes, fonts, vector icons and widgets.

Everything is drawn with plain tkinter canvases, so the icons stay sharp on Retina screens and
the controls look the same in light and dark mode. Pillow is optional and only used for the
file-type icons inside the file list.
"""
import math
import subprocess
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

try:
    from PIL import Image, ImageDraw, ImageTk
    HAVE_PIL = True
except Exception:  # Pillow is optional
    HAVE_PIL = False

# ---------------------------------------------------------------------------------------------
# Design tokens. Text colours were chosen for at least 4.5:1 contrast on the surfaces they sit on.
# ---------------------------------------------------------------------------------------------

LIGHT = {
    "bg": "#F2F4F7", "surface": "#FFFFFF", "surface2": "#F7F8FA", "hover": "#EEF1F5", "pressed": "#E3E7EE",
    "border": "#E1E5EB", "border2": "#C7CED8",
    "text": "#0F172A", "text2": "#334155", "muted": "#5A6577", "disabled": "#98A1B0",
    "accent": "#2563EB", "accent_hover": "#1D4ED8", "accent_press": "#1E40AF", "accent_dis": "#9DB8F2",
    "on_accent": "#FFFFFF", "accent_soft": "#E3ECFF", "accent_soft_text": "#1E40AF", "select": "#DCE7FE",
    "link": "#1D4ED8",
    "success": "#15803D", "success_soft": "#E9F7EF", "warning": "#B45309", "warning_soft": "#FEF5E7",
    "danger": "#B91C1C", "danger_soft": "#FCE7E7",
    "stage": "#0B0D12", "stage_text": "#E5E7EB",
}

DARK = {
    "bg": "#0D0F13", "surface": "#15181E", "surface2": "#1A1E26", "hover": "#212631", "pressed": "#2A303C",
    "border": "#252A34", "border2": "#394050",
    "text": "#E8EBF1", "text2": "#C2C8D3", "muted": "#9099AA", "disabled": "#5C6475",
    "accent": "#2B66E6", "accent_hover": "#3470F0", "accent_press": "#2358CB", "accent_dis": "#27407A",
    "on_accent": "#FFFFFF", "accent_soft": "#1B2A4A", "accent_soft_text": "#A9C5FF", "select": "#1F3158",
    "link": "#86AEFF",
    "success": "#4ADE80", "success_soft": "#12301F", "warning": "#FBBF24", "warning_soft": "#33290F",
    "danger": "#F87171", "danger_soft": "#3A1818",
    "stage": "#05060A", "stage_text": "#E5E7EB",
}

C = dict(LIGHT)       # the active palette; mutated in place so every module sees the change
F = {}                # the active fonts, filled by init()
DARK_MODE = False

# Pairs that must stay readable: (foreground token, background token, minimum contrast)
CONTRAST_RULES = [
    ("text", "surface", 7.0), ("text", "bg", 7.0), ("text", "surface2", 7.0), ("text", "select", 7.0),
    ("text2", "surface", 7.0), ("text2", "hover", 4.5),
    ("muted", "surface", 4.5), ("muted", "bg", 4.5), ("muted", "surface2", 4.5), ("muted", "hover", 4.5),
    ("on_accent", "accent", 4.5), ("on_accent", "accent_hover", 4.0), ("on_accent", "accent_press", 4.5),
    ("accent_soft_text", "accent_soft", 4.5), ("link", "surface", 4.5),
    ("success", "surface", 4.5), ("success", "success_soft", 4.5),
    ("warning", "surface", 4.5), ("warning", "warning_soft", 4.5),
    ("danger", "surface", 4.5), ("danger", "danger_soft", 4.5), ("danger", "hover", 4.5),
    ("stage_text", "stage", 7.0),
]


def _lum(hex_color):
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(fg, bg):
    """WCAG contrast ratio between two #rrggbb colours."""
    a, b = _lum(fg), _lum(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def blend(c1, c2, t):
    """Mix two colours: t=0 gives c1, t=1 gives c2."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


def system_dark():
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True,
                             text=True, timeout=2)
        return out.stdout.strip().lower() == "dark"
    except Exception:
        return False


def apply_theme(mode="auto"):
    """mode: 'auto' (follow macOS), 'light' or 'dark'."""
    global DARK_MODE
    DARK_MODE = system_dark() if mode == "auto" else mode == "dark"
    C.clear()
    C.update(DARK if DARK_MODE else LIGHT)


def init(root, mode="auto"):
    """Set the theme, create the fonts and configure the ttk widgets that are still used."""
    apply_theme(mode)
    _ICON_CACHE.clear()   # cached images belong to one Tk interpreter
    family = tkfont.nametofont("TkDefaultFont").actual("family")   # the macOS system font (SF Pro)
    mono = "SF Mono" if "SF Mono" in tkfont.families() else "Menlo"
    mk = lambda size, weight="normal", fam=family: tkfont.Font(root=root, family=fam, size=size, weight=weight)
    F.clear()
    F.update({
        "body": mk(13), "body_b": mk(13, "bold"), "small": mk(12), "small_b": mk(12, "bold"),
        "caption": mk(11), "caption_b": mk(11, "bold"), "h2": mk(14, "bold"), "h3": mk(16, "bold"),
        "title": mk(20, "bold"), "mono": mk(12, fam=mono), "mono_s": mk(11, fam=mono),
    })
    root.configure(bg=C["bg"])
    setup_ttk(root)


def setup_ttk(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=C["surface"], foreground=C["text"], font=F["body"])
    # Treeview without its outer border; modern flat headings
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.configure("Treeview", background=C["surface"], fieldbackground=C["surface"], foreground=C["text"],
                    rowheight=34, borderwidth=0, font=F["body"], indent=0)
    style.map("Treeview", background=[("selected", C["select"])], foreground=[("selected", C["text"])])
    style.configure("Treeview.Heading", background=C["surface2"], foreground=C["muted"], font=F["caption_b"],
                    relief="flat", borderwidth=0, padding=(12, 9))
    style.map("Treeview.Heading", background=[("active", C["hover"])], foreground=[("active", C["text"])])
    style.configure("Hist.Treeview", rowheight=40)
    style.configure("Hist.Treeview.Heading", background=C["surface2"], foreground=C["muted"], font=F["caption_b"],
                    relief="flat", borderwidth=0, padding=(12, 8))


# ---------------------------------------------------------------------------------------------
# Vector glyphs (24 x 24 design grid, stroke icons) drawn on canvases
# ---------------------------------------------------------------------------------------------

class _Pen:
    """Maps the 24 x 24 icon grid onto a canvas and draws strokes."""

    def __init__(self, canvas, cx, cy, size, color, width, tag):
        self.c, self.color, self.width, self.tag = canvas, color, width, tag
        self.s = size / 24.0
        self.cx, self.cy = cx, cy

    def p(self, x, y):
        return self.cx + (x - 12) * self.s, self.cy + (y - 12) * self.s

    def flat(self, pts):
        return [v for pt in pts for v in self.p(*pt)]

    def line(self, *pts):
        self.c.create_line(*self.flat(pts), fill=self.color, width=self.width, capstyle="round",
                           joinstyle="round", tags=self.tag)

    def poly(self, *pts, fill=False):
        self.c.create_polygon(*self.flat(pts), fill=self.color if fill else "", outline=self.color,
                              width=self.width, joinstyle="round", tags=self.tag)

    def oval(self, x1, y1, x2, y2, fill=False):
        a, b = self.p(x1, y1), self.p(x2, y2)
        self.c.create_oval(*a, *b, fill=self.color if fill else "", outline=self.color, width=self.width,
                           tags=self.tag)

    def rrect(self, x1, y1, x2, y2, r, fill=False):
        pts = rrect_points(x1, y1, x2, y2, r, steps=5)
        self.c.create_polygon(*self.flat(pts), fill=self.color if fill else "",
                              outline=self.color, width=self.width, joinstyle="round", tags=self.tag)

    def arc(self, x1, y1, x2, y2, start, extent):
        a, b = self.p(x1, y1), self.p(x2, y2)
        self.c.create_arc(*a, *b, start=start, extent=extent, style="arc", outline=self.color,
                          width=self.width, tags=self.tag)

    def dot(self, x, y, r=1.1):
        self.oval(x - r, y - r, x + r, y + r, fill=True)


def _g_chev_l(g): g.line((15, 5), (8, 12), (15, 19))
def _g_chev_r(g): g.line((9, 5), (16, 12), (9, 19))
def _g_chev_u(g): g.line((5, 15), (12, 8), (19, 15))
def _g_chev_d(g): g.line((5, 9), (12, 16), (19, 9))
def _g_arrow_up(g): g.line((12, 19), (12, 5)); g.line((6, 11), (12, 5), (18, 11))
def _g_arrow_right(g): g.line((4, 12), (20, 12)); g.line((14, 6), (20, 12), (14, 18))
def _g_swap(g):
    g.line((4, 8), (20, 8)); g.line((16, 4), (20, 8), (16, 12))
    g.line((20, 16), (4, 16)); g.line((8, 12), (4, 16), (8, 20))
def _g_refresh(g):
    g.arc(4, 4, 20, 20, 30, 290); g.line((20, 3.5), (20, 9), (14.5, 9))
def _g_search(g): g.oval(4, 4, 17, 17); g.line((15.5, 15.5), (20.5, 20.5))
def _g_copy(g):
    g.rrect(9, 9, 20.5, 20.5, 2.5)
    g.line((15, 9), (15, 6.5), (13, 4), (6.5, 4), (4, 6.5), (4, 13), (6.5, 15.5), (9, 15.5))
def _g_paste(g):
    g.rrect(5, 5, 19, 21, 2.5); g.rrect(8.5, 2.5, 15.5, 7, 1.5)
    g.line((9, 12), (15, 12)); g.line((9, 16), (13, 16))
def _g_send(g): g.poly((3, 11), (21, 3), (14, 21), (11, 13)); g.line((11, 13), (21, 3))
def _g_folder_plus(g):
    g.poly((2.5, 6), (9, 6), (11, 8.5), (21.5, 8.5), (21.5, 19.5), (2.5, 19.5))
    g.line((12, 11.5), (12, 16.5)); g.line((9.5, 14), (14.5, 14))
def _g_edit(g):
    g.poly((4, 20), (4.8, 15), (16, 3.8), (20.2, 8), (9, 19.2)); g.line((13.5, 6.5), (17.5, 10.5))
def _g_trash(g):
    g.line((4, 7), (20, 7)); g.poly((6, 7), (7, 20), (17, 20), (18, 7))
    g.line((10, 11), (10, 16)); g.line((14, 11), (14, 16)); g.line((9, 7), (9, 4), (15, 4), (15, 7))
def _g_x(g): g.line((6, 6), (18, 18)); g.line((18, 6), (6, 18))
def _g_check(g): g.line((5, 12.5), (10, 17.5), (19, 7))
def _g_info(g): g.oval(3, 3, 21, 21); g.line((12, 11), (12, 17)); g.dot(12, 7.6)
def _g_alert(g): g.poly((12, 3), (22, 20), (2, 20)); g.line((12, 9.5), (12, 14)); g.dot(12, 17, 1)
def _g_home(g):
    g.poly((3, 11.5), (12, 3.5), (21, 11.5)); g.poly((5.5, 10), (5.5, 20.5), (18.5, 20.5), (18.5, 10))
    g.line((10, 20.5), (10, 14.5), (14, 14.5), (14, 20.5))
def _g_monitor(g): g.rrect(3, 4, 21, 16, 2); g.line((8, 20), (16, 20)); g.line((12, 16), (12, 20))
def _g_doc(g):
    g.poly((6, 3), (14, 3), (19, 8), (19, 21), (6, 21)); g.line((14, 3), (14, 8), (19, 8))
    g.line((9, 13), (16, 13)); g.line((9, 17), (16, 17))
def _g_download(g): g.line((12, 4), (12, 15)); g.line((7, 10.5), (12, 15.5), (17, 10.5)); g.line((5, 20), (19, 20))
def _g_image(g):
    g.rrect(3, 4, 21, 20, 2.5); g.oval(7.5, 8, 10.5, 11, fill=True)
    g.line((4, 18), (9, 13.5), (13, 17), (16, 14.5), (20, 18))
def _g_film(g):
    g.rrect(3, 4, 21, 20, 2); g.line((8, 4), (8, 20)); g.line((16, 4), (16, 20))
    g.line((3, 9), (8, 9)); g.line((3, 15), (8, 15)); g.line((16, 9), (21, 9)); g.line((16, 15), (21, 15))
def _g_music(g): g.line((9, 18), (9, 6), (19, 4), (19, 16)); g.oval(5, 15, 9.5, 19.5); g.oval(14.5, 13, 19, 17.5)
def _g_drive(g):
    g.rrect(3, 12, 21, 19.5, 2); g.line((3, 12), (6, 5), (18, 5), (21, 12)); g.dot(17, 15.8, 1)
def _g_qr(g):
    g.rrect(3.5, 3.5, 9.5, 9.5, 1.2); g.rrect(14.5, 3.5, 20.5, 9.5, 1.2); g.rrect(3.5, 14.5, 9.5, 20.5, 1.2)
    g.dot(6.5, 6.5, 1.3); g.dot(17.5, 6.5, 1.3); g.dot(6.5, 17.5, 1.3)
    g.line((14.5, 14.5), (17, 14.5)); g.line((20.5, 14.5), (20.5, 17)); g.line((14.5, 17.5), (14.5, 20.5))
    g.line((17.5, 20.5), (20.5, 20.5)); g.dot(17.5, 17.5, 1.1)


def _g_keypad(g):
    for cy in (6, 12, 18):
        for cx in (6, 12, 18):
            g.dot(cx, cy, 1.5)


def _g_phone(g): g.rrect(6.5, 2.5, 17.5, 21.5, 2.5); g.line((10.5, 18.5), (13.5, 18.5))
def _g_camera(g):
    g.rrect(3, 7, 21, 20, 2.5); g.poly((8, 7), (9.8, 4), (14.2, 4), (16, 7)); g.oval(8.5, 10.5, 15.5, 17.5)
def _g_screenshot(g):
    for a, b, c in (((4, 8.5), (4, 4), (8.5, 4)), ((15.5, 4), (20, 4), (20, 8.5)),
                    ((20, 15.5), (20, 20), (15.5, 20)), ((8.5, 20), (4, 20), (4, 15.5))):
        g.line(a, b, c)
    g.rrect(8.5, 8.5, 15.5, 15.5, 1.2)
def _g_chat(g): g.rrect(3, 4, 21, 17, 3); g.poly((8, 17), (8, 21), (12.5, 17))
def _g_plane(g): g.poly((3, 11), (21, 3), (14, 21), (11, 13)); g.line((11, 13), (21, 3))
def _g_bluetooth(g): g.line((6.5, 8), (17.5, 16), (12, 21.5), (12, 2.5), (17.5, 8), (6.5, 16))
def _g_card(g):
    g.poly((6, 3), (15, 3), (19, 7), (19, 21), (6, 21)); g.line((9.5, 3), (9.5, 8)); g.line((12.5, 3), (12.5, 8))
def _g_play(g): g.poly((8, 5), (19, 12), (8, 19), fill=True)
def _g_pause(g): g.rrect(6.5, 5, 10, 19, 1, fill=True); g.rrect(14, 5, 17.5, 19, 1, fill=True)
def _g_speaker(g): g.poly((3.5, 9.5), (8, 9.5), (13, 5), (13, 19), (8, 14.5), (3.5, 14.5), fill=True)
def _g_volume(g): _g_speaker(g); g.arc(10, 8, 18, 16, -55, 110); g.arc(10, 4.5, 22, 19.5, -55, 110)
def _g_mute(g): _g_speaker(g); g.line((16, 9.5), (21.5, 15)); g.line((21.5, 9.5), (16, 15))
def _g_expand(g):
    g.line((14, 4), (20, 4), (20, 10)); g.line((20, 4), (13, 11))
    g.line((10, 20), (4, 20), (4, 14)); g.line((4, 20), (11, 13))
def _g_folder(g): g.poly((3, 6), (9.5, 6), (11.5, 8.5), (21, 8.5), (21, 19), (3, 19))
def _g_clock(g): g.oval(3, 3, 21, 21); g.line((12, 7), (12, 12), (16, 14))
def _g_sun(g):
    g.oval(7.5, 7.5, 16.5, 16.5)
    for a in range(0, 360, 45):
        r1, r2 = 10.5, 13.2
        g.line((12 + r1 * math.cos(math.radians(a)), 12 + r1 * math.sin(math.radians(a))),
               (12 + r2 * math.cos(math.radians(a)), 12 + r2 * math.sin(math.radians(a))))
def _g_moon(g): g.arc(4, 4, 20, 20, 60, 250); g.arc(9, 3, 23, 17, 70, 215)
def _g_more(g): g.dot(5, 12, 1.4); g.dot(12, 12, 1.4); g.dot(19, 12, 1.4)
def _g_external(g): g.line((14, 4), (20, 4), (20, 10)); g.line((20, 4), (11, 13)); g.line((18, 14), (18, 19.5), (4.5, 19.5), (4.5, 6), (10, 6))

def _g_list(g):
    for y in (6, 12, 18):
        g.dot(5, y, 1.3); g.line((9, y), (20, y))
def _g_grid(g): g.rrect(4, 4, 11, 11, 1.6); g.rrect(13, 4, 20, 11, 1.6); g.rrect(4, 13, 11, 20, 1.6); g.rrect(13, 13, 20, 20, 1.6)
def _g_sliders(g):
    g.line((4, 7), (20, 7)); g.line((4, 17), (20, 17))
    g.oval(13, 4.5, 18, 9.5, fill=True); g.oval(6, 14.5, 11, 19.5, fill=True)
def _g_export(g): g.line((12, 15), (12, 4)); g.line((8, 8), (12, 4), (16, 8)); g.line((5, 13), (5, 20), (19, 20), (19, 13))


GLYPHS = {n[3:]: f for n, f in list(globals().items()) if n.startswith("_g_") and callable(f)}


def draw_glyph(canvas, name, cx, cy, size, color, tag="glyph", width=None):
    """Draw the named stroke icon centred on (cx, cy) with the given pixel size."""
    fn = GLYPHS.get(name)
    if fn is None:
        return False
    fn(_Pen(canvas, cx, cy, size, color, width or max(1.35, size / 11.5), tag))
    return True


# ---------------------------------------------------------------------------------------------
# File-type icons for the file list (Pillow, anti-aliased by drawing at 4x)
# ---------------------------------------------------------------------------------------------

FILE_COLORS = {
    "folder": "#F4B740", "image": "#10B981", "video": "#8B5CF6", "audio": "#EC4899", "doc": "#3B82F6",
    "sheet": "#22A06B", "slides": "#F97316", "archive": "#B7791F", "app": "#14B8A6", "file": "#94A3B8",
}
_ICON_CACHE = {}


def file_icon(kind, size=20):
    """A flat file-type icon as a PhotoImage, or None when Pillow is not installed."""
    if not HAVE_PIL:
        return None
    key = (kind, size, DARK_MODE)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    S = 8
    N = size * S
    img = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = lambda v: v * N / 24.0
    col = FILE_COLORS.get(kind, FILE_COLORS["file"])
    white = (255, 255, 255, 255)
    soft = (255, 255, 255, 215)

    def rr(x1, y1, x2, y2, r, fill):
        d.rounded_rectangle([u(x1), u(y1), u(x2), u(y2)], radius=u(r), fill=fill)

    def ln(*pts, w=1.6, fill=white):
        d.line([(u(x), u(y)) for x, y in pts], fill=fill, width=int(u(w)), joint="curve")

    if kind == "folder":
        back = blend(col, "#B45309", 0.35)
        rr(2, 4.5, 11, 10, 2, back)
        rr(2, 6.5, 22, 20, 2.6, back)
        rr(2, 9, 22, 20, 2.6, col)
    elif kind in ("image", "video", "audio"):
        rr(2.5, 3.5, 21.5, 20.5, 3.4, col)
        if kind == "image":
            d.ellipse([u(15), u(7), u(18.4), u(10.4)], fill=soft)
            d.polygon([(u(5), u(18)), (u(10), u(11.5)), (u(14), u(16)), (u(16.2), u(13.8)), (u(19.5), u(18))], fill=white)
        elif kind == "video":
            d.polygon([(u(9.6), u(8)), (u(16.4), u(12)), (u(9.6), u(16))], fill=white)
        else:
            ln((10, 16.5), (10, 8), (16, 6.8), (16, 15), w=1.7)
            d.ellipse([u(7.4), u(14.6), u(11), u(18.2)], fill=white)
            d.ellipse([u(13.4), u(13.1), u(17), u(16.7)], fill=white)
    else:
        rr(4.5, 2, 19.5, 22, 3, col)
        d.polygon([(u(13.5), u(2)), (u(19.5), u(8)), (u(13.5), u(8))], fill=(255, 255, 255, 120))
        if kind == "doc":
            ln((8, 12.5), (16, 12.5), w=1.5, fill=soft); ln((8, 16), (16, 16), w=1.5, fill=soft)
        elif kind == "sheet":
            rr(8, 11, 16, 18, 0.8, (255, 255, 255, 0))
            d.rectangle([u(8), u(11), u(16), u(18)], outline=soft, width=int(u(1.3)))
            ln((8, 14.5), (16, 14.5), w=1.2, fill=soft); ln((12, 11), (12, 18), w=1.2, fill=soft)
        elif kind == "slides":
            d.rectangle([u(8), u(11), u(16), u(17.5)], outline=soft, width=int(u(1.4)))
            ln((12, 17.5), (12, 19.5), w=1.4, fill=soft)
        elif kind == "archive":
            for y in (10.5, 13.5, 16.5):
                ln((11, y), (13, y), w=1.4, fill=soft)
        elif kind == "app":
            d.rectangle([u(8.2), u(11.2), u(15.8), u(18.2)], outline=soft, width=int(u(1.4)))
            ln((8.2, 14), (15.8, 14), w=1.2, fill=soft)
    small = img.resize((size, size), Image.LANCZOS)
    photo = ImageTk.PhotoImage(small)
    _ICON_CACHE[key] = photo
    return photo


# ---------------------------------------------------------------------------------------------
# Helpers shared by the widgets
# ---------------------------------------------------------------------------------------------

def _bg(widget, fallback=None):
    try:
        return widget.cget("bg")
    except tk.TclError:
        return fallback or C["surface"]


def rrect_points(x1, y1, x2, y2, r, steps=8):
    """Corner points of a rounded rectangle, with each corner approximated by real arc segments."""
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = []
    for cx, cy, start in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for i in range(steps + 1):
            a = math.radians(start + 90.0 * i / steps)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def round_rect(c, x1, y1, x2, y2, r, **kw):
    pts = [v for p in rrect_points(x1, y1, x2, y2, r) for v in p]
    return c.create_polygon(pts, **kw)


def bordered_rect(c, x1, y1, x2, y2, r, fill, border=None, bw=1):
    """A rounded rectangle: a plain fill plus a border stroked as a line path (lines anti-alias cleanly)."""
    half = bw / 2.0
    pts = [v for p in rrect_points(x1 + half, y1 + half, x2 - half + 1, y2 - half + 1, r) for v in p]
    c.create_polygon(pts, fill=fill, outline="")
    if border:
        c.create_line(*pts, pts[0], pts[1], fill=border, width=bw, joinstyle="round", capstyle="round")


class Tooltip:
    """A small hover label for icon-only controls."""

    def __init__(self, widget, text, delay=550):
        self.widget, self.text, self.delay = widget, text, delay
        self.tip = self.job = None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._leave, add="+")
        widget.bind("<ButtonPress>", self._leave, add="+")

    def _enter(self, _e):
        self.job = self.widget.after(self.delay, self._show)

    def _leave(self, _e=None):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None

    def _show(self):
        self.job = None
        if not self.widget.winfo_exists():
            return
        text = self.text() if callable(self.text) else self.text
        if not text:
            return
        x = self.widget.winfo_rootx() + self.widget.winfo_width() // 2
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.tip = tk.Toplevel(self.widget)
        self.tip.overrideredirect(True)
        self.tip.attributes("-topmost", True)
        tk.Label(self.tip, text=text, font=F["caption"], bg=C["text"], fg=C["surface"], padx=8, pady=4,
                 wraplength=460, justify="left").pack()
        self.tip.update_idletasks()
        self.tip.geometry(f"+{x - self.tip.winfo_width() // 2}+{y}")


# ---------------------------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------------------------

class Btn(tk.Canvas):
    """A rounded button. kind: primary, secondary, ghost, danger. size: sm, md, lg."""

    SIZES = {"sm": (28, 10, "small", 15), "md": (34, 14, "body", 16), "lg": (40, 18, "body", 18)}

    def __init__(self, parent, text="", command=None, kind="secondary", size="md", glyph=None, tip=None,
                 stretch=False, bg=None):
        self._kind, self._size, self._text, self._glyph = kind, size, text, glyph
        self._command, self._state, self._visible = command, "normal", True
        self._hover = self._down = self._focus = False
        self._stretch = stretch
        h, self._padx, font_key, self._isz = self.SIZES[size]
        self._font = F["body_b" if kind == "primary" else font_key]
        super().__init__(parent, height=h, width=self._natural_width(), bg=bg or _bg(parent), bd=0,
                         highlightthickness=0, takefocus=True)
        self._h = h
        self.bind("<Enter>", lambda _e: self._set(hover=True))
        self.bind("<Leave>", lambda _e: self._set(hover=False, down=False))
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda _e: self._set(focus=True))
        self.bind("<FocusOut>", lambda _e: self._set(focus=False))
        self.bind("<Key-space>", lambda _e: self.invoke())
        self.bind("<Key-Return>", lambda _e: self.invoke())
        self.bind("<Configure>", lambda _e: self._draw())
        if tip:
            Tooltip(self, tip)
        self._draw()

    # ----- tk-like API -----

    def _natural_width(self):
        h = self.SIZES[self._size][0]
        if not self._text:
            return h
        w = 2 * self._padx + self._font.measure(self._text)
        if self._glyph:
            w += self._isz + 8
        return w

    def configure(self, cnf=None, **kw):
        kw = {**(cnf or {}), **kw}
        changed = False
        for key in ("text", "kind", "glyph", "command", "state", "visible"):
            if key in kw:
                value = kw.pop(key)
                setattr(self, "_" + key, value)
                changed = True
        if changed:
            self._font = F["body_b" if self._kind == "primary" else self.SIZES[self._size][2]]
            if not self._stretch:
                super().configure(width=self._natural_width())
            super().configure(cursor="pointinghand" if (self._state == "normal" and self._visible) else "arrow")
            self._draw()
        if kw:
            super().configure(**kw)

    config = configure

    def cget(self, key):
        if key in ("text", "kind", "glyph", "command", "state", "visible"):
            return getattr(self, "_" + key)
        return super().cget(key)

    def invoke(self):
        if self._visible and self._state == "normal" and self._command:
            self._command()

    # ----- interaction -----

    def _set(self, hover=None, down=None, focus=None):
        if hover is not None:
            self._hover = hover
        if down is not None:
            self._down = down
        if focus is not None:
            self._focus = focus
        self._draw()

    def _press(self, _e):
        if self._visible and self._state == "normal":
            self.focus_set()
            self._set(down=True)

    def _release(self, e):
        was_down = self._down
        self._set(down=False)
        if was_down and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            self.invoke()

    # ----- drawing -----

    def _colours(self):
        k, st = self._kind, self._state
        down, hover = self._down, self._hover
        if k == "primary":
            fill = (C["accent_dis"] if st != "normal" else C["accent_press"] if down else
                    C["accent_hover"] if hover else C["accent"])
            return fill, fill, C["on_accent"]
        if k == "danger":
            if st != "normal":
                return C["surface"], C["border"], C["disabled"]
            fill = C["danger_soft"] if (hover or down) else C["surface"]
            return fill, C["danger"] if hover else C["border2"], C["danger"]
        if k == "ghost":
            if st != "normal":
                return None, None, C["disabled"]
            fill = C["pressed"] if down else C["hover"] if hover else None
            return fill, None, C["text2"] if not hover else C["text"]
        if st != "normal":
            return C["surface2"], C["border"], C["disabled"]
        fill = C["pressed"] if down else C["hover"] if hover else C["surface"]
        return fill, C["border2"], C["text"]

    def _draw(self):
        self.delete("all")
        if not self._visible:      # kept in the layout but not drawn, instead of being unmapped and mapped again
            return
        w, h = self.winfo_width(), self._h
        if w < 4:
            w = int(self["width"])
        fill, border, fg = self._colours()
        r = 8 if h >= 34 else 7
        if self._focus and self._state == "normal":
            bordered_rect(self, 1, 1, w - 2, h - 2, r, fill or self["bg"], C["accent"], bw=2)
        elif fill or border:
            bordered_rect(self, 1, 1, w - 2, h - 2, r, fill or self["bg"], border)
        parts = []
        if self._glyph:
            parts.append(("g", self._isz))
        if self._text:
            parts.append(("t", self._font.measure(self._text)))
        total = sum(p[1] for p in parts) + (8 if len(parts) == 2 else 0)
        x = (w - total) / 2
        for kind, width in parts:
            if kind == "g":
                draw_glyph(self, self._glyph, x + width / 2, h / 2, width, fg)
            else:
                self.create_text(x, h / 2, text=self._text, anchor="w", font=self._font, fill=fg)
            x += width + 8


class IconSwitch(tk.Canvas):
    """A compact switch of icon-only choices (for example List / Grid). options: [(key, glyph, tip)]."""

    def __init__(self, parent, options, command, value=None, bg=None):
        self.options, self.command = options, command
        self.value = value or options[0][0]
        self._hover = None
        self._cw, self._h = 36, 32
        super().__init__(parent, width=self._cw * len(options) + 8, height=self._h, bg=bg or _bg(parent), bd=0,
                         highlightthickness=0, cursor="pointinghand")
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", lambda e: self._hover_to(self._index(e.x)))
        self.bind("<Leave>", lambda _e: self._hover_to(None))
        self.tips = [Tooltip(self, "")]
        self._draw()

    def _index(self, x):
        i = int((x - 4) // self._cw)
        return i if 0 <= i < len(self.options) else None

    def _hover_to(self, i):
        if i != self._hover:
            self._hover = i
            self.tips[0].text = self.options[i][2] if i is not None else ""
            self._draw()

    def _click(self, e):
        i = self._index(e.x)
        if i is not None and self.options[i][0] != self.value:
            self.set(self.options[i][0])
            self.command(self.value)

    def set(self, value):
        self.value = value
        self._draw()

    def get(self):
        return self.value

    def _draw(self):
        self.delete("all")
        bordered_rect(self, 1, 1, self._cw * len(self.options) + 6, self._h - 1, 9, C["hover"], C["border"])
        for i, (key, glyph, _tip) in enumerate(self.options):
            x = 4 + i * self._cw
            on = key == self.value
            if on:
                bordered_rect(self, x, 4, x + self._cw - 1, self._h - 4, 6, C["surface"], C["border2"])
            colour = C["text"] if on or self._hover == i else C["muted"]
            draw_glyph(self, glyph, x + self._cw / 2, self._h / 2, 16, colour)


class StatTile(tk.Frame):
    """A number with a caption, for summary rows (for example "1.2 GB  ·  Data copied")."""

    def __init__(self, parent, caption, glyph=None, tint="accent", bg=None):
        super().__init__(parent, bg=C["surface"], highlightthickness=1, highlightbackground=C["border"],
                         highlightcolor=C["border"])
        inner = tk.Frame(self, bg=C["surface"])
        inner.pack(fill="both", expand=True, padx=16, pady=12)
        if glyph:
            disc = tk.Canvas(inner, width=36, height=36, bg=C["surface"], bd=0, highlightthickness=0)
            round_rect(disc, 0, 0, 36, 36, 10, fill=C[tint + "_soft"] if tint + "_soft" in C else C["hover"], outline="")
            draw_glyph(disc, glyph, 18, 18, 18, C[tint] if tint in C else C["text"])
            disc.pack(side="left", padx=(0, 12))
        text = tk.Frame(inner, bg=C["surface"])
        text.pack(side="left", fill="x")
        self.value = tk.Label(text, text="—", font=F["h3"], fg=C["text"], bg=C["surface"], anchor="w")
        self.value.pack(anchor="w")
        self.caption = tk.Label(text, text=caption, font=F["caption"], fg=C["muted"], bg=C["surface"], anchor="w")
        self.caption.pack(anchor="w")

    def set(self, value, caption=None, colour=None):
        self.value.configure(text=value, fg=colour or C["text"])
        if caption is not None:
            self.caption.configure(text=caption)


class Segmented(tk.Canvas):
    """A two or three way switch drawn as a rounded track with a raised selected segment."""

    def __init__(self, parent, options, command, value=None, bg=None):
        self.options, self.command = options, command
        self.value = value or options[0][0]
        self.dots = {}
        self._hover = None
        self._h = 38
        widths = [F["body_b"].measure(o[1]) + 56 for o in options]
        self._widths = [max(w, 118) for w in widths]
        super().__init__(parent, width=sum(self._widths) + 9, height=self._h, bg=bg or _bg(parent), bd=0,
                         highlightthickness=0, cursor="pointinghand")
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda _e: self._motion(None))
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _index_at(self, x):
        pos = 4
        for i, w in enumerate(self._widths):
            if pos <= x < pos + w:
                return i
            pos += w
        return None

    def _click(self, e):
        i = self._index_at(e.x)
        if i is not None and self.options[i][0] != self.value:
            self.value = self.options[i][0]
            self._draw()
            self.command(self.value)

    def _motion(self, e):
        i = self._index_at(e.x) if e else None
        if i != self._hover:
            self._hover = i
            self._draw()

    def set(self, value):
        self.value = value
        self._draw()

    def get(self):
        return self.value

    def set_dot(self, key, colour):
        self.dots[key] = colour
        self._draw()

    def _draw(self):
        self.delete("all")
        total = sum(self._widths) + 8
        bordered_rect(self, 1, 1, total - 2, self._h - 2, 10, C["hover"], C["border"])
        x = 4
        for i, (key, label, glyph) in enumerate(self.options):
            w = self._widths[i]
            on = key == self.value
            if on:
                bordered_rect(self, x + 1, 5, x + w - 2, self._h - 6, 7, C["surface"], C["border2"])
            colour = C["text"] if on else (C["text"] if self._hover == i else C["muted"])
            font = F["body_b"] if on else F["body"]
            tw = font.measure(label)
            gw = 16 + 8
            start = x + (w - (tw + gw)) / 2
            draw_glyph(self, glyph, start + 8, self._h / 2, 16, C["accent"] if on else colour)
            self.create_text(start + gw, self._h / 2, text=label, anchor="w", font=font, fill=colour)
            dot = self.dots.get(key)
            if dot:
                self.create_oval(x + w - 16, self._h / 2 - 3.5, x + w - 9, self._h / 2 + 3.5, fill=dot, outline="")
            x += w


class Chip(tk.Canvas):
    """A status pill: a coloured dot and a label on a soft background."""

    def __init__(self, parent, bg=None):
        super().__init__(parent, height=30, width=10, bg=bg or _bg(parent), bd=0, highlightthickness=0)
        self.text, self.kind = "", "neutral"

    def set(self, text, kind="neutral"):
        self.text, self.kind = text, kind
        self.delete("all")
        fg, soft = {"success": (C["success"], C["success_soft"]), "warning": (C["warning"], C["warning_soft"]),
                    "danger": (C["danger"], C["danger_soft"]), "neutral": (C["muted"], C["hover"])}[kind]
        w = F["small_b"].measure(text) + 44
        self.configure(width=w)
        round_rect(self, 0.5, 0.5, w - 0.5, 29.5, 15, fill=soft, outline=soft)
        self.create_oval(14, 11.5, 21, 18.5, fill=fg, outline="")
        self.create_text(30, 15, text=text, anchor="w", font=F["small_b"], fill=fg)


class Slider(tk.Canvas):
    """A slim horizontal slider with a filled track and a round thumb."""

    def __init__(self, parent, from_=0.0, to=1.0, value=0.0, length=120, command=None, on_press=None,
                 on_release=None, bg=None):
        self.from_, self.to, self.value = from_, to, value
        self.command, self.on_press, self.on_release = command, on_press, on_release
        self.dragging = self.hover = False
        super().__init__(parent, width=length, height=22, bg=bg or _bg(parent), bd=0, highlightthickness=0,
                         cursor="pointinghand")
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", lambda _e: self._hover(True))
        self.bind("<Leave>", lambda _e: self._hover(False))

    def _hover(self, on):
        self.hover = on
        self._draw()

    def get(self):
        return self.value

    def set(self, value):
        if not self.dragging:
            self.value = min(max(value, self.from_), self.to)
            self._draw()

    def configure(self, cnf=None, **kw):
        kw = {**(cnf or {}), **kw}
        for key in ("from_", "to"):
            if key in kw:
                setattr(self, key, kw.pop(key))
        if kw:
            super().configure(**kw)
        self._draw()

    config = configure

    def _x_to_value(self, x):
        pad = 9
        span = max(1, self.winfo_width() - 2 * pad)
        frac = min(max((x - pad) / span, 0.0), 1.0)
        return self.from_ + frac * (self.to - self.from_)

    def _press(self, e):
        self.dragging = True
        self.value = self._x_to_value(e.x)
        if self.on_press:
            self.on_press()
        self._draw()

    def _motion(self, e):
        if self.dragging:
            self.value = self._x_to_value(e.x)
            self._draw()
            if self.command:
                self.command(self.value)

    def _release(self, e):
        if not self.dragging:
            return
        self.value = self._x_to_value(e.x)
        self.dragging = False
        self._draw()
        if self.on_release:
            self.on_release(self.value)

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), 22
        if w < 20:
            return
        pad, cy = 9, h / 2
        span = w - 2 * pad
        rng = (self.to - self.from_) or 1
        x = pad + span * (self.value - self.from_) / rng
        round_rect(self, pad, cy - 2, w - pad, cy + 2, 2, fill=C["border2"], outline="")
        if x > pad:
            round_rect(self, pad, cy - 2, x, cy + 2, 2, fill=C["accent"], outline="")
        r = 8 if (self.hover or self.dragging) else 7
        self.create_oval(x - r, cy - r, x + r, cy + r, fill=C["on_accent"], outline=C["accent"], width=2)


class Scrollbar(tk.Canvas):
    """A slim vertical scrollbar that only shows a thumb when there is something to scroll."""

    def __init__(self, parent, command=None, bg=None):
        super().__init__(parent, width=12, bg=bg or _bg(parent), bd=0, highlightthickness=0)
        self.command = command
        self.first, self.last = 0.0, 1.0
        self._grab = None
        self._hover = False
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_grab", None))
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))

    def _set_hover(self, on):
        self._hover = on
        self._draw()

    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self._draw()

    def _thumb(self):
        h = self.winfo_height()
        top = self.first * h
        bottom = max(top + 28, self.last * h)
        return top, min(bottom, h)

    def _draw(self):
        self.delete("all")
        if self.last - self.first >= 0.999:
            return
        top, bottom = self._thumb()
        round_rect(self, 3, top + 2, 9, bottom - 2, 3, fill=C["muted"] if (self._hover or self._grab is not None)
                   else C["border2"], outline="")

    def _press(self, e):
        top, bottom = self._thumb()
        if self.last - self.first >= 0.999 or not self.command:
            return
        if top <= e.y <= bottom:
            self._grab = e.y - top
        elif e.y < top:
            self.command("scroll", -1, "pages")
        else:
            self.command("scroll", 1, "pages")

    def _drag(self, e):
        if self._grab is not None and self.command:
            h = max(1, self.winfo_height())
            self.command("moveto", min(max((e.y - self._grab) / h, 0.0), 1.0))


class ScrollFrame(tk.Frame):
    """A vertically scrolling container. Put children in `.inner`."""

    def __init__(self, parent, bg=None):
        bg = bg or _bg(parent)
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, bd=0, highlightthickness=0)
        self.bar = Scrollbar(self, command=self.canvas.yview, bg=bg)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        for w in (self, self.canvas, self.inner):
            w.bind("<Enter>", self._enter, add="+")
            w.bind("<Leave>", self._leave, add="+")

    def _enter(self, _e):
        self.canvas.bind_all("<MouseWheel>", self._wheel)

    def _leave(self, _e):
        x, y = self.winfo_pointerxy()
        if self.winfo_containing(x, y) is None or not str(self.winfo_containing(x, y)).startswith(str(self)):
            self.canvas.unbind_all("<MouseWheel>")

    def _wheel(self, e):
        if self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(-int(e.delta), "units")


class SideItem(tk.Canvas):
    """A row in the Places sidebar: icon and label, with hover and selected states."""

    def __init__(self, parent, text, glyph, command, bg=None):
        self.text, self.glyph, self.command = text, glyph, command
        self.selected = self.hover = False
        super().__init__(parent, height=36, bg=bg or _bg(parent), bd=0, highlightthickness=0,
                         cursor="pointinghand")
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", lambda _e: self._set(hover=True))
        self.bind("<Leave>", lambda _e: self._set(hover=False))
        self.bind("<ButtonRelease-1>", lambda _e: self.command())

    def _set(self, hover=None):
        if hover is not None:
            self.hover = hover
        self._draw()

    def set_selected(self, on):
        if on != self.selected:
            self.selected = on
            self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), 36
        if w < 10:
            return
        if self.selected:
            round_rect(self, 2, 2, w - 2, h - 2, 8, fill=C["accent_soft"], outline="")
        elif self.hover:
            round_rect(self, 2, 2, w - 2, h - 2, 8, fill=C["hover"], outline="")
        icon = C["accent"] if self.selected else C["muted"]
        text = C["accent_soft_text"] if self.selected else C["text"]
        draw_glyph(self, self.glyph, 20, h / 2, 17, icon)
        self.create_text(38, h / 2, text=self.text, anchor="w", font=F["body_b"] if self.selected else F["body"],
                         fill=text, width=max(20, w - 46))


class Switch(tk.Canvas):
    """A small on/off switch with a label."""

    def __init__(self, parent, text, variable, command=None, bg=None):
        self.text, self.var, self.command = text, variable, command
        self.hover = False
        w = F["small"].measure(text) + 54
        super().__init__(parent, width=w, height=28, bg=bg or _bg(parent), bd=0, highlightthickness=0,
                         cursor="pointinghand")
        self.bind("<Button-1>", self._toggle)
        self.bind("<Configure>", lambda _e: self._draw())
        variable.trace_add("write", lambda *_: self._draw())
        self._draw()

    def _toggle(self, _e):
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _draw(self):
        self.delete("all")
        on = bool(self.var.get())
        round_rect(self, 1, 5, 35, 23, 9, fill=C["accent"] if on else C["border2"], outline="")
        x = 26 if on else 10
        self.create_oval(x - 7, 14 - 7, x + 7, 14 + 7, fill=C["on_accent"], outline="")
        self.create_text(44, 14, text=self.text, anchor="w", font=F["small"], fill=C["text2"])


class Progress(tk.Canvas):
    """A determinate progress bar."""

    def __init__(self, parent, length=200, bg=None):
        super().__init__(parent, width=length, height=8, bg=bg or _bg(parent), bd=0, highlightthickness=0)
        self.value, self.maximum = 0.0, 1.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set(self, value, maximum=None):
        self.value = value
        if maximum:
            self.maximum = maximum
        self._draw()

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        if w < 4:
            return
        round_rect(self, 0, 1, w, 7, 3, fill=C["border"], outline="")
        frac = min(max(self.value / (self.maximum or 1), 0.0), 1.0)
        if frac > 0:
            round_rect(self, 0, 1, max(6, w * frac), 7, 3, fill=C["accent"], outline="")


class TransferBar(tk.Canvas):
    """A thick progress bar like a download manager's: the fill glides to its value, a soft highlight
    sweeps along it while data is moving, and it slides back and forth when the size isn't known.

    modes: idle (empty track), running (accent), paused (amber), done (green), failed (red),
    cancelled (grey). Pass fraction=None while running for the "size unknown" animation.
    """

    COLOURS = {"running": "accent", "paused": "warning", "done": "success", "failed": "danger"}

    def __init__(self, parent, height=12, bg=None):
        super().__init__(parent, height=height, bg=bg or _bg(parent), bd=0, highlightthickness=0)
        self._h = height
        self.target, self.shown, self.mode, self.unknown = 0.0, 0.0, "idle", False
        self._phase, self._job = 0.0, None
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Destroy>", lambda e: self._stop() if e.widget is self else None)

    def update_state(self, fraction, mode):
        self.mode = mode
        self.unknown = fraction is None and mode == "running"
        self.target = 0.0 if fraction is None else min(max(fraction, 0.0), 1.0)
        if mode in ("idle",):
            self.shown = 0.0
        if mode in ("done",):
            self.target = 1.0
        self._kick()

    def _animating(self):
        return (self.mode == "running" or abs(self.target - self.shown) > 0.001)

    def _kick(self):
        if self._job is None:
            self._job = self.after(33, self._step)
        self._draw()

    def _stop(self):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _step(self):
        self._job = None
        diff = self.target - self.shown
        self.shown = self.target if abs(diff) < 0.002 else self.shown + diff * 0.2
        self._phase = (self._phase + 0.018) % 1.0
        self._draw()
        if self._animating() and self.winfo_exists():
            self._job = self.after(33, self._step)

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self._h
        if w < 8:
            return
        r = h / 2
        round_rect(self, 0, 0, w, h, r, fill=blend(C["border"], C["surface"], 0.25), outline="")
        if self.mode == "idle":
            return
        colour = C[self.COLOURS.get(self.mode, "accent")] if self.mode != "cancelled" else C["muted"]
        if self.unknown:                                   # size unknown: a segment sliding across
            seg = w * 0.3
            x0 = -seg + (w + seg) * self._phase
            a, b = max(0, x0), min(w, x0 + seg)
            if b - a > 2:
                round_rect(self, a, 0, b, h, r, fill=colour, outline="")
            return
        fw = max(h, w * self.shown) if self.shown > 0.001 or self.mode == "done" else 0
        if fw <= 0:
            return
        round_rect(self, 0, 0, fw, h, r, fill=colour, outline="")
        if self.mode == "running" and fw > h * 3:          # highlight sweeping over the fill
            band = h * 5
            x0 = -band + (fw + band) * self._phase
            a, b = max(r, x0), min(fw - r, x0 + band)
            if b - a > 3:
                layers = 9                                   # stacked from wide and faint to narrow and bright
                for i in range(layers):
                    inset = (b - a) * 0.46 * i / layers
                    self.create_rectangle(a + inset, 1, b - inset, h - 1, outline="",
                                          fill=blend(colour, "#FFFFFF", 0.05 + 0.34 * (i + 1) / layers))


class UsageBar(tk.Canvas):
    """Shows how full a storage volume is."""

    def __init__(self, parent, width=110, bg=None):
        super().__init__(parent, width=width, height=6, bg=bg or _bg(parent), bd=0, highlightthickness=0)
        self.frac = 0.0
        self.bar_width = width

    def set(self, used_fraction):
        self.frac = min(max(used_fraction, 0.0), 1.0)
        self.delete("all")
        round_rect(self, 0, 0, self.bar_width, 6, 3, fill=C["border"], outline="")
        if self.frac > 0:
            colour = C["danger"] if self.frac > 0.92 else C["warning"] if self.frac > 0.8 else C["accent"]
            round_rect(self, 0, 0, max(6, self.bar_width * self.frac), 6, 3, fill=colour, outline="")

    def clear(self):
        self.delete("all")


class RoundedBox(tk.Frame):
    """A rounded input box. Children go in `.inner`; the border turns blue while `set_focus(True)`."""

    def __init__(self, parent, height=38, radius=9):
        outer = _bg(parent)
        super().__init__(parent, bg=outer, height=height, bd=0, highlightthickness=0)
        self.radius, self.focused = radius, False
        self.bgc = tk.Canvas(self, bg=outer, bd=0, highlightthickness=0)
        self.bgc.place(x=0, y=0, relwidth=1, relheight=1)
        self.inner = tk.Frame(self, bg=C["surface"], bd=0, highlightthickness=0)
        self.inner.place(x=4, y=4, relwidth=1, relheight=1, width=-8, height=-8)
        self.bgc.bind("<Configure>", lambda _e: self._paint())

    def set_focus(self, on):
        self.focused = on
        self._paint()

    def _paint(self):
        w, h = self.bgc.winfo_width(), self.bgc.winfo_height()
        if w < 10:
            return
        self.bgc.delete("all")
        bordered_rect(self.bgc, 1, 1, w - 2, h - 2, self.radius, C["surface"],
                      C["accent"] if self.focused else C["border2"], bw=2 if self.focused else 1)


class Field(RoundedBox):
    """A text field with an optional leading icon and clear button and a placeholder."""

    def __init__(self, parent, placeholder="", glyph=None, font=None, mono=False, on_change=None,
                 on_submit=None, on_escape=None, clearable=False, bg=None):
        super().__init__(parent, height=38)
        self.placeholder, self.on_change = placeholder, on_change
        self.on_submit, self.on_escape = on_submit, on_escape
        self._ph = False
        self._mute = False
        self.var = tk.StringVar()
        self._font = font or (F["mono"] if mono else F["body"])
        host = self.inner
        if glyph:
            icon = tk.Canvas(host, width=28, height=28, bg=C["surface"], bd=0, highlightthickness=0)
            draw_glyph(icon, glyph, 15, 14, 16, C["muted"])
            icon.pack(side="left")
        self.entry = tk.Entry(host, textvariable=self.var, font=self._font, bd=0, highlightthickness=0,
                              bg=C["surface"], fg=C["text"], insertbackground=C["text"], relief="flat",
                              selectbackground=C["select"], selectforeground=C["text"])
        self.entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0 if glyph else 8, 2))
        self.clear_btn = None
        if clearable:
            self.clear_btn = Btn(host, glyph="x", kind="ghost", size="sm", bg=C["surface"], tip="Clear")
            self.clear_btn._command = self.clear
        self.entry.bind("<FocusIn>", self._focus_in)
        self.entry.bind("<FocusOut>", self._focus_out)
        self.entry.bind("<Return>", lambda _e: self.on_submit and self.on_submit())
        self.entry.bind("<Escape>", lambda _e: self.on_escape and self.on_escape())
        self.var.trace_add("write", self._changed)
        self._show_placeholder()

    def _sync_clear(self):
        if self.clear_btn:
            if self.var.get() and not self._ph:
                self.clear_btn.pack(side="right", padx=(0, 2))
            else:
                self.clear_btn.pack_forget()

    def _changed(self, *_):
        if self._ph or self._mute:
            return
        self._sync_clear()
        if self.on_change:
            self.on_change()

    def _show_placeholder(self):
        if self.placeholder and not self.var.get():
            self._ph = True
            self.var.set(self.placeholder)
            self.entry.configure(fg=C["muted"])

    def _hide_placeholder(self):
        if self._ph:
            self._ph = False
            self.var.set("")
            self.entry.configure(fg=C["text"])

    def _focus_in(self, _e):
        self._hide_placeholder()
        self.set_focus(True)

    def _focus_out(self, _e):
        self._show_placeholder()
        self.set_focus(False)

    @property
    def text(self):
        return "" if self._ph else self.var.get().strip()

    def set_text(self, text, notify=True):
        self._hide_placeholder()
        self._mute = not notify
        self.var.set(text)
        self._mute = False
        self._sync_clear()
        if not text and self.entry is not self.focus_get():
            self._show_placeholder()
        elif notify and self.on_change:
            self.on_change()

    def clear(self):
        self.set_text("", notify=False)
        if self.on_change:
            self.on_change()

    def focus(self):
        self.entry.focus_set()


class PathBar(RoundedBox):
    """Clickable breadcrumbs. Click empty space (or the pencil) to type a path instead."""

    def __init__(self, parent, on_navigate):
        super().__init__(parent, height=38)
        self.on_navigate = on_navigate
        self.crumbs, self.path = [], ""
        self.editing = False
        self.var = tk.StringVar()
        self.edit_btn = Btn(self.inner, glyph="edit", kind="ghost", size="sm", bg=C["surface"], tip="Type a path  ⌘L")
        self.edit_btn._command = self.start_edit
        self.edit_btn.pack(side="right", padx=(0, 3))
        self.holder = tk.Frame(self.inner, bg=C["surface"])
        self.holder.pack(side="left", fill="both", expand=True, padx=(4, 0))
        self.entry = tk.Entry(self.inner, textvariable=self.var, font=F["mono"], bd=0, highlightthickness=0,
                              bg=C["surface"], fg=C["text"], insertbackground=C["text"], relief="flat",
                              selectbackground=C["select"], selectforeground=C["text"])
        self.entry.bind("<Return>", self._submit)
        self.entry.bind("<Escape>", lambda _e: self.stop_edit())
        self.entry.bind("<FocusOut>", lambda _e: self.stop_edit())
        for w in (self.inner, self.holder):
            w.bind("<Button-1>", lambda _e: self.start_edit())
        self.holder.bind("<Configure>", lambda _e: self._layout(), add="+")

    def set(self, crumbs, path):
        self.crumbs, self.path = crumbs, path
        self.var.set(path)
        self._layout()

    def start_edit(self):
        if self.editing:
            return
        self.editing = True
        self.holder.pack_forget()
        self.entry.pack(side="left", fill="x", expand=True, padx=(12, 4), ipady=6)
        self.set_focus(True)
        self.var.set(self.path)
        self.entry.focus_set()
        self.entry.select_range(0, "end")
        self.entry.icursor("end")

    def stop_edit(self):
        if not self.editing:
            return
        self.editing = False
        self.entry.pack_forget()
        self.holder.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self.set_focus(False)
        self._layout()

    def _submit(self, _e):
        target = self.var.get().strip()
        self.stop_edit()
        if target:
            self.on_navigate(target)

    # ----- breadcrumb layout -----

    def _layout(self):
        for child in self.holder.winfo_children():
            child.destroy()
        if not self.crumbs:
            return
        avail = max(60, self.holder.winfo_width() - 8)
        font, bold = F["body"], F["body_b"]
        last = len(self.crumbs) - 1

        def width_of(i, crumb):
            f = bold if i == last else font
            return f.measure(crumb[0]) + 16 + (22 if crumb[2] else 0) + 18

        widths = [width_of(i, c) for i, c in enumerate(self.crumbs)]
        start, used = last, widths[last]
        while start > 0 and used + widths[start - 1] <= avail - 40:
            start -= 1
            used += widths[start]
        shown = list(range(start, last + 1))
        if start > 0:
            self._crumb("…", self.crumbs[start - 1][1], None, False, f"Show {self.crumbs[start - 1][0]}")
            self._sep()
        for n, i in enumerate(shown):
            label, full, glyph = self.crumbs[i]
            self._crumb(label, full, glyph, i == last)
            if i != last:
                self._sep()

    def _sep(self):
        tk.Label(self.holder, text="›", font=F["body"], fg=C["muted"], bg=C["surface"]).pack(side="left")

    def _crumb(self, label, full, glyph, is_last, tip=None):
        box = tk.Frame(self.holder, bg=C["surface"], cursor="pointinghand")
        box.pack(side="left", pady=4)
        parts = []
        if glyph:
            icon = tk.Canvas(box, width=22, height=24, bg=C["surface"], bd=0, highlightthickness=0)
            draw_glyph(icon, glyph, 12, 12, 16, C["accent"] if is_last else C["muted"])
            icon.pack(side="left", padx=(4, 0))
            parts.append(icon)
        text = tk.Label(box, text=label, font=F["body_b"] if is_last else F["body"],
                        fg=C["text"] if is_last else C["text2"], bg=C["surface"], padx=6)
        text.pack(side="left")
        parts += [box, text]

        def paint(bg):
            for w in parts:
                w.configure(bg=bg)
        for w in parts:
            w.bind("<Enter>", lambda _e: paint(C["hover"]))
            w.bind("<Leave>", lambda _e: paint(C["surface"]))
            w.bind("<Button-1>", lambda _e, p=full: self.on_navigate(p))


class Spinner(tk.Canvas):
    """An animated ring: shows that something is loading and the app has not frozen."""

    def __init__(self, parent, size=48, bg=None, thickness=4):
        super().__init__(parent, width=size, height=size, bg=bg or _bg(parent), bd=0, highlightthickness=0)
        self.size, self.thick = size, thickness
        self.angle = 0.0
        self._job = None
        self.bind("<Destroy>", lambda _e: self.stop())
        self._draw()

    def start(self):
        if self._job is None:
            self._job = self.after(16, self._tick)

    def stop(self):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _tick(self):
        self.angle = (self.angle + 9) % 360          # one turn in about 0.65 s
        self._draw()
        self._job = self.after(16, self._tick)

    def _draw(self):
        self.delete("all")
        pad = self.thick / 2 + 1
        box = (pad, pad, self.size - pad, self.size - pad)
        self.create_oval(*box, outline=C["border"], width=self.thick)
        self.create_arc(*box, start=-self.angle, extent=105, style="arc", outline=C["accent"], width=self.thick)


class LoadingOverlay(tk.Frame):
    """Covers a list while a folder loads: a spinner, what is being opened, reassurance when it takes
    long, and a Cancel button.

    It is created once, kept in place underneath its siblings and only raised or lowered. Widgets that
    are mapped for the first time flash black for a moment on macOS, so nothing here is ever created,
    packed or placed again after start-up.
    """

    HINTS = ((2.5, "Still loading. This folder has a lot of items."),
             (8.0, "Big folders can take a while over USB. You can cancel and go back."))

    def __init__(self, parent, on_cancel=None, bg=None):
        bg = bg or C["surface"]
        super().__init__(parent, bg=bg)
        self.bg, self.on_cancel = bg, on_cancel
        self._jobs = []
        self.visible = False
        box = tk.Frame(self, bg=bg)
        box.place(relx=0.5, rely=0.40, anchor="center")
        self.spinner = Spinner(box, 52, bg=bg, thickness=5)
        self.spinner.pack()
        self.title = tk.Label(box, font=F["h2"], bg=bg, fg=C["text"], justify="center", wraplength=360)
        self.title.pack(pady=(14, 2))
        self.message = tk.Label(box, font=F["small"], bg=bg, fg=C["muted"], justify="center", wraplength=360)
        self.message.pack()
        self.cancel_btn = Btn(box, text="Cancel", command=self._cancel, size="sm", bg=bg)
        self.cancel_btn.pack(pady=(14, 0))
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lower()

    def _cancel(self):
        if self.on_cancel:
            self.on_cancel()

    def show(self, title, message=""):
        self.hide()
        self.title.configure(text=title)
        self.message.configure(text=message)
        self.visible = True
        self.lift()
        self.spinner.start()
        for seconds, text in self.HINTS:
            self._jobs.append(self.after(int(seconds * 1000), lambda t=text: self.message.configure(text=t)))

    def hide(self):
        for job in self._jobs:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        self._jobs = []
        self.spinner.stop()
        self.visible = False
        self.lower()


class EmptyState(tk.Frame):
    """A centred icon, title and message for empty or waiting views."""

    def __init__(self, parent, bg=None):
        bg = bg or _bg(parent)
        super().__init__(parent, bg=bg)
        self.bg = bg
        self.icon = tk.Canvas(self, width=72, height=72, bg=bg, bd=0, highlightthickness=0)
        self.icon.pack()
        self._spin_job = None
        self._spin_angle = 0.0
        self.bind("<Destroy>", lambda e: self._stop_spin() if e.widget is self else None)
        self.title = tk.Label(self, font=F["h2"], bg=bg, fg=C["text"], justify="center", wraplength=300)
        self.title.pack(pady=(10, 2))
        self.message = tk.Label(self, font=F["small"], bg=bg, fg=C["muted"], justify="center", wraplength=300)
        self.message.pack()
        self.action_holder = tk.Frame(self, bg=bg)
        self.action_holder.pack(pady=(12, 0))
        self.action = None

    def _stop_spin(self):
        if self._spin_job is not None:
            try:
                self.after_cancel(self._spin_job)
            except tk.TclError:
                pass
            self._spin_job = None

    def _spin(self):
        self._spin_angle = (self._spin_angle + 9) % 360
        self.icon.delete("all")
        self.icon.create_oval(10, 10, 62, 62, outline=C["border"], width=5)
        self.icon.create_arc(10, 10, 62, 62, start=-self._spin_angle, extent=105, style="arc",
                             outline=C["accent"], width=5)
        self._spin_job = self.after(16, self._spin)

    def set_loading(self, title, message=""):
        """Show an animated spinner in place of the icon (drawn on the same canvas)."""
        self._stop_spin()
        self.title.configure(text=title)
        self.message.configure(text=message)
        for child in self.action_holder.winfo_children():
            child.destroy()
        self._spin()

    def set(self, glyph, title, message="", action=None, tint=None):
        self._stop_spin()
        self.icon.delete("all")
        self.icon.create_oval(4, 4, 68, 68, fill=C["hover"], outline="")
        draw_glyph(self.icon, glyph, 36, 36, 30, tint or C["muted"], width=2)
        self.title.configure(text=title)
        self.message.configure(text=message)
        for child in self.action_holder.winfo_children():
            child.destroy()
        if action:
            actions = action if isinstance(action, list) else [action]
            for i, (text, command) in enumerate(actions):
                Btn(self.action_holder, text=text, command=command, kind="primary" if i == 0 else "secondary",
                    bg=self.bg).pack(side="left", padx=(0 if i == 0 else 8, 0))

    def set_wrap(self, px):
        self.title.configure(wraplength=px)
        self.message.configure(wraplength=px)


class Divider(tk.Frame):
    def __init__(self, parent, vertical=False, colour=None, bg=None):
        super().__init__(parent, bg=colour or C["border"], width=1 if vertical else 0, height=0 if vertical else 1)


# ---------------------------------------------------------------------------------------------
# Modal text prompt (replaces the plain Tk dialog)
# ---------------------------------------------------------------------------------------------

def ask_text(root, title, message, initial="", ok="Create"):
    """Ask for a line of text. Returns the text, or None if cancelled."""
    result = {"value": None}
    top = tk.Toplevel(root)
    top.title(title)
    top.configure(bg=C["surface"])
    top.transient(root)
    top.resizable(False, False)
    body = tk.Frame(top, bg=C["surface"], padx=24, pady=22)
    body.pack(fill="both", expand=True)
    tk.Label(body, text=title, font=F["h2"], bg=C["surface"], fg=C["text"], anchor="w").pack(fill="x")
    tk.Label(body, text=message, font=F["small"], bg=C["surface"], fg=C["muted"], anchor="w", justify="left",
             wraplength=380).pack(fill="x", pady=(4, 14))
    field = Field(body, font=F["body"])
    field.pack(fill="x")
    field.set_text(initial)
    buttons = tk.Frame(body, bg=C["surface"])
    buttons.pack(fill="x", pady=(18, 0))

    def finish(value):
        result["value"] = value
        top.destroy()
    go = Btn(buttons, text=ok, kind="primary", command=lambda: finish(field.text or None), bg=C["surface"])
    go.pack(side="right")
    Btn(buttons, text="Cancel", command=lambda: finish(None), bg=C["surface"]).pack(side="right", padx=(0, 8))
    field.entry.bind("<Return>", lambda _e: finish(field.text or None))
    top.bind("<Escape>", lambda _e: finish(None))
    top.protocol("WM_DELETE_WINDOW", lambda: finish(None))
    top.update_idletasks()
    w, h = max(460, top.winfo_reqwidth()), top.winfo_reqheight()
    x = root.winfo_rootx() + (root.winfo_width() - w) // 2
    y = root.winfo_rooty() + max(40, (root.winfo_height() - h) // 3)
    top.geometry(f"{w}x{h}+{x}+{y}")
    try:
        top.grab_set()
    except tk.TclError:
        pass
    field.entry.focus_set()
    field.entry.select_range(0, "end")
    root.wait_window(top)
    return result["value"]
