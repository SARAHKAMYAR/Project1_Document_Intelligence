"""Make docs/demo.gif: a real CLI run on one public CUAD contract, drawn as a terminal.

Usage: python scripts/make_demo_gif.py path/to/contract.pdf
The commands really run (answers come from the cache when present); their real output is drawn.
Needs Pillow, jq and column.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/demo.gif"
FONT_SIZE, PAD, LINE = 15, 18, 22
BG, FG, DIM, PROMPT, OK = (24, 26, 33), (220, 223, 228), (130, 136, 150), (120, 190, 255), (130, 210, 140)
FONT = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", FONT_SIZE) if Path(
    "/System/Library/Fonts/Menlo.ttc").exists() else ImageFont.load_default()


def run(cmd: str, cwd: Path) -> list[str]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))}
    r = subprocess.run(cmd, shell=True, cwd=cwd, env=env, capture_output=True, text=True, executable="/bin/bash")
    if r.returncode:
        sys.exit(f"command failed: {cmd}\n{r.stderr}")
    return r.stdout.rstrip("\n").splitlines()


def frame(lines: list[tuple[str, tuple]], rows: int, width: int) -> Image.Image:
    img = Image.new("RGB", (width, 2 * PAD + 30 + rows * LINE), BG)
    d = ImageDraw.Draw(img)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):      # window buttons
        d.ellipse((PAD + i * 20, 12, PAD + i * 20 + 12, 24), fill=c)
    for i, (text, color) in enumerate(lines):
        d.text((PAD, PAD + 30 + i * LINE), text, font=FONT, fill=color)
    return img


def main() -> None:
    pdf = Path(sys.argv[1]).resolve()
    work = Path(tempfile.mkdtemp())
    shutil.copy(pdf, work / "contract.pdf")
    steps = [
        ("python -m docintel extract contract.pdf -o out",
         f"{sys.executable} -m docintel extract contract.pdf -o out"),
        ("jq -r -f demo_summary.jq out/contract.json | column -t -s $'\\t'",
         f"jq -r -f {ROOT}/scripts/demo_summary.jq out/contract.json | column -t -s $'\\t'"),
        ("jq -c .review out/contract.json", "jq -c .review out/contract.json"),
    ]
    outputs = [run(real, work) for _, real in steps]
    print("\n".join(outputs[0]))
    rows = sum(1 + len(o) for o in outputs) + len(steps)
    every = ["$ " + shown for shown, _ in steps] + [line for o in outputs for line in o]
    width = int(max(FONT.getlength(t) for t in every)) + 2 * PAD

    frames, durations, screen = [], [], []
    def snap(ms):
        frames.append(frame(screen, rows, width)); durations.append(ms)
    for (shown, _), out in zip(steps, outputs):
        for n in range(0, len(shown) + 1, 3):                     # typing
            screen.append(("$ " + shown[:n], PROMPT)); snap(40); screen.pop()
        screen.append(("$ " + shown, PROMPT)); snap(500)
        for line in out:
            screen.append((line, OK if "accepted" in line else FG)); snap(120)
        screen.append(("", FG)); snap(1500)
    durations[-1] = 5000
    pal = [f.convert("P", palette=Image.ADAPTIVE, colors=64) for f in frames]
    pal[0].save(OUT, save_all=True, append_images=pal[1:], duration=durations, loop=0, optimize=True)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(frames)} frames, {OUT.stat().st_size // 1024} KB")
    shutil.rmtree(work)


if __name__ == "__main__":
    main()
