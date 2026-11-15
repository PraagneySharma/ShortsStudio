"""Validate the original user-supplied icon; never replace it with a generated logo."""
from pathlib import Path
from PIL import Image


def main():
    icon = Path(__file__).resolve().parent.parent / "assets" / "shorts_studio.ico"
    if not icon.is_file():
        raise SystemExit("Original Shorts logo missing: " + str(icon))
    with Image.open(icon) as picture:
        if picture.format != "ICO":
            raise SystemExit("Expected the user's .ico logo, not a generated placeholder.")
        print("Using existing Shorts icon:", icon, picture.size)


if __name__ == "__main__":
    main()
