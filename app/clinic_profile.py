from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

BRIDGE_ENCRYPTION_ENV_VAR = "BRIDGE_ENCRYPTION_KEY"

_E164_PATTERN = re.compile(r"^\+[1-9]\d{6,14}$")
_HHMM_24H_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_MAX_LIST_ITEMS = 50


class BridgeEncryptionError(RuntimeError):
    """Raised when bridge secret encryption or decryption fails or key config is invalid."""


def _resolve_fernet_key(key: str | None = None) -> bytes:
    raw_key = key if key is not None else os.environ.get(BRIDGE_ENCRYPTION_ENV_VAR, "")
    normalized = raw_key.strip()
    if not normalized:
        raise BridgeEncryptionError(
            f"Missing or empty {BRIDGE_ENCRYPTION_ENV_VAR} environment variable."
        )
    return normalized.encode("utf-8")


def get_fernet(key: str | None = None) -> Fernet:
    """Build a Fernet instance from an explicit key or BRIDGE_ENCRYPTION_KEY."""
    key_bytes = _resolve_fernet_key(key)
    try:
        return Fernet(key_bytes)
    except (ValueError, TypeError) as exc:
        raise BridgeEncryptionError(f"Invalid Fernet key in {BRIDGE_ENCRYPTION_ENV_VAR}.") from exc


