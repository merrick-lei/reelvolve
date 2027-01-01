"""Launch CodeVideoModel with a per-job frame count in its own Python environment."""

import sys
from pathlib import Path


def main():
    # The working directory is the configured CodeVideoModel checkout on the GPU host.
    sys.path.insert(0, str(Path.cwd()))
    import cvm

    frames = int(sys.argv[1])
    if (cvm.WIDTH, cvm.HEIGHT, cvm.FPS) != (960, 544, 24):
        raise RuntimeError("Unsupported CodeVideoModel canvas or frame rate.")
    if not 120 <= frames <= 360 or frames % 17 != 5:
        raise ValueError("Invalid H3 conditioning frame count.")

    # cvm.video imports FRAMES by value. Set it before loading the generation module
    # so the proxy, audio latents and output validator use the same duration.
    cvm.FRAMES = frames
    from inference.generate_video import main as generate

    generate(sys.argv[2:])


if __name__ == "__main__":
    main()
