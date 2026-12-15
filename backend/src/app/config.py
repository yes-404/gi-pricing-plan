"""Typed configuration (07 §3.8).

FR-446 gives settings a three-layer precedence: **environment variable → workspace
setting → platform default**, and requires the effective value *and its source* to be
visible. FR-447 requires validation at startup — an invalid setting must prevent
startup with a clear message rather than failing at first use, halfway through a job.

The workspace layer is a database read and arrives with the settings table; `SettingSource`
already names it so that adding the layer does not change this module's contract.
"""

from __future__ import annotations

import enum
import os
import re
from typing import Annotated, Any, Literal

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = [
    "ConfigInvalidError",
    "Environment",
    "SettingResolution",
    "SettingSource",
    "Settings",
    "load_anchor_signing_key",
    "load_settings",
]


class Environment(enum.StrEnum):
    """Deployment environment. `prod` carries the strict rules (FR-391)."""

    LOCAL = "local"
    DEV = "dev"
    UAT = "uat"
    PROD = "prod"


class SettingSource(enum.StrEnum):
    """Which layer supplied the effective value (FR-446)."""

    ENVIRONMENT = "environment"
    WORKSPACE = "workspace"
    DEFAULT = "default"


class SettingResolution[T]:
    """An effective value together with the layer it came from.

    Returned rather than a bare value because "why is this setting what it is?" is a
    support question, and answering it from three layers of precedence without a recorded
    source means reading deployment manifests.
    """

    __slots__ = ("key", "source", "value")

    def __init__(self, key: str, value: T, source: SettingSource) -> None:
        self.key = key
        self.value = value
        self.source = source

    def __repr__(self) -> str:
        return (
            f"SettingResolution(key={self.key!r}, value={self.value!r}, source={self.source.value})"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SettingResolution):
            return NotImplemented
        return (self.key, self.value, self.source) == (other.key, other.value, other.source)


_FULL_SHA = re.compile(r"[0-9a-f]{40}")


class ConfigInvalidError(RuntimeError):
    """Configuration is unusable. Raised at startup, never at first use (FR-447).

    Carries the `SETTING_INVALID` code that 07 §5.1 assigns to this module.
    """

    code = "SETTING_INVALID"


