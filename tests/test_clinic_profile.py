from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError
from sqlalchemy.orm import Session

from app.clinic_profile import (
    BRIDGE_ENCRYPTION_ENV_VAR,
    BridgeEncryptionError,
    ClinicProfile,
    ClinicProfileCreate,
    ClinicProfileUpdate,
    PostingSchedule,
    decrypt_bridge_secret,
    encrypt_bridge_secret,
)
from app.db.models import Clinic
from app.db.repositories import ClinicRepository


def _valid_five_questions() -> list[str]:
    return [
        "How should I prepare before a fasting blood panel?",
        "When should joint stiffness be evaluated by a specialist?",
        "What side effects warrant calling the clinic after starting therapy?",
        "How long does a typical diagnostic consultation take?",
        "Can I reschedule an appointment within 24 hours?",
    ]


def _make_profile_create(**overrides: object) -> ClinicProfileCreate:
    defaults: dict[str, object] = {
        "name": "Apex Family & Spine Clinic",
        "website": "https://apexclinic.example.com",
        "specialty": "Orthopedics & Rehabilitation",
        "niche": "orthopedics",
        "timezone": "Asia/Kolkata",
        "paused": False,
        "services": ["Physiotherapy", "Sports Injury Rehab", "Joint Care"],
        "locations": ["Indiranagar", "Koramangala"],
        "doctors": ["Dr. Meera Nair", "Dr. Rohan Kulkarni"],
        "tone": "calm, clear, patient-first",
        "topics_to_include": ["posture ergonomics", "gradual return to activity"],
        "topics_and_claims_to_avoid": ["miracle cures", "guaranteed pain elimination"],
        "common_patient_questions": _valid_five_questions(),
        "posting_frequency": "weekly",
        "posting_days": ["Tuesday", "Friday"],
        "posting_time": "10:30",
        "whatsapp_number": "+919800000000",
        "whatsapp_consent": False,
        "whatsapp_consent_at": None,
        "notifications_enabled": False,
        "bridge_url": "https://apexclinic.example.com/wp-json/clinic-bridge/v1/publish",
        "bridge_secret": SecretStr("super-secret-bridge-token-98765"),
    }
    defaults.update(overrides)
    return ClinicProfileCreate(**defaults)  # type: ignore[arg-type]


def test_consent_defaults_to_false_with_none_timestamp() -> None:
    profile = _make_profile_create()
    assert profile.whatsapp_consent is False
    assert profile.whatsapp_consent_at is None
    assert profile.notifications_enabled is False


def test_rejects_notifications_enabled_without_consent_or_timestamp_or_number() -> None:
    with pytest.raises(ValidationError):
        _make_profile_create(
            notifications_enabled=True,
            whatsapp_consent=False,
            whatsapp_consent_at=None,
        )

    consent_time = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        _make_profile_create(
            notifications_enabled=True,
            whatsapp_consent=True,
            whatsapp_consent_at=None,
        )

    with pytest.raises(ValidationError):
        _make_profile_create(
            notifications_enabled=True,
            whatsapp_consent=True,
            whatsapp_consent_at=consent_time,
            whatsapp_number=None,
        )


def test_rejects_consent_without_timezone_aware_timestamp() -> None:
    with pytest.raises(ValidationError):
        _make_profile_create(
            whatsapp_consent=True,
            whatsapp_consent_at=None,
        )

    naive_dt = datetime(2026, 12, 1, 9, 0)
    with pytest.raises(ValidationError):
        _make_profile_create(
            whatsapp_consent=True,
            whatsapp_consent_at=naive_dt,
        )


def test_rejects_fewer_or_more_than_five_common_patient_questions() -> None:
    four_qs = _valid_five_questions()[:4]
    with pytest.raises(ValidationError):
        _make_profile_create(common_patient_questions=four_qs)

    six_qs = [*_valid_five_questions(), "Do you offer evening slots?"]
    with pytest.raises(ValidationError):
        _make_profile_create(common_patient_questions=six_qs)


def test_rejects_invalid_timezone_whatsapp_number_posting_time_and_oversized_string() -> None:
    with pytest.raises(ValidationError):
        _make_profile_create(timezone="Mars/Olympus_Mons")

    with pytest.raises(ValidationError):
        _make_profile_create(whatsapp_number="9800000000")

    with pytest.raises(ValidationError):
        _make_profile_create(whatsapp_number="+0123456789")

    with pytest.raises(ValidationError):
        _make_profile_create(posting_time="25:00")

    with pytest.raises(ValidationError):
        PostingSchedule(
            posting_frequency="weekly",
            posting_days=["Monday"],
            posting_time="9:5",
        )

    with pytest.raises(ValidationError):
        _make_profile_create(name="x" * 256)

    with pytest.raises(ValidationError):
        ClinicProfileUpdate(specialty="y" * 129)


