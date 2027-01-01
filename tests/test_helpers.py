from app.main import slugify

def test_slugify():
    assert slugify("Example Music Official!") == "example-music-official"

def test_slugify_empty():
    assert slugify("!!!") == "youtube-channel"
