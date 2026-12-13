"""Tests for Publisher interface, signed BridgePublisher, and bridge.php."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet

from app.clinic_profile import BRIDGE_ENCRYPTION_ENV_VAR
from publish.publisher import (
    BridgeAuthError,
    BridgeHttpError,
    BridgePublisher,
    FaqEntry,
    PublishPayload,
    build_bridge_publisher_for_clinic,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_PHP_PATH = REPO_ROOT / "bridge" / "bridge.php"
TEMPLATE_HTML_PATH = REPO_ROOT / "bridge" / "template.html"


@dataclass(frozen=True)
class _FakeClinicRecord:
    bridge_url: str | None
    bridge_secret_encrypted: str | None


def _find_php_binary() -> str | None:
    env_php = os.environ.get("PHP_BINARY")
    if env_php and Path(env_php).is_file():
        return env_php
    found = shutil.which("php")
    if found:
        return found
    windows_php = Path(r"C:\php\php.exe")
    if windows_php.is_file():
        return str(windows_php)
    return None


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"PHP built-in server did not start on port {port}")


def _compute_canonical_sig(
    secret: str,
    method: str,
    path: str,
    timestamp_str: str,
    nonce: str,
    raw_body: bytes,
) -> str:
    prefix = f"{method.upper()}\n{path}\n{timestamp_str}\n{nonce}\n".encode()
    return hmac.new(secret.encode("utf-8"), prefix + raw_body, hashlib.sha256).hexdigest()


@pytest.fixture()
def php_bridge_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, object]]:
    """Start PHP's built-in server serving bridge.php with out-of-docroot secret."""
    php_bin = _find_php_binary()
    if php_bin is None:
        pytest.skip("PHP CLI binary not found")

    outside_dir = tmp_path / "outside_webroot"
    outside_dir.mkdir()
    secret_file = outside_dir / "bridge_secret.key"
    bridge_secret = "super-secret-clinic-bridge-key-12345"
    secret_file.write_text(bridge_secret, encoding="utf-8")

    nonce_dir = outside_dir / "nonces"
    nonce_dir.mkdir()

    state_dir = outside_dir / "state"
    state_dir.mkdir()

    template_outside = outside_dir / "template.html"
    shutil.copy2(TEMPLATE_HTML_PATH, template_outside)

    docroot = tmp_path / "public_html"
    docroot.mkdir()
    shutil.copy2(BRIDGE_PHP_PATH, docroot / "bridge.php")

    port = _get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    bridge_url = f"{base_url}/bridge.php"

    env = os.environ.copy()
    env["CLINIC_BRIDGE_SECRET_FILE"] = str(secret_file)
    env["CLINIC_BRIDGE_NONCE_DIR"] = str(nonce_dir)
    env["CLINIC_BRIDGE_STATE_DIR"] = str(state_dir)
    env["CLINIC_BRIDGE_DOCROOT"] = str(docroot)
    env["CLINIC_BRIDGE_TEMPLATE"] = str(template_outside)
    env["CLINIC_BRIDGE_BASE_URL"] = base_url

    proc = subprocess.Popen(
        [php_bin, "-S", f"127.0.0.1:{port}", "-t", str(docroot)],
        cwd=str(docroot),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for_server(port)
        yield {
            "bridge_url": bridge_url,
            "base_url": base_url,
            "secret": bridge_secret,
            "docroot": docroot,
            "outside_dir": outside_dir,
            "state_dir": state_dir,
            "env": env,
            "php_bin": php_bin,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def _post_raw_signed(
    url: str,
    raw_body: bytes,
    secret: str,
    timestamp: int | None = None,
    nonce: str = "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    tamper_signature: bool = False,
) -> tuple[int, dict[str, object]]:
    ts_str = str(int(time.time()) if timestamp is None else timestamp)
    parsed_path = urllib.parse.urlparse(url).path or "/"
    sig = _compute_canonical_sig(secret, "POST", parsed_path, ts_str, nonce, raw_body)
    if tamper_signature:
        sig = "0" * len(sig)

    req = urllib.request.Request(
        url,
        data=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature": sig,
            "X-Timestamp": ts_str,
            "X-Nonce": nonce,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw_resp = resp.read().decode("utf-8", errors="replace")
            try:
                parsed: dict[str, object] = json.loads(raw_resp)
            except json.JSONDecodeError:
                parsed = {"raw": raw_resp}
            return resp.getcode(), parsed
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed_err: dict[str, object] = json.loads(body)
        except json.JSONDecodeError:
            parsed_err = {"raw": body}
        return exc.code, parsed_err


def test_publish_update_verify_and_unpublish_flow(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])
    docroot = Path(str(php_bridge_server["docroot"]))
    clinic_id = uuid4()

    publisher = BridgePublisher(
        bridge_url=bridge_url,
        bridge_secret=secret,
        clinic_id=clinic_id,
    )

    payload = PublishPayload(
        slug="knee-pain-relief-guide",
        title="Knee Pain Relief Guide",
        meta_description="Evidence-based exercises for mild knee stiffness.",
        body_html=(
            "<p>Gentle quad sets help.</p>"
            "<script>alert('xss')</script>"
            "<a href='javascript:evil()' onclick='hack()'>Bad Link</a>"
            "<a href='https://example.org/guide'>Safe Link</a>"
        ),
        faqs=[
            FaqEntry(
                question="How often should I do quad sets?",
                answer="Once or twice daily as tolerated.",
            )
        ],
    )

    pub_res = publisher.publish(payload)
    assert pub_res.ok is True
    assert pub_res.slug == "knee-pain-relief-guide"
    assert pub_res.url.endswith("/blog/knee-pain-relief-guide/index.html")

    post_file = docroot / "blog" / "knee-pain-relief-guide" / "index.html"
    assert post_file.is_file()
    html_content = post_file.read_text(encoding="utf-8")
    assert "Knee Pain Relief Guide" in html_content
    assert "Evidence-based exercises for mild knee stiffness." in html_content
    assert "Gentle quad sets help." in html_content
    assert "<script>" not in html_content
    assert "javascript:" not in html_content
    assert "onclick=" not in html_content
    assert "https://example.org/guide" in html_content
    assert 'rel="noopener noreferrer"' in html_content
    assert '"@type":"BlogPosting"' in html_content
    assert '"@type":"FAQPage"' in html_content

    index_html = (docroot / "blog" / "index.html").read_text(encoding="utf-8")
    assert "/blog/knee-pain-relief-guide/index.html" in index_html

    sitemap_xml = (docroot / "blog" / "sitemap.xml").read_text(encoding="utf-8")
    assert "/blog/knee-pain-relief-guide/index.html" in sitemap_xml

    verify_res = publisher.verify("knee-pain-relief-guide")
    assert verify_res.exists is True
    assert verify_res.status_code == 200

    updated_payload = PublishPayload(
        slug="knee-pain-relief-guide",
        title="Updated Knee Pain Relief Guide",
        meta_description="Updated guidance for knee mobility.",
        body_html="<p>Updated physical therapy notes.</p>",
        faqs=[],
    )
    upd_res = publisher.update(updated_payload)
    assert upd_res.ok is True
    updated_html = post_file.read_text(encoding="utf-8")
    assert "Updated Knee Pain Relief Guide" in updated_html
    assert "Updated physical therapy notes." in updated_html
    assert '"@type":"FAQPage"' not in updated_html

    unpub_res = publisher.unpublish("knee-pain-relief-guide")
    assert unpub_res.ok is True
    assert unpub_res.removed is True
    assert not post_file.exists()

    verify_after = publisher.verify("knee-pain-relief-guide")
    assert verify_after.exists is False

    index_after = (docroot / "blog" / "index.html").read_text(encoding="utf-8")
    assert "/blog/knee-pain-relief-guide/index.html" not in index_after
    sitemap_after = (docroot / "blog" / "sitemap.xml").read_text(encoding="utf-8")
    assert "/blog/knee-pain-relief-guide/index.html" not in sitemap_after


def test_rejects_tampered_signature_old_timestamp_and_replayed_nonce(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])

    body = json.dumps(
        {
            "action": "verify",
            "slug": "dental-checkup-tips",
        }
    ).encode("utf-8")

    tampered_status, _ = _post_raw_signed(
        bridge_url,
        body,
        secret,
        nonce="11111111111111112222222222222222",
        tamper_signature=True,
    )
    assert tampered_status == 401

    stale_ts = int(time.time()) - 360
    stale_status, _ = _post_raw_signed(
        bridge_url,
        body,
        secret,
        timestamp=stale_ts,
        nonce="33333333333333334444444444444444",
    )
    assert stale_status == 401

    replay_nonce = "55555555555555556666666666666666"
    first_status, _ = _post_raw_signed(
        bridge_url,
        body,
        secret,
        nonce=replay_nonce,
    )
    assert first_status == 200

    replay_status, _ = _post_raw_signed(
        bridge_url,
        body,
        secret,
        nonce=replay_nonce,
    )
    assert replay_status == 409


def test_rejects_future_timestamp(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])

    body = json.dumps(
        {
            "action": "verify",
            "slug": "dental-checkup-tips",
        }
    ).encode("utf-8")

    future_ts = int(time.time()) + 360
    status, _ = _post_raw_signed(
        bridge_url,
        body,
        secret,
        timestamp=future_ts,
        nonce="77777777777777778888888888888888",
    )
    assert status == 401