def test_fernet_encryption_roundtrip_preserves_whitespace_and_handles_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv(BRIDGE_ENCRYPTION_ENV_VAR, key)

    plaintext = "  secret-with-leading-and-trailing-spaces  "
    create_model = _make_profile_create(bridge_secret=SecretStr(plaintext))
    encrypted = create_model.encrypt_secret()
    assert encrypted is not None
    assert encrypted != plaintext
    assert plaintext not in encrypted
    assert decrypt_bridge_secret(encrypted) == plaintext

    token = encrypt_bridge_secret("wh_bridge_live_secret_key")
    monkeypatch.delenv(BRIDGE_ENCRYPTION_ENV_VAR, raising=False)
    with pytest.raises(BridgeEncryptionError):
        encrypt_bridge_secret("wh_bridge_live_secret_key")
    with pytest.raises(BridgeEncryptionError):
        decrypt_bridge_secret(token)


def test_persists_encrypted_secret_and_loads_full_profile_by_clinic_id(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv(BRIDGE_ENCRYPTION_ENV_VAR, key)

    plaintext_secret = "clinic-bridge-secret-xyz-123"
    consent_ts = datetime(2026, 12, 10, 8, 15, tzinfo=UTC)
    create_payload = _make_profile_create(
        whatsapp_consent=True,
        whatsapp_consent_at=consent_ts,
        notifications_enabled=True,
        bridge_secret=SecretStr(plaintext_secret),
    )

    with caplog.at_level(logging.INFO):
        logging.getLogger("app.clinic_profile").info("Creating profile for %s", create_payload)
        repo = ClinicRepository(db_session)
        created: ClinicProfile = repo.create_with_profile(create_payload)

    assert plaintext_secret not in caplog.text
    assert plaintext_secret not in repr(create_payload)

    raw_clinic: Clinic | None = db_session.get(Clinic, created.id)
    assert raw_clinic is not None
    assert raw_clinic.bridge_secret_encrypted is not None
    assert raw_clinic.bridge_secret_encrypted != plaintext_secret
    assert plaintext_secret not in raw_clinic.bridge_secret_encrypted
    assert decrypt_bridge_secret(raw_clinic.bridge_secret_encrypted) == plaintext_secret

    loaded = repo.get_profile(created.id)
    assert loaded is not None
    assert loaded.id == created.id
    assert loaded.name == "Apex Family & Spine Clinic"
    assert loaded.website == "https://apexclinic.example.com"
    assert loaded.specialty == "Orthopedics & Rehabilitation"
    assert loaded.services == ["Physiotherapy", "Sports Injury Rehab", "Joint Care"]
    assert loaded.locations == ["Indiranagar", "Koramangala"]
    assert loaded.doctors == ["Dr. Meera Nair", "Dr. Rohan Kulkarni"]
    assert loaded.tone == "calm, clear, patient-first"
    assert loaded.topics_to_include == ["posture ergonomics", "gradual return to activity"]
    assert loaded.topics_and_claims_to_avoid == ["miracle cures", "guaranteed pain elimination"]
    assert len(loaded.common_patient_questions) == 5
    assert loaded.common_patient_questions == _valid_five_questions()
    assert loaded.posting_frequency == "weekly"
    assert loaded.posting_days == ["Tuesday", "Friday"]
    assert loaded.posting_time == "10:30"
    assert loaded.whatsapp_number == "+919800000000"
    assert loaded.whatsapp_consent is True
    assert loaded.whatsapp_consent_at == consent_ts
    assert loaded.notifications_enabled is True
    assert loaded.bridge_url == "https://apexclinic.example.com/wp-json/clinic-bridge/v1/publish"
    assert loaded.has_bridge_secret is True

    updated = repo.update_profile(
        created.id,
        ClinicProfileUpdate(
            tone="warm, direct, evidence-based",
            posting_time="11:00",
        ),
    )
    assert updated.tone == "warm, direct, evidence-based"
    assert updated.posting_time == "11:00"

    assert repo.get_profile(uuid4()) is None
