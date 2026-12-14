import pytest
from django.conf import settings

pytestmark = pytest.mark.django_db


def test_english_is_the_default(client, user):
    response = client.get("/login/")

    assert response["Content-Language"] == "en"
    assert "Log in" in response.content.decode()


def test_browser_language_turkish_is_honoured(client, user):
    response = client.get("/login/", headers={"accept-language": "tr"})

    assert response["Content-Language"] == "tr"
    assert "Giriş yap" in response.content.decode()


def test_language_button_sets_cookie(client, user):
    response = client.post("/i18n/setlang/", {"language": "tr", "next": "/login/"})

    assert response.status_code == 302
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME].value == "tr"
    assert "Giriş yap" in client.get("/login/").content.decode()


def test_language_button_saves_user_preference(client, user):
    client.force_login(user)

    client.post("/i18n/setlang/", {"language": "tr", "next": "/"})

    user.refresh_from_db()
    assert user.language == "tr"


def test_saved_preference_beats_browser_language(client, user):
    user.language = "tr"
    user.save()
    client.force_login(user)

    response = client.get("/", headers={"accept-language": "en"})

    assert response["Content-Language"] == "tr"
    assert "Pano" in response.content.decode()


def test_unknown_language_is_ignored(client, user):
    client.force_login(user)

    client.post("/i18n/setlang/", {"language": "xx", "next": "/"})

    user.refresh_from_db()
    assert user.language == "en"