def test_rejects_get_method_with_405(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    req = urllib.request.Request(bridge_url, method="GET")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5.0)
    assert exc_info.value.code == 405


def test_unpublish_is_idempotent(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])
    pub = BridgePublisher(bridge_url=bridge_url, bridge_secret=secret)

    first = pub.unpublish("non-existent-post-slug")
    assert first.ok is True
    assert first.removed is True

    second = pub.unpublish("non-existent-post-slug")
    assert second.ok is True
    assert second.removed is True


def test_json_ld_escapes_script_closing_tag(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])
    docroot = Path(str(php_bridge_server["docroot"]))
    pub = BridgePublisher(bridge_url=bridge_url, bridge_secret=secret)

    res = pub.publish(
        PublishPayload(
            slug="json-ld-escape-test",
            title="Title </script><script>alert(1)</script>",
            meta_description="Desc </script>",
            body_html="<p>Safe body.</p>",
        )
    )
    assert res.ok is True

    post_file = docroot / "blog" / "json-ld-escape-test" / "index.html"
    html_content = post_file.read_text(encoding="utf-8")
    assert "</script><script>alert(1)</script>" not in html_content
    assert "\\u003C/script\\u003E" in html_content


def test_enforces_clinic_id_when_configured(
    tmp_path: Path,
) -> None:
    php_bin = _find_php_binary()
    if php_bin is None:
        pytest.skip("PHP CLI binary not found")

    outside_dir = tmp_path / "outside_clinic"
    outside_dir.mkdir()
    secret_file = outside_dir / "bridge_secret.key"
    secret = "super-secret-clinic-bridge-key-12345"
    secret_file.write_text(secret, encoding="utf-8")

    nonce_dir = outside_dir / "nonces"
    nonce_dir.mkdir()
    state_dir = outside_dir / "state"
    state_dir.mkdir()

    docroot = tmp_path / "public_html"
    docroot.mkdir()
    shutil.copy2(BRIDGE_PHP_PATH, docroot / "bridge.php")
    shutil.copy2(TEMPLATE_HTML_PATH, outside_dir / "template.html")

    port = _get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    bridge_url = f"{base_url}/bridge.php"
    expected_clinic_id = uuid4()

    env = os.environ.copy()
    env["CLINIC_BRIDGE_SECRET_FILE"] = str(secret_file)
    env["CLINIC_BRIDGE_NONCE_DIR"] = str(nonce_dir)
    env["CLINIC_BRIDGE_STATE_DIR"] = str(state_dir)
    env["CLINIC_BRIDGE_DOCROOT"] = str(docroot)
    env["CLINIC_BRIDGE_TEMPLATE"] = str(outside_dir / "template.html")
    env["CLINIC_BRIDGE_BASE_URL"] = base_url
    env["CLINIC_BRIDGE_CLINIC_ID"] = str(expected_clinic_id)

    proc = subprocess.Popen(
        [php_bin, "-S", f"127.0.0.1:{port}", "-t", str(docroot)],
        cwd=str(docroot),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for_server(port)

        missing_pub = BridgePublisher(bridge_url=bridge_url, bridge_secret=secret)
        with pytest.raises(BridgeAuthError) as missing_exc:
            missing_pub.verify("valid-clinic-slug")
        assert "403" in str(missing_exc.value)

        wrong_pub = BridgePublisher(
            bridge_url=bridge_url,
            bridge_secret=secret,
            clinic_id=uuid4(),
        )
        with pytest.raises(BridgeAuthError) as wrong_exc:
            wrong_pub.verify("valid-clinic-slug")
        assert "403" in str(wrong_exc.value)

        right_pub = BridgePublisher(
            bridge_url=bridge_url,
            bridge_secret=secret,
            clinic_id=expected_clinic_id,
        )
        ok_res = right_pub.verify("valid-clinic-slug")
        assert ok_res.exists is False
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_rejects_path_traversal_and_invalid_slugs(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])

    for idx, bad_slug in enumerate(
        ["../etc/passwd", "..\\windows\\win.ini", "ab", "UPPERCASE_SLUG", "a" * 81]
    ):
        raw_body = json.dumps(
            {
                "action": "publish",
                "slug": bad_slug,
                "title": "Test",
                "meta_description": "Desc",
                "body_html": "<p>Body</p>",
            }
        ).encode("utf-8")
        status, _ = _post_raw_signed(
            bridge_url,
            raw_body,
            secret,
            nonce=f"abcdef0123456789abcdef012345678{idx}",
        )
        assert status == 400


