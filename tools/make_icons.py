"""Render the app (home-screen) icons for every logo style. Run after changing a logo colour:
    python3 tools/make_icons.py        (needs rsvg-convert: apt install librsvg2-bin)
Writes app/static/img/icons/<variant>-{180,192,512,maskable}.png. The colours mirror the
[data-logo] rules in app/static/css/app.css; "auto" and "classic" get a light and a dark variant."""
import pathlib
import shutil
import subprocess
import sys
import tempfile

# variant: (gradient start, gradient end, ink, top stroke, top fill)
VARIANTS = {
    "aurora":        ("#7c3aed", "#0891b2", "#ffffff", "#a5f3fc", "rgba(165,243,252,.3)"),
    "midnight":      ("#1e293b", "#0b1120", "#93c5fd", "#fbbf24", "rgba(251,191,36,.3)"),
    "unifi-proxmox": ("#0a7cff", "#0047c2", "#ffffff", "#ff8a1f", "rgba(255,138,31,.35)"),
    "classic-light": ("#4060f6", "#0fb5a0", "#ffffff", "#ffffff", "none"),
    "classic-dark":  ("#7b93ff", "#2dd4bf", "#ffffff", "#ffffff", "none"),
    "emerald":       ("#10b981", "#047857", "#ffffff", "#d1fae5", "rgba(209,250,229,.3)"),
    "sunset":        ("#f59e0b", "#e11d48", "#ffffff", "#fff7d6", "rgba(255,247,214,.35)"),
    "berry":         ("#db2777", "#6d28d9", "#ffffff", "#fbcfe8", "rgba(251,207,232,.3)"),
}
# name: (pixels, corner radius on a 512 canvas, logo scale). iOS rounds the 180 icon itself;
# the maskable one keeps the logo inside Android's 80 % safe zone.
SIZES = {"180": (180, 0, 13.5), "192": (192, 112, 13.5), "512": (512, 112, 13.5), "maskable": (512, 0, 10)}

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs><linearGradient id="g" x1="0" y1="0" '
       'x2="1" y2="1"><stop offset="0" stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient></defs>'
       '<rect width="512" height="512" rx="{rx}" fill="url(#g)"/><g transform="translate(256 256) scale({sc}) '
       'translate(-12 -12)" fill="none" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
       '<path stroke="{ink}" d="m2 17 10 5 10-5M2 12l10 5 10-5"/><path stroke="{top}" fill="{fill}" '
       'd="m12 2 10 5-10 5L2 7l10-5Z"/></g></svg>')

RSVG = shutil.which("rsvg-convert") or sys.exit("rsvg-convert not found: apt install librsvg2-bin")
out = pathlib.Path(__file__).resolve().parent.parent / "app" / "static" / "img" / "icons"
out.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    for name, (a, b, ink, top, fill) in VARIANTS.items():
        for size, (px, rx, sc) in SIZES.items():
            svg = pathlib.Path(tmp) / f"{name}-{size}.svg"
            svg.write_text(SVG.format(a=a, b=b, ink=ink, top=top, fill=fill, rx=rx, sc=sc))
            args = [RSVG, "-w", str(px), "-h", str(px), str(svg), "-o", str(out / f"{name}-{size}.png")]
            subprocess.run(args, check=True)  # noqa: S603  (fixed tool, arguments built here)
print(f"wrote {len(VARIANTS) * len(SIZES)} icons to {out}")