def load_anchor_signing_key(pem: SecretStr) -> Ed25519PrivateKey:
    """The Ed25519 private key in `pem` (FR-373 (2)), or `ConfigInvalidError`.

    The one loader: the setting's validator calls it at start-up, and the anchor route calls
    it to sign, so the key that was checked is the key that is used.
    """
    refusal = ConfigInvalidError(
        "GIP_AUDIT_ANCHOR_SIGNING_KEY is set but is not an unencrypted PKCS#8 PEM Ed25519 "
        "private key (FR-373). Generate one with `openssl genpkey -algorithm ed25519`."
    )
    try:
        key = serialization.load_pem_private_key(pem.get_secret_value().encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise refusal from None
    if not isinstance(key, Ed25519PrivateKey):
        raise refusal
    return key


class Settings(BaseSettings):
    """Platform defaults, overridable by environment variable (`GIP_` prefix).

    Every field is typed and constrained, so an unusable value is a startup failure with a
    field-level message rather than an exception raised deep inside a request.
    """

    model_config = SettingsConfigDict(
        env_prefix="GIP_",
        env_file=".env",
        extra="forbid",
        frozen=True,
    )

    environment: Environment = Environment.LOCAL
    service_name: str = "gi-pricing-api"
    version: str = "0.1.0"
    # FR-18: the full commit SHA of the image, so a recorded platform version names exactly
    # one build. `local` is the development marker; `require_startable` refuses it (and any
    # value that is not a full SHA) in dev, uat and prod (RL-1253, DP-S1-1).
    build: str = "local"
    # FR-436 / ADR-710: the one tenant this deployment serves. The database, the blob bucket
    # and the broker each carry a marker that must equal it, or the process refuses to
    # start. `local` is the development default; `require_startable` refuses it (and an
    # empty value) in dev, uat and prod (RL-1253, DP-S1-3).
    tenant_id: str = "local"

    # Postgres holds all metadata, artifacts, the audit log and job records (FR-416).
    #
    # SecretStr because a DSN embeds a password. As a plain `str` it appeared verbatim in
    # `model_dump()`, so any structured log line carrying settings would have published the
    # database credentials — which is exactly what NFR-532 forbids.
    #
    # The application connects as the login role `gip_app_login` (FD-1729): a member of
    # `gip_app`, never an owner or a superuser. Migrations use `migration_database_url`.
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://gip_app_login:gip_app_login@localhost:5432/gipricing"
    )

    # The owner's DSN, read only by `migrations/env.py` and the provisioning script
    # (`GIP_MIGRATION_DATABASE_URL`). Optional: the application never needs it, and
    # migrations refuse to fall back to `database_url`.
    migration_database_url: SecretStr | None = None

    # Redis is the Celery broker and a cache; nothing durable lives here (FR-422).
    # SecretStr for the same reason as `database_url` — a Redis URL can carry a password.
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")

    # S3-compatible blob store: MinIO locally, any S3 in production (FR-418).
    blob_endpoint_url: str = "http://localhost:9000"
    blob_bucket: str = "gip-blobs"
    blob_region: str = "us-east-1"

    # SecretStr, not str: R3 keeps credentials out of logs, artifacts, audit events and
    # API responses. Pydantic renders these as `**********` in every repr and model_dump,
    # so an accidental `log.info("settings", extra={"settings": settings})` cannot leak
    # them — the protection is in the type rather than in remembering.
    blob_access_key: SecretStr = SecretStr("gipricing")
    blob_secret_key: SecretStr = SecretStr("gipricing")

    # FR-373: the Ed25519 key that signs the audit-chain anchor, as an unencrypted PKCS#8 PEM.
    # SecretStr for the reason `blob_secret_key` is (R3): the type keeps the key out of every
    # repr and dump. Unset by default and never required: the anchor is the customer's opt-in,
    # so an unset key starts the platform and the route refuses (503). It moves to `07`
    # FR-424's `secret:` resolution when that backend exists (#1504).
    audit_anchor_signing_key: SecretStr | None = None

    # FR-420: a blob is deletable only when nothing references it *and* it is older
    # than this. Conservative by default — an over-eager GC deletes a dataset.
    blob_gc_grace_days: Annotated[int, Field(ge=1, le=3650)] = 30

    # FR-421: uploads above this size use presigned multipart, so dataset files do not
    # transit the API process.
    blob_multipart_threshold_mb: Annotated[int, Field(ge=1, le=1024)] = 64

    # FR-450 (2026-11-05, FD-1802): the request-body limit on the two upload routes, and on the
    # one route FR-450 names as an exception (a reference-table version load), in MiB.
    # `deploy/lb.conf` and `deploy/frontend.nginx.conf` carry `client_max_body_size` = this
    # default + 1 MiB; raising it here means raising them (a test holds the default to both).
    max_upload_body_mib: Annotated[int, Field(ge=1, le=1024)] = 64

    # FR-450 (amended 2026-12-14): the request-body limit on every other `POST`, `PUT` and
    # `PATCH`, in MiB. At most 64, so the proxies' `client_max_body_size` (64 MiB + 1 MiB)
    # never answers first.
    max_request_body_mib: Annotated[int, Field(ge=1, le=64)] = 1

    # FR-2188 (#2035): what an uploaded workbook may expand to, in total, in MiB. The expanded size
    # and the entry count of the archive are bounded before a reader opens it. The rate-table
    # import has its own lower limit, a constant (`app.data.xlsx_bound`).
    # At most the decompressed-size cap of the compressed formats (`app.data.formats`), 2 GiB.
    upload_xlsx_max_expanded_mib: Annotated[int, Field(ge=1, le=2048)] = 128

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # FR-391 / NFR-461: the platform refuses to start in prod without TLS termination.
    tls_terminated: bool = False

    # OIDC (FR-387). Empty issuer means no identity provider is configured, and every
    # authenticated route then refuses rather than falling back to anything.
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    # The browser flow's client id (FR-394). The API's own verification does not
    # need it, so it is not part of `oidc_configured` — joining it there would refuse
    # an API-only deployment over a value only the SPA uses.
    oidc_client_id: str = ""
    #: How long a fetched JWKS is trusted. Short enough that a rotated signing key is
    #: picked up without a restart; long enough that the IdP is not fetched per request.
    oidc_jwks_ttl_s: Annotated[int, Field(ge=30, le=86400)] = 300

    # Development-only identity, an alternative to OIDC for local work (FR-387, FR-388, FR-389,
    # FR-390).
    #
    # Defaults to False and is refused outright in `uat` and `prod` — see
    # `require_startable`. An endpoint that is open because a flag defaulted the wrong way
    # is the failure this is shaped to prevent: with it off, every authenticated route
    # returns 401 rather than silently trusting a header.
    dev_auth_enabled: bool = False

    # NFR-528 treats a running job with no progress for this long as stalled.
    job_stall_seconds: Annotated[int, Field(gt=0, le=3600)] = 30

    # B, the interval of the deployment switch's reconcile pass (FR-268, FD-1823, SL-1992): how
    # long a process that missed a COMMIT, or an Environment created after start, can go
    # unconverged. `le=30` is NFR-494's "within 30 s of the deploy command", so no value the type
    # accepts breaks it. Also set by tests, through `Settings(...)`, to a second.
    deployment_reconcile_seconds: Annotated[int, Field(ge=1, le=30)] = 10

    # How many hydrated bundles one worker holds (`platform.bundle_slot`, RL-882
    # clause 3). A **count**, never a byte budget: NFR-492 permits a bundle of up to
    # 500 MB including boosters and nothing here measures a hydrated `CompiledBundle`'s
    # footprint, so a byte bound would be an estimate wearing a number's clothes.
    #
    # 1 is the only default that cannot regress a worker's memory against holding none at
    # all; raising it cites a measurement from the latency harness. The ceiling is a typo
    # guard rather than a tuned maximum — at 500 MB a bundle, a fat-fingered value should
    # fail at startup with a field-level message instead of exhausting the worker under
    # load.
    bundle_slot_capacity: Annotated[int, Field(ge=1, le=64)] = 1

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def _database_must_be_async(cls, v: SecretStr | None) -> SecretStr | None:
        """SQLAlchemy picks its driver from the URL scheme.

        A sync driver in an async application does not fail loudly — it blocks the event
        loop, and the symptom is latency under concurrency rather than an error.
        """
        if v is not None and not v.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError(
                "database_url and migration_database_url must use the "
                "postgresql+asyncpg:// scheme; a sync driver blocks the event loop instead "
                "of failing"
            )
        return v

    @field_validator("audit_anchor_signing_key")
    @classmethod
    def _anchor_key_must_load(cls, v: SecretStr | None) -> SecretStr | None:
        """A key that is set must be an Ed25519 private key (FR-373 (2)), or start-up refuses.

        The message names the setting and never the value, and the cause is not chained: the
        loader's own message is not guaranteed to be free of the input.
        """
        if v is not None:
            load_anchor_signing_key(v)
        return v

    def require_startable(self) -> None:
        """Refuse to start when the environment's hard rules are unmet (FR-391)."""
        if self.dev_auth_enabled and self.environment in {
            Environment.UAT,
            Environment.PROD,
        }:
            raise ConfigInvalidError(
                f"dev_auth_enabled must not be set in {self.environment.value}. It trusts "
                "a request header as identity, which would let any caller act as any "
                "principal in any workspace. Configure OIDC (FR-387) instead."
            )
        if self.environment is Environment.PROD and not self.tls_terminated:
            raise ConfigInvalidError(
                "environment=prod requires TLS termination to be configured "
                "(set GIP_TLS_TERMINATED=true once the terminating proxy is in place). "
                "FR-391 / NFR-461: all API traffic is TLS 1.3."
            )
        if self.environment is Environment.PROD and not self.oidc_issuer:
            raise ConfigInvalidError(
                "environment=prod requires an OIDC issuer (FR-387). Without one no "
                "user can authenticate, and starting anyway would present a service that "
                "rejects every request as though it were broken."
            )
        if self.environment is not Environment.LOCAL and not _FULL_SHA.fullmatch(self.build):
            raise ConfigInvalidError(
                f"environment={self.environment.value} requires GIP_BUILD to be the full "
                "40-character lowercase hex commit SHA of the image (FR-18). Any other "
                "value, `local` included, would record the same platform version for "
                "different builds."
            )
        if self.environment is not Environment.LOCAL and self.tenant_id in {"", "local"}:
            raise ConfigInvalidError(
                f"environment={self.environment.value} requires GIP_TENANT_ID to name the "
                "tenant this deployment serves (FR-436). Empty, or the local default "
                "`local`, would bind the deployment's stores to no tenant at all."
            )

    @property
    def setting_overrides(self) -> dict[str, str]:
        """Environment overrides for registry settings, as `GIP_SETTING_<KEY>`.

        Read from the process environment rather than declared as fields: the registry in
        `app.platform.settings` is the list of settings, and duplicating it here would make
        adding one a two-file change with a silent failure mode when only one is done.
        """
        return {k: v for k, v in os.environ.items() if k.startswith("GIP_SETTING_")}

    @property
    def oidc_configured(self) -> bool:
        """True when an identity provider is usable. All three fields or none."""
        return bool(self.oidc_issuer and self.oidc_audience and self.oidc_jwks_url)

    def resolve(self, key: str) -> SettingResolution[Any]:
        """Report a setting's effective value and the layer that supplied it.

        The workspace layer is not yet readable, so a value that differs from the field
        default must have come from the environment.
        """
        if key not in type(self).model_fields:
            raise ConfigInvalidError(f"unknown setting {key!r}")
        value = getattr(self, key)
        default = type(self).model_fields[key].default
        source = SettingSource.DEFAULT if value == default else SettingSource.ENVIRONMENT
        return SettingResolution(key=key, value=value, source=source)


def load_settings(**overrides: Any) -> Settings:
    """Build and validate settings, converting Pydantic's error into a startup failure.

    FR-447 asks for "a clear message rather than failing at first use". A raw
    `ValidationError` names the field but not what the operator should do, so it is
    re-raised as `ConfigInvalidError` with the environment-variable name attached. The error is
    raised `from None`: the chained `ValidationError` prints each failing `input_value` in any
    traceback (FD-1589 row 9, NFR-499), and the lines below keep only each field's `msg`.
    """
    try:
        settings = Settings(**overrides)
    except ValidationError as exc:
        lines = [
            f"  GIP_{'.'.join(str(p) for p in err['loc']).upper()}: {err['msg']}"
            for err in exc.errors()
        ]
        raise ConfigInvalidError(
            "configuration is invalid, refusing to start:\n" + "\n".join(lines)
        ) from None
    settings.require_startable()
    return settings
