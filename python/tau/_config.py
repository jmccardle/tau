"""Model configuration (D13): a `Config` node names a model; the driver resolves it.

`model_config` and `config_fields` write and read `Config` nodes' `data` (a JSON object core
never reads; glossary: config): `{"model": "<qualified name>"}`, and for a branch's
extensions `{"extensions": {"<name>": {"<option>": value}}}` (D16 section 4). Core's
`config_at` is the nearest `Config` only, so a node holds just what it changes and a reader
folds the walk: the model is the last one named, an option the last one set. `{"model": null}`
**clears the model** (D39, proposed): from that node down no model is set until a later node
names one, and the options are as they were. An **unset** `Config` (`Config(None)`, D39) sets
nothing and starts the fold again: nothing above it counts from there down, and a sample where
nothing below it names a model fails (`Unconfigured`). A new session's root is one. `ModelConfig`
is the resolved model a provider is handed. `read_models` and `check_config` (in
`config_layers`) read the layered files: user, project, CLI overrides.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import cast
from urllib.parse import urlparse

from tau._core import Config


class ConfigError(ValueError):
    """A `Config`'s data that does not name a model, a model that is not in the config, an
    invalid resolved model, a key that cannot be read, or options that do not fit their
    extension: an extension with none, an unknown option, a wrong type, a missing required
    one, or a refusal by the options type's own `__post_init__`."""


class Unconfigured(ConfigError):
    """No model is configured at a node: the nearest unset `Config` on its walk (`node`, D39) has
    no `Config` below it that names one, or (`cleared`) the `Config` at `node` clears the model
    and none below it names one. A sample there fails with it; `/model` sets one."""

    def __init__(self, node: int, *, cleared: bool = False) -> None:
        why = "clears the model" if cleared else "is unset"
        super().__init__(f"no model is configured: the Config at node {node} {why}")
        self.node = node


def configured(read: Callable[[], str]) -> str | None:
    """What `read` gives (a model's name: `cursor.model`, say), or `None` where it raises
    `Unconfigured`: for a reader that has something to do where no model is configured (D39)."""
    try:
        return read()
    except Unconfigured:
        return None


def _text(value: object, key: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"config {key!r} must be a string, not {type(value).__name__}")
    if not value:
        raise ConfigError(f"config {key!r} must not be empty")
    return value


def url_problem(value: str) -> str | None:
    """Why `value` is not an http(s) URL with a host, or `None` if it is one."""
    try:
        url = urlparse(value)
    except ValueError as e:  # `http://[x/v1` and the like
        return f"config 'base_url' is not a valid URL ({e}): {value!r}"
    if url.scheme not in ("http", "https") or not url.netloc:
        return f"config 'base_url' must be an http(s) URL, not {value!r}"
    return None