def encrypt_bridge_secret(plaintext: str, key: str | None = None) -> str:
    """Encrypt a plaintext bridge secret using Fernet and return a UTF-8 token string."""
    if not plaintext:
        raise BridgeEncryptionError("Bridge secret plaintext cannot be empty.")
    fernet = get_fernet(key)
    try:
        token = fernet.encrypt(plaintext.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise BridgeEncryptionError("Failed to encrypt bridge secret.") from exc
    return token.decode("utf-8")


def decrypt_bridge_secret(ciphertext: str, key: str | None = None) -> str:
    """Decrypt a Fernet token string back into the plaintext bridge secret."""
    if not ciphertext:
        raise BridgeEncryptionError("Bridge secret ciphertext cannot be empty.")
    fernet = get_fernet(key)
    try:
        plaintext_bytes = fernet.decrypt(ciphertext.encode("utf-8"))
    except InvalidToken as exc:
        raise BridgeEncryptionError(
            "Unable to decrypt bridge secret: invalid token or encryption key."
        ) from exc
    except (ValueError, TypeError) as exc:
        raise BridgeEncryptionError("Failed to decrypt bridge secret.") from exc
    return plaintext_bytes.decode("utf-8")


def _is_timezone_aware(dt: datetime) -> bool:
    return dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None


def _normalize_non_empty_list(values: list[str], field_name: str) -> list[str]:
    cleaned: list[str] = []
    for item in values:
        stripped = item.strip()
        if not stripped:
            raise ValueError(f"{field_name} items must not be blank.")
        cleaned.append(stripped)
    return cleaned


def _validate_iana_timezone(tz_name: str) -> str:
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Invalid IANA timezone: {tz_name}") from exc
    return tz_name


def _validate_whatsapp_number(phone: str | None) -> str | None:
    if phone is None:
        return None
    stripped = phone.strip()
    if not stripped:
        return None
    if not _E164_PATTERN.match(stripped):
        raise ValueError("whatsapp_number must be a valid E.164 number (e.g. +919800000000).")
    return stripped


def _validate_posting_time(value: str) -> str:
    if not _HHMM_24H_PATTERN.match(value):
        raise ValueError("posting_time must be in 24-hour HH:MM format (00:00 to 23:59).")
    return value


class PostingSchedule(BaseModel):
    """Posting cadence, target days, and publication time for a clinic."""

    model_config = ConfigDict(str_strip_whitespace=True)

    posting_frequency: str = Field(min_length=1, max_length=64)
    posting_days: list[str] = Field(min_length=1, max_length=_MAX_LIST_ITEMS)
    posting_time: str = Field(min_length=1, max_length=16)

    @field_validator("posting_days")
    @classmethod
    def _validate_posting_days(cls, value: list[str]) -> list[str]:
        return _normalize_non_empty_list(value, "posting_days")

    @field_validator("posting_time")
    @classmethod
    def _validate_schedule_time(cls, value: str) -> str:
        return _validate_posting_time(value)


class ClinicProfileBase(BaseModel):
    """Core clinic profile fields, editorial rules, consent, and bridge configuration."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    website: str = Field(min_length=1, max_length=512)
    specialty: str = Field(min_length=1, max_length=128)
    niche: str | None = Field(default=None, max_length=128)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    paused: bool = Field(default=False)

    services: list[str] = Field(default_factory=list, max_length=_MAX_LIST_ITEMS)
    locations: list[str] = Field(default_factory=list, max_length=_MAX_LIST_ITEMS)
    doctors: list[str] = Field(default_factory=list, max_length=_MAX_LIST_ITEMS)
    tone: str = Field(default="clear, empathetic, evidence-informed", min_length=1, max_length=255)
    topics_to_include: list[str] = Field(default_factory=list, max_length=_MAX_LIST_ITEMS)
    topics_and_claims_to_avoid: list[str] = Field(default_factory=list, max_length=_MAX_LIST_ITEMS)
    common_patient_questions: list[str] = Field(min_length=5, max_length=5)

    posting_frequency: str = Field(min_length=1, max_length=64)
    posting_days: list[str] = Field(min_length=1, max_length=_MAX_LIST_ITEMS)
    posting_time: str = Field(min_length=1, max_length=16)

    whatsapp_number: str | None = Field(default=None, max_length=32)
    whatsapp_consent: bool = Field(default=False)
    whatsapp_consent_at: datetime | None = Field(default=None)
    notifications_enabled: bool = Field(default=False)

    bridge_url: str | None = Field(default=None, max_length=1024)

    @field_validator(
        "services",
        "locations",
        "doctors",
        "topics_to_include",
        "topics_and_claims_to_avoid",
        "posting_days",
    )
    @classmethod
    def _validate_string_lists(cls, value: list[str], info: Any) -> list[str]:
        return _normalize_non_empty_list(value, str(info.field_name))

    @field_validator("common_patient_questions")
    @classmethod
    def _validate_five_questions(cls, value: list[str]) -> list[str]:
        if len(value) != 5:
            raise ValueError("common_patient_questions must contain exactly 5 questions.")
        return _normalize_non_empty_list(value, "common_patient_questions")

    @field_validator("bridge_url", "niche")
    @classmethod
    def _normalize_optional_str(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None

    @field_validator("whatsapp_number")
    @classmethod
    def _validate_phone(cls, value: str | None) -> str | None:
        return _validate_whatsapp_number(value)

    @field_validator("timezone")
    @classmethod
    def _validate_tz(cls, value: str) -> str:
        return _validate_iana_timezone(value)

    @field_validator("posting_time")
    @classmethod
    def _validate_time(cls, value: str) -> str:
        return _validate_posting_time(value)

    @field_validator("whatsapp_consent_at")
    @classmethod
    def _validate_consent_timestamp_tz(cls, value: datetime | None) -> datetime | None:
        if value is not None and not _is_timezone_aware(value):
            raise ValueError("whatsapp_consent_at must be timezone-aware.")
        return value

    @model_validator(mode="after")
    def _validate_consent_and_notifications(self) -> ClinicProfileBase:
        if self.whatsapp_consent and self.whatsapp_consent_at is None:
            raise ValueError("whatsapp_consent_at is required when whatsapp_consent is True.")
        if self.notifications_enabled:
            if not self.whatsapp_consent:
                raise ValueError(
                    "Cannot enable WhatsApp notifications without recorded whatsapp_consent."
                )
            if self.whatsapp_consent_at is None:
                raise ValueError(
                    "Cannot enable WhatsApp notifications without whatsapp_consent_at timestamp."
                )
            if not self.whatsapp_number:
                raise ValueError("Cannot enable WhatsApp notifications without a whatsapp_number.")
        return self

    @property
    def schedule(self) -> PostingSchedule:
        return PostingSchedule(
            posting_frequency=self.posting_frequency,
            posting_days=list(self.posting_days),
            posting_time=self.posting_time,
        )

    @property
    def effective_niche(self) -> str:
        return self.niche if self.niche else self.specialty

    def to_profile_payload(self) -> dict[str, Any]:
        """Serialize JSONB profile fields stored in Clinic.profile."""
        return {
            "specialty": self.specialty,
            "services": list(self.services),
            "locations": list(self.locations),
            "doctors": list(self.doctors),
            "tone": self.tone,
            "topics_to_include": list(self.topics_to_include),
            "topics_and_claims_to_avoid": list(self.topics_and_claims_to_avoid),
            "common_patient_questions": list(self.common_patient_questions),
            "posting_frequency": self.posting_frequency,
            "posting_days": list(self.posting_days),
            "posting_time": self.posting_time,
            "notifications_enabled": self.notifications_enabled,
        }


class ClinicProfileCreate(ClinicProfileBase):
    """Input schema for creating a clinic profile with an optional SecretStr bridge secret."""

    bridge_secret: SecretStr | None = Field(default=None)

    def encrypt_secret(self, key: str | None = None) -> str | None:
        if self.bridge_secret is None:
            return None
        secret_value = self.bridge_secret.get_secret_value()
        if not secret_value:
            return None
        return encrypt_bridge_secret(secret_value, key=key)


class ClinicProfileUpdate(BaseModel):
    """Update schema for a clinic profile by clinic_id."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    website: str | None = Field(default=None, min_length=1, max_length=512)
    specialty: str | None = Field(default=None, min_length=1, max_length=128)
    niche: str | None = Field(default=None, min_length=1, max_length=128)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    paused: bool | None = Field(default=None)

    services: list[str] | None = Field(default=None, max_length=_MAX_LIST_ITEMS)
    locations: list[str] | None = Field(default=None, max_length=_MAX_LIST_ITEMS)
    doctors: list[str] | None = Field(default=None, max_length=_MAX_LIST_ITEMS)
    tone: str | None = Field(default=None, min_length=1, max_length=255)
    topics_to_include: list[str] | None = Field(default=None, max_length=_MAX_LIST_ITEMS)
    topics_and_claims_to_avoid: list[str] | None = Field(default=None, max_length=_MAX_LIST_ITEMS)
    common_patient_questions: list[str] | None = Field(default=None, min_length=5, max_length=5)

    posting_frequency: str | None = Field(default=None, min_length=1, max_length=64)
    posting_days: list[str] | None = Field(default=None, min_length=1, max_length=_MAX_LIST_ITEMS)
    posting_time: str | None = Field(default=None, min_length=1, max_length=16)

    whatsapp_number: str | None = Field(default=None, max_length=32)
    whatsapp_consent: bool | None = Field(default=None)
    whatsapp_consent_at: datetime | None = Field(default=None)
    notifications_enabled: bool | None = Field(default=None)

    bridge_url: str | None = Field(default=None, max_length=1024)
    bridge_secret: SecretStr | None = Field(default=None)

    @field_validator(
        "services",
        "locations",
        "doctors",
        "topics_to_include",
        "topics_and_claims_to_avoid",
        "posting_days",
    )
    @classmethod
    def _validate_optional_lists(cls, value: list[str] | None, info: Any) -> list[str] | None:
        if value is None:
            return None
        return _normalize_non_empty_list(value, str(info.field_name))

    @field_validator("common_patient_questions")
    @classmethod
    def _validate_optional_five_questions(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) != 5:
            raise ValueError("common_patient_questions must contain exactly 5 questions.")
        return _normalize_non_empty_list(value, "common_patient_questions")

    @field_validator("whatsapp_number")
    @classmethod
    def _validate_optional_phone(cls, value: str | None) -> str | None:
        return _validate_whatsapp_number(value)

    @field_validator("timezone")
    @classmethod
    def _validate_optional_tz(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_iana_timezone(value)

    @field_validator("posting_time")
    @classmethod
    def _validate_optional_time(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_posting_time(value)

    @field_validator("whatsapp_consent_at")
    @classmethod
    def _validate_optional_consent_tz(cls, value: datetime | None) -> datetime | None:
        if value is not None and not _is_timezone_aware(value):
            raise ValueError("whatsapp_consent_at must be timezone-aware.")
        return value


class ClinicProfile(ClinicProfileBase):
    """Read model hydrated from a Clinic ORM record without exposing raw secrets."""

    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True)

    id: UUID
    has_bridge_secret: bool = False

    @classmethod
    def from_clinic_orm(cls, clinic: Any) -> ClinicProfile:
        raw_profile: dict[str, Any] = (
            dict(clinic.profile) if isinstance(clinic.profile, dict) else {}
        )
        specialty_val = raw_profile.get("specialty") or clinic.niche or ""
        posting_days_raw = raw_profile.get("posting_days")
        posting_days = (
            list(posting_days_raw)
            if isinstance(posting_days_raw, list) and posting_days_raw
            else ["Monday"]
        )
        questions_raw = raw_profile.get("common_patient_questions")
        questions = list(questions_raw) if isinstance(questions_raw, list) else []

        return cls(
            id=clinic.id,
            name=clinic.name,
            website=clinic.website,
            specialty=specialty_val,
            niche=clinic.niche,
            timezone=clinic.timezone,
            paused=bool(clinic.paused),
            services=list(raw_profile.get("services") or []),
            locations=list(raw_profile.get("locations") or []),
            doctors=list(raw_profile.get("doctors") or []),
            tone=str(raw_profile.get("tone") or "clear, empathetic, evidence-informed"),
            topics_to_include=list(raw_profile.get("topics_to_include") or []),
            topics_and_claims_to_avoid=list(raw_profile.get("topics_and_claims_to_avoid") or []),
            common_patient_questions=questions,
            posting_frequency=str(raw_profile.get("posting_frequency") or "weekly"),
            posting_days=posting_days,
            posting_time=str(raw_profile.get("posting_time") or "09:00"),
            whatsapp_number=clinic.whatsapp_number,
            whatsapp_consent=bool(clinic.whatsapp_consent),
            whatsapp_consent_at=clinic.whatsapp_consent_at,
            notifications_enabled=bool(raw_profile.get("notifications_enabled", False)),
            bridge_url=clinic.bridge_url,
            has_bridge_secret=bool(clinic.bridge_secret_encrypted),
        )
