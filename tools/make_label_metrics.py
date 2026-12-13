"""Write src/aem/label_metrics.json: the advance width of every character in
the site's Noto Sans Bold (static/fonts), in em.

The editor uses it to refuse a V2 move-name line that can't fit across the
video even at the smallest text size (see aem.labels). Kerning is left out,
so the estimate is never narrower than what browsers draw.

Run again only if the font files change. Needs fontTools and brotli
(pip install fonttools brotli); the site itself doesn't.
"""

import json
import pathlib

from fontTools.ttLib import TTFont

ROOT = pathlib.Path(__file__).resolve().parent.parent
FONTS = ["noto-sans-700-latin.woff2", "noto-sans-700-latin-ext.woff2"]


def main() -> None:
    advances: dict[str, float] = {}
    for name in FONTS:
        font = TTFont(ROOT / "static" / "fonts" / name)
        upm = font["head"].unitsPerEm
        hmtx = font["hmtx"]
        for code, glyph in font.getBestCmap().items():
            advances.setdefault(chr(code), round(hmtx[glyph][0] / upm, 4))
    out = ROOT / "src" / "aem" / "label_metrics.json"
    out.write_text(json.dumps({"font": "Noto Sans Bold", "advances": dict(sorted(advances.items()))},
                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(advances)} characters -> {out}")


if __name__ == "__main__":
    main()
