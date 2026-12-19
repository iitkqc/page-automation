"""Encode one to three cumulative cards with a short dissolve at each reveal."""

import subprocess
from pathlib import Path

from reel_timing import FPS, Beat


def create_reel(
    cards: list[Path], beats: list[Beat], output: Path, music: str = "assets/audio1.mp3"
) -> None:
    if not 1 <= len(cards) == len(beats) <= 3:
        raise ValueError("A Reel requires a card for every beat")
    transition = 6  # frames, included in the next beat's settling allowance
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-filter_complex_threads", "2"]
    filters = []
    elapsed = 0
    video = "0:v"
    for i, (card, beat) in enumerate(zip(cards, beats, strict=True)):
        # Keep the outgoing card alive through the dissolve without cutting the ending.
        duration = (beat.frames + (transition if i < len(cards) - 1 else 0)) / FPS
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", str(duration), "-i", str(card)]
        if i:
            filters.append(
                f"[{video}][{i}:v]xfade=transition=fade:duration={transition / FPS}:"
                f"offset={elapsed / FPS}[v{i}]"
            )
            video = f"v{i}"
        elapsed += beat.frames

    seconds = elapsed / FPS
    cmd += ["-stream_loop", "-1", "-i", music]
    if filters:
        cmd += ["-filter_complex", ";".join(filters)]
    cmd += [
        "-map",
        f"[{video}]" if filters else video,
        "-map",
        f"{len(cards)}:a:0",
        "-t",
        str(seconds),
        "-map_metadata",
        "-1",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-tune",
        "stillimage",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(FPS),
        "-maxrate",
        "20M",
        "-bufsize",
        "25M",
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-b:a",
        "128k",
        "-af",
        f"afade=t=out:st={seconds - 0.5}:d=0.5",
        "-movflags",
        "+faststart",
        "-use_editlist",
        "0",
        str(output),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