def _freeze(value: object) -> object:
    """`value` (JSON) with every object read-only and every list a tuple, as a copy."""
    if isinstance(value, Mapping):
        items = cast("Mapping[str, object]", value)
        return MappingProxyType({k: _freeze(v) for k, v in items.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(v) for v in cast("list[object]", value))
    return value


def key_problem(key: str) -> str | None:
    """What keeps `key` from travelling in an HTTP header, or `None`. Never quotes the key."""
    for c in key:
        if c == " ":
            return "contains a space; an API key has none"
        if c.isascii() and not c.isprintable():
            return "contains a control character (a newline, carriage return or NUL?)"
        if not c.isascii():
            return "contains a non-ASCII character (a smart quote?)"
    return None


def _positive(value: object, key: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"config {key!r} must be a positive integer, not {value!r}")


@dataclass(frozen=True)
class ModelConfig:
    """A resolved model: which model to ask, where (`base_url`, optional: a provider that
    needs one says so in its `check`), the *name* of the variable holding its API key,
    `max_tokens` (optional, positive), and `options`: a JSON object only the named provider
    reads, which the config loader never looks inside (D15). `context_window` (optional,
    positive) is the model's context size in tokens: extensions read it (D24); no provider
    does. `sections` holds, per extension name, the JSON object the model's config sets under
    that name (`models.X.usage: {"price": ...}`, D28 section 7): core carries it unread, and
    the extension reads it as its declared `model_options` (`TreeHandle.model_options`). Both
    are deep read-only copies. `images` is whether the model takes images (D30; the model key
    `images`, default false): a tool's images and a walk holding them are refused for a model
    without it. `image_tokens` (optional, positive; the model key `image_tokens`) is the most one
    image costs on this model, as its server caps it (llama.cpp's `--image-max-tokens`, say): the
    image ceiling then uses it instead of its provider's rule (D26 section 7.3; on `anthropic` it
    caps the visual tokens, and Claude's image overhead is added). The driver builds
    it from the catalog at each sample; no node holds it.

    The key itself is never a field: it is read from the environment at sample
    time (`api_key`) and so never reaches a node or the log.
    """

    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    provider: str = "openai"
    literal_api_key: str | None = field(default=None, repr=False)
    max_tokens: int | None = None
    options: Mapping[str, object] = field(default_factory=lambda: {})
    context_window: int | None = None
    sections: Mapping[str, Mapping[str, object]] = field(default_factory=lambda: {})
    images: bool = False
    image_tokens: int | None = None

    def __post_init__(self) -> None:
        _text(self.model, "model")
        if self.base_url is not None:
            problem = url_problem(_text(self.base_url, "base_url"))
            if problem is not None:
                raise ConfigError(problem)
        if self.max_tokens is not None:
            _positive(self.max_tokens, "max_tokens")
        if self.context_window is not None:
            _positive(self.context_window, "context_window")
        if self.image_tokens is not None:
            _positive(self.image_tokens, "image_tokens")
        if not isinstance(self.images, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ConfigError(f"config 'images' must be true or false, not {self.images!r}")
        for name, section in self.sections.items():
            if not isinstance(section, Mapping):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ConfigError(
                    f"config '{name}' (a section) must be an object, not {type(section).__name__}"
                )
        object.__setattr__(self, "sections", _freeze(self.sections))
        if not isinstance(self.options, Mapping):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ConfigError(
                f"config 'options' must be an object, not {type(self.options).__name__}"
            )
        # A deep read-only copy: neither the caller's dict nor the catalog can change under us.
        object.__setattr__(self, "options", _freeze(self.options))
        if self.api_key_env is not None:
            _text(self.api_key_env, "api_key_env")
        _text(self.provider, "provider")
        if self.literal_api_key is not None:
            _text(self.literal_api_key, "api_key")

    def api_key(self, environ: Mapping[str, str]) -> str | None:
        """The key in `environ` named by `api_key_env`; `None` if no variable is named.

        A literal `api_key` from a config file wins. Raises `ConfigError` if a
        variable is named and is unset or empty, or if the key has a character outside
        visible ASCII (it could not travel in an HTTP header). The error never holds the key.
        """
        if self.literal_api_key is not None:
            if (kind := key_problem(self.literal_api_key)) is not None:
                raise ConfigError(f"the literal api_key {kind}")
            return self.literal_api_key
        if self.api_key_env is None:
            return None
        key = environ.get(self.api_key_env)
        if not key:
            raise ConfigError(f"environment variable {self.api_key_env} is not set")
        if (kind := key_problem(key)) is not None:
            raise ConfigError(f"environment variable {self.api_key_env} {kind}")
        return key


def model_config(
    model: str | None = None, extensions: Mapping[str, Mapping[str, object]] | None = None
) -> Config:
    """The `Config` node body that sets `model` (a catalog's qualified name; it holds that name
    and nothing resolved from the file) and/or the options in `extensions`
    (`{"step_limit": {"limit": 10}}`), from this node on, and nothing else. `ConfigError` if
    it sets neither."""
    fields: dict[str, object] = {}
    if model is not None:
        fields["model"] = _text(model, "model")
    if extensions:
        fields["extensions"] = extensions
    if not fields:
        raise ConfigError("a Config node sets a model or some extension options")
    return Config(json.dumps(fields))


@dataclass(frozen=True)
class ConfigFields:
    """What one `Config` node sets: a `model` (qualified name) and/or `extensions` options, and
    whether it `clears_model` (`"model": null`: no model from here down until one is named)."""

    model: str | None
    extensions: Mapping[str, Mapping[str, object]]
    clears_model: bool = False


def config_fields(config: Config) -> ConfigFields:
    """What `config` sets. `"model": null` clears the model (`clears_model`). `ConfigError` for an
    unset config (it sets nothing: a fold starts again there) and for any other shape: not JSON,
    not an object, a key other than `model` and `extensions`, a `model` that is neither `null` nor
    a non-empty string, or `extensions` that are not an object of objects."""
    if config.data is None:
        raise ConfigError("an unset Config sets nothing; a fold starts again at it")
    try:
        data: object = json.loads(config.data)
    except ValueError as e:
        raise ConfigError(f"config data is not JSON: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"config data must be a JSON object, not {type(data).__name__}")
    fields = cast("dict[str, object]", data)
    extra = sorted(str(k) for k in fields if k not in ("model", "extensions"))
    if extra:
        raise ConfigError(
            f'config data holds only "model" and "extensions"; unexpected keys {extra}; '
            "a session from before D13 names no model: append a root with model_config(name)"
        )
    clears = "model" in fields and fields["model"] is None
    model = _text(fields["model"], "model") if "model" in fields and not clears else None
    raw = fields.get("extensions", {})
    if not isinstance(raw, dict):
        raise ConfigError(f"config 'extensions' must be an object, not {type(raw).__name__}")
    extensions: dict[str, Mapping[str, object]] = {}
    for name, options in cast("dict[str, object]", raw).items():
        if not isinstance(options, dict):
            raise ConfigError(
                f"config 'extensions.{name}' must be an object, not {type(options).__name__}"
            )
        extensions[name] = cast("dict[str, object]", options)
    return ConfigFields(model, extensions, clears)
