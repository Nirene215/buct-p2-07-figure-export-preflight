"""Create a review PNG outside the deliverables directory."""
import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from scripts.media import read_tiff, render


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artwork", type=Path)
    parser.add_argument("preview", type=Path)
    parser.add_argument("--dpi", type=int, default=180)
    args = parser.parse_args()
    path = args.artwork.resolve()
    if args.preview.suffix.lower() != ".png" or args.preview.resolve() == path:
        parser.error("Choose a distinct PNG preview path")
    if path.suffix.lower() in (".tif", ".tiff"):
        _, im = read_tiff(path)
    elif path.suffix.lower() in (".pdf", ".eps"):
        im, _ = render(path, args.dpi)
    else:
        parser.error("Expected TIFF, PDF or EPS")
    args.preview.parent.mkdir(parents=True, exist_ok=True)
    im.convert("RGBA").save(args.preview, format="PNG")


if __name__ == "__main__":
    main()
