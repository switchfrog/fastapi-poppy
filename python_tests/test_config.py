import pytest
from pydantic import ValidationError

from fastapi_poppy import PoppyConfig, Web

ORG = {"name": "Example", "domain": "example.com"}
ISSUER = "https://auth.example.com"
API = {"type": "mcp", "url": "https://example.com/mcp", "description": "Search"}


def test_missing_organization_explains_setup():
    with pytest.raises(ValidationError) as exc:
        PoppyConfig(enabled=False, hosts=["bad"])
    assert [(error["loc"], error["type"]) for error in exc.value.errors()] == [
        (("organization",), "missing"),
        (("hosts", 0), "value_error"),
    ]


def test_web_validates_join_before_installation():
    with pytest.raises(ValidationError, match="unscoped"):
        Web(unscoped=True)
    with pytest.raises(ValidationError, match="disabled"):
        Web(disabled=True, browser_session_endpoint=ISSUER)


@pytest.mark.parametrize(
    "options,field",
    [
        ({"organization": {"name": "Shop"}}, "organization.domain"),
        ({"organization": {**ORG, "name": " "}}, "organization.name"),
        (
            {"organization": {**ORG, "logo_uri": "http://example.com"}},
            "organization.logo_uri",
        ),
        ({"protocol_version": 1.0}, "protocol_version"),
        ({"protocol_version": "1.1"}, "protocol_version"),
        ({"enabled": 1}, "enabled"),
        ({"manage_oauth_route": "false"}, "manage_oauth_route"),
        ({"hosts": "example.com"}, "hosts"),
        ({"web": {"disabled": True}}, "web.disabled"),
        ({"web": {"unscoped": True}}, "web.unscoped"),
        (
            {"web": {"browser_session_endpoint": "/join"}},
            "web.browser_session_endpoint",
        ),
        (
            {"web": {"browser_session_endpoint": ISSUER + "?next"}},
            "web.browser_session_endpoint",
        ),
        (
            {
                "web": {"disabled": True, "browser_session_endpoint": ISSUER},
                "apis": [API],
            },
            "web.disabled",
        ),
        ({"web": {"unscoped": "yes"}}, "web.unscoped"),
        ({"apis": [{**API, "type": "other"}]}, "apis.0.type"),
        ({"apis": [{**API, "url": "https://user@example.com"}]}, "apis.0.url"),
        ({"apis": [{**API, "url": "https://foo..test"}]}, "apis.0.url"),
        ({"apis": [{**API, "description": " "}]}, "apis.0.description"),
        ({"oauth": {}}, "oauth.issuer"),
        ({"oauth": {"issuer": ISSUER, "scopes": {"bad key": "Read"}}}, "oauth.scopes"),
        ({"oauth": {"issuer": ISSUER, "scopes": {"read": " "}}}, "oauth.scopes"),
        (
            {
                "oauth": {
                    "issuer": ISSUER,
                    "scope_hints": {
                        "read": {"changes": "invalid", "personal_data": True}
                    },
                }
            },
            "oauth.scope_hints",
        ),
        (
            {"oauth": {"issuer": ISSUER, "scope_hints": {"read": {"changes": "none"}}}},
            "personal_data",
        ),
        ({"oauth": {"issuer": "https://auth.example.123"}}, "oauth.issuer"),
        ({"oauth": {"issuer": ISSUER + "#fragment"}}, "oauth.issuer"),
        ({"oauth": {"issuer": ISSUER + ":8443:443"}}, "oauth.issuer"),
        ({"oauth": {"issuer": ISSUER, "secret": "hidden"}}, "oauth.secret"),
        ({"oauth": {"issuer": ISSUER, "disabled": 0}}, "oauth.disabled"),
        ({"cache_control": "public\r\nX-Leak: yes"}, "cache_control"),
        ({"cache_control": " "}, "cache_control"),
    ],
)
def test_invalid_options(options, field):
    with pytest.raises(ValidationError, match=field) as exc:
        PoppyConfig.model_validate({"organization": ORG, **options})
    assert "hidden" not in str(exc.value)


@pytest.mark.parametrize("scope", ["", "a b", 'a"b', "a\\b", "café", "a\n"])
def test_scope_tokens(scope):
    with pytest.raises(ValidationError, match="oauth.scopes_supported.0"):
        PoppyConfig(
            organization=ORG, oauth={"issuer": ISSUER, "scopes_supported": [scope]}
        )


@pytest.mark.parametrize(
    "host",
    [
        "",
        "localhost",
        "999.999.999.999",
        "auth.example.123",
        "*.test",
        "foo..test",
        "-a.test",
        "a.test.",
        "example.com:0",
        "a.test:0443",
        "a.test:443",
        "a.test:65536",
        "a.test:8443:443",
        "https://a.test",
        "a.test/",
        "a.test\n",
        "a" * 64 + ".test",
        ("a" * 63 + ".") * 3 + "b" * 62,
    ],
)
def test_invalid_hosts(host):
    with pytest.raises(ValidationError, match="hosts.0"):
        PoppyConfig(organization=ORG, hosts=[host])


def test_guest_api_only():
    config = PoppyConfig(organization=ORG, web={"disabled": True}, apis=[API])
    assert config.oauth is None
