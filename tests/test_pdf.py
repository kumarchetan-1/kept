from PIL import Image

from app.pdfutil import images_to_pdf


def test_images_to_pdf_writes_nontrivial_pdf(tmp_path):
    first = tmp_path / "one.png"
    second = tmp_path / "two.png"
    Image.new("RGB", (10, 20), "red").save(first)
    Image.new("RGB", (12, 8), "blue").save(second)
    dest = tmp_path / "out.pdf"

    images_to_pdf([first, second], dest)

    payload = dest.read_bytes()
    assert dest.exists()
    assert payload.startswith(b"%PDF")
    assert len(payload) > 100
