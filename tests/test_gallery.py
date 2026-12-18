from app.engines import parse_gallery_dump

GALLERY_DUMP = [
    (2, {"title": "A trip", "username": "ada"}),
    (
        3,
        "https://cdn.example/1.jpg",
        {"extension": "jpg", "width": 10, "height": 20, "num": 1},
    ),
    (3, "https://cdn.example/2.png", {"extension": "png", "num": 2}),
    (-1, {"error": "StopExtraction", "message": "login required"}),
]


def test_parse_gallery_dump_reads_title_author_images_and_error():
    parsed = parse_gallery_dump(GALLERY_DUMP)

    assert parsed.title == "A trip"
    assert parsed.author == "ada"
    assert [item.kind for item in parsed.files] == ["image", "image"]
    assert [item.url for item in parsed.files] == [
        "https://cdn.example/1.jpg",
        "https://cdn.example/2.png",
    ]
    assert "login required" in parsed.errors
