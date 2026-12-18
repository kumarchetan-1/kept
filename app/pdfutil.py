"""Turn image files into one PDF."""

import img2pdf
from PIL import Image, ImageOps
from pathlib import Path

from app.config import PIL_MAX_PIXELS

Image.MAX_IMAGE_PIXELS = PIL_MAX_PIXELS

_PASSTHROUGH = {".jpg", ".jpeg", ".png"}


def images_to_pdf(paths: list[Path], dest: Path) -> None:
    """Write ``paths`` to ``dest``. JPEG and PNG pass through; other formats become JPEG."""
    if not paths:
        raise ValueError("No images to convert")
    Image.MAX_IMAGE_PIXELS = PIL_MAX_PIXELS
    dest.parent.mkdir(parents=True, exist_ok=True)
    temps: list[Path] = []
    try:
        prepared = _prepare(paths, dest, temps, passthrough=True)
        try:
            payload = img2pdf.convert([str(path) for path in prepared])
        except Exception:
            for temp in temps:
                temp.unlink(missing_ok=True)
            temps.clear()
            prepared = _prepare(paths, dest, temps, passthrough=False)
            payload = img2pdf.convert([str(path) for path in prepared])
        if not isinstance(payload, (bytes, bytearray)):
            raise ValueError("Could not build the PDF")
        dest.write_bytes(payload)
    finally:
        for temp in temps:
            temp.unlink(missing_ok=True)


def _prepare(
    paths: list[Path],
    dest: Path,
    temps: list[Path],
    *,
    passthrough: bool,
) -> list[Path]:
    prepared: list[Path] = []
    for index, path in enumerate(paths):
        suffix = path.suffix.lower()
        if passthrough and suffix in _PASSTHROUGH:
            prepared.append(path)
            continue
        temp = dest.parent / f".pdf-{dest.stem}-{index}.jpg"
        _write_jpeg(path, temp)
        temps.append(temp)
        prepared.append(temp)
    return prepared


def _write_jpeg(source: Path, dest: Path) -> None:
    with Image.open(source) as image:
        transposed = ImageOps.exif_transpose(image)
        if transposed is not None:
            image = transposed
        if getattr(image, "is_animated", False):
            image.seek(0)
        if image.mode == "P":
            image = image.convert("RGBA" if "transparency" in image.info else "RGB")
        if "A" in image.getbands():
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
        image.save(dest, format="JPEG", quality=90)
