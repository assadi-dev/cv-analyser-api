from app.main import app


def test_the_api_is_named_after_the_product():
    assert app.title == "MatchCV API"
