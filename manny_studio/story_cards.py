import hashlib
import os
import re
import shutil
import textwrap
from pathlib import Path

from .media_providers import command

PALETTES = (
    ("14233D", "22385C", "78D8F9", "F2F7FF"),
    ("272032", "403349", "F2A36B", "FFF2DD"),
    ("132C24", "24443B", "B1DB91", "F1FAE4"),
)
CARD_SIZES = {"horizontal": (960, 540), "vertical": (540, 960), "square": (540, 540)}


class StoryCards:
    name = "story_card"
    model = "Local illustrated story cards"

    def __init__(self, ffmpeg):
        self.ffmpeg = ffmpeg

    @property
    def configured(self):
        return self.ffmpeg.configured

    def check(self):
        self.ffmpeg.check()

    def render(self, title, panel, style, layout, shot, output):
        self.check()
        width, height = CARD_SIZES[layout]
        accent_index = 0 if "blueprint" in style.casefold() else hashlib.sha256(style.encode()).digest()[0] % len(PALETTES)
        background, surface, accent, ink = PALETTES[accent_index]
        scratch = output.parent
        x, y = width // 12, height // 10
        upper = height // 2
        filters = [
            f"drawbox=x={x}:y={y}:w={width-2*x}:h={height-2*y}:color=0x{surface}:t=fill",
            f"drawbox=x={x}:y={y}:w={width-2*x}:h=4:color=0x{accent}:t=fill",
            f"drawbox=x={x}:y={upper}:w={width-2*x}:h=2:color=0x{accent}@0.7:t=fill",
        ]
        for index in range(5):
            bar = ((index * 3 + shot * 2) % 9 + 4) * width // 45
            filters.append(f"drawbox=x={width-x-bar}:y={y+15+index*8}:w={bar}:h=3:color=0x{accent}@0.42:t=fill")
        body = f"{panel['setting']}\n{panel['action']}"
        windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        fonts = [windows / ("Nirmala.ttf" if re.search(r"[\u0900-\u097f]", title + body) else "arial.ttf"),
                 Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
                 Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
        font = next((path for path in fonts if path.is_file()), None)
        font_option = ""
        if font:
            shutil.copyfile(font, scratch / "type.ttf")
            font_option = "fontfile=type.ttf:"
        for name, content, size, top, color, lines in (
            ("chapter", f"SHOT {shot:02d}  /  {style.upper()}", 17, y + 38, accent, 2),
            ("title", title, 36, y + 91, ink, 3),
            ("description", body, 21, upper + 27, ink, 5),
        ):
            columns = max(12, int((width - 4*x) / (size * 0.65)))
            wrapped = [line for paragraph in content.splitlines() for line in textwrap.wrap(paragraph, columns)]
            if len(wrapped) > lines:
                wrapped[lines - 1] = wrapped[lines - 1].rstrip(".") + "..."
            (scratch / f"{name}.txt").write_text("\n".join(wrapped[:lines]), encoding="utf-8")
            filters.append(f"drawtext={font_option}textfile={name}.txt:expansion=none:"
                           f"x={2*x}:y={top}:fontsize={size}:fontcolor=0x{color}:line_spacing=7")
        command([self.ffmpeg.binary(), "-nostdin", "-y", "-filter_threads", "1", "-f", "lavfi",
                 "-i", f"color=c=0x{background}:s={width}x{height}", "-vf", ",".join(filters),
                 "-frames:v", "1", "-threads", "1", str(output.resolve())], cwd=scratch)