def test_rejects_oversized_request_body(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])

    huge_html = "<p>" + ("x" * 1_100_000) + "</p>"
    raw_body = json.dumps(
        {
            "action": "publish",
            "slug": "oversized-post-test",
            "title": "Oversized Post",
            "meta_description": "Too big",
            "body_html": huge_html,
        }
    ).encode("utf-8")

    status, _ = _post_raw_signed(
        bridge_url,
        raw_body,
        secret,
        nonce="99999999999999998888888888888888",
    )
    assert status == 413


def test_build_bridge_publisher_for_clinic_decrypts_secret(
    php_bridge_server: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv(BRIDGE_ENCRYPTION_ENV_VAR, key)
    encrypted = Fernet(key.encode("utf-8")).encrypt(secret.encode("utf-8")).decode("utf-8")

    target_clinic_id = uuid4()
    record = _FakeClinicRecord(
        bridge_url=bridge_url,
        bridge_secret_encrypted=encrypted,
    )

    class _FakeRepo:
        def get_by_id(self, clinic_id: UUID) -> _FakeClinicRecord | None:
            if clinic_id == target_clinic_id:
                return record
            return None

    pub = build_bridge_publisher_for_clinic(_FakeRepo(), target_clinic_id)
    res = pub.publish(
        PublishPayload(
            slug="shoulder-mobility-routine",
            title="Shoulder Mobility Routine",
            meta_description="Daily range-of-motion exercises.",
            body_html="<p>Pendulum swings ease tension.</p>",
        )
    )
    assert res.ok is True
    assert res.url.endswith("/blog/shoulder-mobility-routine/index.html")


def test_bridge_publisher_raises_auth_error_on_bad_secret(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    bad_pub = BridgePublisher(
        bridge_url=bridge_url,
        bridge_secret="wrong-secret",
        clinic_id=uuid4(),
    )
    with pytest.raises(BridgeAuthError):
        bad_pub.verify("any-valid-slug")


def test_bridge_publisher_raises_http_error_on_invalid_slug(
    php_bridge_server: dict[str, object],
) -> None:
    bridge_url = str(php_bridge_server["bridge_url"])
    secret = str(php_bridge_server["secret"])
    pub = BridgePublisher(bridge_url=bridge_url, bridge_secret=secret)
    with pytest.raises(BridgeHttpError) as exc_info:
        pub.verify("../bad-slug")
    assert exc_info.value.status_code == 400
