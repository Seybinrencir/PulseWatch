import re

import pytest

pytestmark = pytest.mark.django_db


def html_tag(page: str) -> str:
    match = re.search(r"<html[^>]*>", page)
    assert match
    return match.group(0)


def test_without_cookie_the_page_follows_the_system(client, user):
    page = client.get("/login/").content.decode()

    assert "data-theme" not in html_tag(page)
    assert "data-theme-toggle" in page
    assert "js/theme.js" in page


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_theme_cookie_is_rendered_on_html(client, user, theme):
    client.cookies["theme"] = theme

    page = client.get("/login/").content.decode()

    assert f'data-theme="{theme}"' in html_tag(page)


def test_unknown_theme_cookie_is_ignored(client, user):
    client.cookies["theme"] = '"><script>x</script>'

    page = client.get("/login/").content.decode()

    assert "data-theme" not in html_tag(page)
    assert "<script>x" not in page


def test_toggle_label_is_translated(client, user):
    page = client.get("/login/", headers={"accept-language": "tr"}).content.decode()

    assert "Koyu temaya geç" in page


def test_current_section_is_marked_in_the_menu(client, user):
    client.force_login(user)

    page = client.get("/notifications/").content.decode()

    current = re.findall(r'<a class="nav-link" href="([^"]+)" aria-current="page">', page)
    assert current == ["/notifications/"]
