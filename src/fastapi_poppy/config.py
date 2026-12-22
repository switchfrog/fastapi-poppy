import re
from ipaddress import IPv4Address
from typing import Annotated, Literal, TypeVar

from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_DOMAIN = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")
_HTTP_URL: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)


def without_default_port(value: str) -> str:
    return value.removesuffix(":443") if value.count(":") == 1 else value


def _host(value: str) -> str:
    name, sep, port = value.partition(":")
    if len(name) > 253 or not _DOMAIN.fullmatch(name):
        raise ValueError("Expected a dotted domain like example.com")
    if name.rpartition(".")[2].isdigit():
        IPv4Address(name)
    if sep and (
        not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535 or port == "443"
    ):
        raise ValueError("Use a port from 1 to 65535, omitting the default :443")
    return value.lower()


def _https(value: str) -> str:
    if not value.startswith("https://") or re.search(
        r"[\s\\\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})", value
    ):
        raise ValueError("Expected an absolute HTTPS URL")
    authority = re.split(r"[/?#]", value.removeprefix("https://"), maxsplit=1)[0]
    if "@" in authority:
        raise ValueError("Remove credentials from this public HTTPS URL")
    _HTTP_URL.validate_python(value)
    _host(without_default_port(authority))
    return value


def _base_url(value: str) -> str:
    if "?" in value or "#" in value:
        raise ValueError("Remove the query or fragment from this HTTPS URL")
    return value


def _scope(value: str) -> str:
    if not re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]+", value):
        raise ValueError(
            "Use a nonempty ASCII scope without spaces, quotes or backslashes"
        )
    return value


def _cache_control(value: str) -> str:
    if not re.fullmatch(r"[!-~](?:[ -~]*[!-~])?", value):
        raise ValueError(
            "Use one nonempty printable ASCII header value without surrounding spaces"
        )
    return value


_T = TypeVar("_T")
Array = Annotated[tuple[_T, ...], Field(strict=False)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Host = Annotated[str, AfterValidator(_host)]
Https = Annotated[str, AfterValidator(_https)]
BaseURL = Annotated[Https, AfterValidator(_base_url)]
ScopeToken = Annotated[str, AfterValidator(_scope)]


class _Model(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class Organization(_Model):
    """Public name, default serving domain and optional HTTPS logo."""

    name: Text = Field(description="Public Company display name.")
    domain: Host = Field(
        description="Default serving domain, including a non-default port."
    )
    logo_uri: Https | None = Field(default=None, description="Public HTTPS logo URL.")


class Web(_Model):
    """Signed-out browsing by default. Set unscoped only for full-account browser join."""

    disabled: bool = Field(
        default=False, description="Ask agents to use APIs instead of browsing."
    )
    unscoped: bool = Field(
        default=False, description="Browser sign-in grants full account access."
    )
    browser_session_endpoint: BaseURL | None = Field(
        default=None, description="HTTPS browser join URL, without query or fragment."
    )

    @model_validator(mode="after")
    def _validate_join(self) -> "Web":
        if self.disabled and self.browser_session_endpoint:
            raise ValueError("For web.disabled, remove browser_session_endpoint")
        if self.unscoped and not self.browser_session_endpoint:
            raise ValueError("web.unscoped requires web.browser_session_endpoint")
        return self


class API(_Model):
    """An existing OpenAPI document or MCP endpoint that accepts Poppy-Session."""

    type: Literal["openapi", "mcp"] = Field(description="API protocol.")
    url: Https = Field(description="HTTPS OpenAPI document or MCP server URL.")
    description: Text = Field(description="What the agent can do with this API.")


class ScopeHint(_Model):
    """Most consequential action allowed by a scope (Poppy §4.7)."""

    changes: Literal["none", "reversible", "irreversible"] = Field(
        description="Whether actions change state and can be undone."
    )
    personal_data: bool = Field(
        description="Any action shows or changes personal data."
    )


class OAuth(_Model):
    """Existing issuer identity. Disabling sign-in retains that identity."""

    issuer: BaseURL = Field(description="Exact existing HTTPS issuer identifier.")
    disabled: bool = Field(
        default=False, description="Keep this identity but do not offer sign-in."
    )
    scopes_supported: Array[ScopeToken] | None = Field(
        default=None, description="OAuth scope names in protected resource metadata."
    )
    scopes: dict[ScopeToken, Text] | None = Field(
        default=None, description="Public scope descriptions for agents and users."
    )
    scope_hints: dict[ScopeToken, ScopeHint] | None = Field(
        default=None, description="Consequences of granting each scope."
    )


class PoppyConfig(_Model):
    """Public discovery data and routing policy. Never include credentials."""

    organization: Organization = Field(
        description="Company name, serving domain and optional logo."
    )
    protocol_version: Literal["1.0"] = Field(
        default="1.0", description="Supported Poppy version."
    )
    web: Web = Field(default=Web(), description="Website and browser join policy.")
    apis: Array[API] | None = Field(
        default=None, description="Existing Poppy-aware APIs."
    )
    oauth: OAuth | None = Field(
        default=None, description="Issuer and optional public scope metadata."
    )
    hosts: Array[Host] | None = Field(
        default=None, description="Exact hosts; defaults to the organization domain."
    )
    enabled: bool = Field(
        default=True, description="Serve discovery unless overridden by POPPY_ENABLED."
    )
    manage_oauth_route: bool = Field(
        default=True,
        description="Disable if the app publishes its own RFC 9728 metadata.",
    )
    cache_control: Annotated[str, AfterValidator(_cache_control)] = Field(
        default="public, max-age=3600",
        description="Cache-Control for successful discovery.",
    )

    @model_validator(mode="after")
    def _validate_web(self) -> "PoppyConfig":
        if self.web.disabled and not self.apis:
            raise ValueError("For web.disabled, list at least one API")
        return self
