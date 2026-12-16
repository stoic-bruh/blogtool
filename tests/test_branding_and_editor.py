from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.branding import (
    DEFAULT_BRAND_COLOR,
    BrandingError,
    fetch_website_html,
    parse_branding_from_html,
)
from app.db.models import Clinic
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from publish.publisher import BridgePublisher, FaqEntry, PublishPayload
from publish.worker import _render_sections_to_html

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")


def _get_session_factory() -> sessionmaker[Session]:
    if not TEST_DB_URL:
        pytest.skip("DATABASE_URL / TEST_DATABASE_URL not set")
    engine = create_db_engine(TEST_DB_URL)
    return create_session_factory(engine)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_parse_branding_from_html_rewrites_urls_strips_scripts_and_extracts_color() -> None:
    sample_html = """
    <!doctype html>
    <html>
      <head>
        <meta name="theme-color" content="#1A5F7A">
        <link rel="stylesheet" href="/assets/site.css">
        <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">
        <style>body { font-family: Inter, sans-serif; }</style>
      </head>
      <body class="dark bg-slate-950 text-white&quot;&gt;&lt;script&gt;">
        <header class="site-header" onclick="evil()">
          <a href="/about"><img src="/img/logo.png" alt="Logo" onerror="alert(1)"></a>
          <script>alert("xss-header")</script>
        </header>
        <main><p>Welcome</p></main>
        <footer class="site-footer">
          <a href="contact.html">Contact</a>
          <script>alert("xss-footer")</script>
        </footer>
      </body>
    </html>
    """
    branding = parse_branding_from_html(sample_html, "https://clinic.example.com/blog/")

    assert branding["brand_color"] == "#1a5f7a"
    assert branding["body_class"] == "dark bg-slate-950 text-whitescript"
    assert '"' not in branding["body_class"]
    assert "<" not in branding["body_class"]
    assert 'href="https://clinic.example.com/assets/site.css"' in branding["head_assets_html"]
    assert "fonts.googleapis.com" in branding["head_assets_html"]
    assert "<style>" in branding["head_assets_html"]

    assert 'href="https://clinic.example.com/about"' in branding["header_html"]
    assert 'src="https://clinic.example.com/img/logo.png"' in branding["header_html"]
    assert "<script>" not in branding["header_html"]
    assert "onclick=" not in branding["header_html"]
    assert "onerror=" not in branding["header_html"]

    assert 'href="https://clinic.example.com/blog/contact.html"' in branding["footer_html"]
    assert "<script>" not in branding["footer_html"]


def test_parse_branding_allowlists_tailwind_cdn_and_config_while_stripping_evil_scripts() -> None:
    sample_html = """
    <!doctype html>
    <html>
      <head>
        <script src="https://cdn.tailwindcss.com?plugins=typography" onload="evil()"></script>
        <script id="tailwind-config">
          tailwind.config = {
            theme: { extend: { colors: { brand: '#ff5500' } } }
          };
        </script>
        <script>alert(1)</script>
        <script src="https://evil.example.com/x.js"></script>
        <script id="tailwind-config">tailwind.config = { x: eval("1") }</script>
      </head>
      <body class="bg-black text-white">
        <header>
          <a href="/">Brand</a>
          <script src="https://cdn.tailwindcss.com"></script>
        </header>
      </body>
    </html>
    """
    branding = parse_branding_from_html(sample_html, "https://agency.example.com/")
    head = branding["head_assets_html"]

    assert '<script src="https://cdn.tailwindcss.com?plugins=typography"></script>' in head
    assert "onload=" not in head
    assert '<script id="tailwind-config">tailwind.config = {' in head
    assert "alert(1)" not in head
    assert "evil.example.com" not in head
    assert 'eval("1")' not in head
    assert "<script" not in branding["header_html"]


def test_parse_branding_nav_fallback_and_default_color() -> None:
    sample_html = """
    <html><head></head><body>
      <nav><a href="/services">Services</a></nav>
    </body></html>
    """
    branding = parse_branding_from_html(sample_html, "https://dental.example.com")
    assert branding["brand_color"] == DEFAULT_BRAND_COLOR
    assert branding["body_class"] == ""
    assert "<nav>" in branding["header_html"]
    assert 'href="https://dental.example.com/services"' in branding["header_html"]
    assert branding["footer_html"] == ""


def test_fetch_website_html_blocks_ssrf_and_non_http_schemes() -> None:
    with pytest.raises(BrandingError, match="non-public IP"):
        fetch_website_html("http://127.0.0.1/admin")

    with pytest.raises(BrandingError, match="non-public IP"):
        fetch_website_html("http://169.254.169.254/latest/meta-data/")

    with pytest.raises(BrandingError, match="Unsupported URL scheme"):
        fetch_website_html("file:///etc/passwd")


def test_render_sections_to_html_allows_safe_figures_and_blocks_xss() -> None:
    sections = [
        {
            "h2": "Stretching Routine",
            "body_markdown": (
                "Start slowly each morning.\n\n"
                '<figure class="blog-img blog-img-center">'
                '<img src="https://cdn.example.com/stretch.jpg" '
                'alt="Back stretch" onerror="alert(1)" />'
                "<figcaption>Back stretch</figcaption>"
                "</figure>\n\n"
                '<img src="javascript:alert(2)" alt="bad" /><script>alert(3)</script>'
            ),
        }
    ]
    rendered = _render_sections_to_html(sections)
    assert "<h2>Stretching Routine</h2>" in rendered
    assert '<figure class="blog-img blog-img-center">' in rendered
    assert 'src="https://cdn.example.com/stretch.jpg"' in rendered
    assert "onerror=" not in rendered
    assert "javascript:" not in rendered
    assert "<script>" not in rendered


def test_admin_clone_branding_endpoint_persists_branding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _get_session_factory()
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "secret-pass")
    monkeypatch.setenv("ADMIN_SESSION_SECRET", "session-secret-123")

    fake_branding = {
        "head_assets_html": '<link rel="stylesheet" href="https://clinic.example.com/site.css">',
        "header_html": '<header><a href="https://clinic.example.com/">Home</a></header>',
        "footer_html": "<footer>Clinic Footer</footer>",
        "brand_color": "#2563eb",
        "body_class": "dark bg-black",
    }

    app = create_app()
    app.state.session_factory = factory
    app.state.branding_cloner = lambda _url: fake_branding
    client = TestClient(app)

    clinic_id = uuid.uuid4()
    with factory() as session:
        clinic = Clinic(
            id=clinic_id,
            name="Brand Test Clinic",
            website="https://clinic.example.com",
            niche="physiotherapy",
            timezone="Asia/Kolkata",
            whatsapp_number="+15551234567",
            whatsapp_consent=True,
            whatsapp_consent_at=datetime.now(UTC),
            bridge_url="https://clinic.example.com/bridge.php",
            bridge_secret_encrypted="encrypted-placeholder",
            profile={
                "services": ["Physiotherapy"],
                "locations": ["Bengaluru"],
                "doctors": ["Dr. Rao"],
                "common_patient_questions": ["Q1", "Q2", "Q3", "Q4", "Q5"],
            },
        )
        session.add(clinic)
        session.commit()

    try:
        login_res = client.post(
            "/admin/login",
            data={"username": "admin", "password": "secret-pass"},
            follow_redirects=False,
        )
        assert login_res.status_code == 303

        edit_page = client.get(f"/admin/clinics/{clinic_id}/edit")
        assert edit_page.status_code == 200
        match = re.search(r'name="csrf_token" value="([^"]+)"', edit_page.text)
        assert match is not None
        csrf_token = match.group(1)

        clone_res = client.post(
            f"/admin/clinics/{clinic_id}/clone-branding",
            data={"csrf_token": csrf_token},
            follow_redirects=False,
        )
        assert clone_res.status_code == 303
        assert "branding_cloned=1" in clone_res.headers["location"]

        with factory() as session:
            refreshed = session.query(Clinic).filter(Clinic.id == clinic_id).one()
            assert isinstance(refreshed.profile, dict)
            assert refreshed.profile.get("branding") == fake_branding
    finally:
        with factory() as session:
            session.query(Clinic).filter(Clinic.id == clinic_id).delete()
            session.commit()


def test_bridge_php_renders_branding_faq_accordions_reading_time_and_grid_index(
    tmp_path: Path,
) -> None:
    php_bin = shutil.which("php")
    if not php_bin:
        pytest.skip("php CLI not available on PATH")

    docroot = tmp_path / "docroot"
    docroot.mkdir()
    shutil.copy2("bridge/bridge.php", docroot / "bridge.php")
    shutil.copy2("bridge/template.html", docroot / "template.html")

    secret = "bridge-branding-test-secret"
    secret_file = tmp_path / "bridge_secret.txt"
    secret_file.write_text(secret, encoding="utf-8")

    clinic_id = uuid.uuid4()
    port = _find_free_port()
    env = os.environ.copy()
    env["CLINIC_BRIDGE_SECRET_FILE"] = str(secret_file)
    env["CLINIC_BRIDGE_CLINIC_ID"] = str(clinic_id)
    env["CLINIC_BRIDGE_STATE_DIR"] = str(tmp_path / "state")

    proc = subprocess.Popen(
        [php_bin, "-S", f"127.0.0.1:{port}", "-t", str(docroot)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(0.5)

    try:
        base_url = f"http://127.0.0.1:{port}"
        publisher = BridgePublisher(
            bridge_url=f"{base_url}/bridge.php",
            bridge_secret=secret,
            clinic_id=clinic_id,
        )
        payload = PublishPayload(
            slug="knee-rehab-guide",
            title="Knee Rehab Guide",
            meta_description="Safe knee rehab exercises.",
            body_html=(
                "<p>Follow these exercises daily for steady knee mobility improvement.</p>"
                '<figure class="blog-img blog-img-center">'
                '<img src="https://cdn.example.com/knee.jpg" '
                'alt="Knee exercise" onerror="alert(1)" />'
                "<figcaption>Knee exercise</figcaption>"
                "</figure>"
                '<img src="javascript:alert(2)" alt="Bad image" />'
            ),
            faqs=[
                FaqEntry(
                    question="How often should I do knee rehab exercises?",
                    answer="Most patients start with 10 minutes once a day.",
                )
            ],
            published_at="2026-12-16T09:00:00+00:00",
            author_name="Apex Physio",
            branding={
                "head_assets_html": (
                    '<link rel="stylesheet" href="https://clinic.example.com/style.css">'
                    '<script src="https://cdn.tailwindcss.com"></script>'
                    '<script id="tailwind-config">'
                    "tailwind.config = { theme: { extend: {} } };</script>"
                    '<script src="https://evil.example.com/x.js"></script>'
                    "<script>alert(9)</script>"
                ),
                "header_html": (
                    '<header class="clinic-hdr">'
                    '<a href="https://clinic.example.com/">Clinic Home</a>'
                    "<script>alert(8)</script></header>"
                ),
                "footer_html": '<footer class="clinic-ftr">All rights reserved</footer>',
                "brand_color": "#1d4ed8",
                "body_class": "dark bg-neutral-950 text-white",
            },
        )
        res = publisher.publish(payload)
        assert res.ok is True

        with urllib.request.urlopen(res.url, timeout=5) as resp:
            page_html = resp.read().decode("utf-8")

        assert '<body class="dark bg-neutral-950 text-white">' in page_html
        assert "--clinic-brand-color: #1d4ed8;" in page_html
        assert 'href="https://clinic.example.com/style.css"' in page_html
        assert '<script src="https://cdn.tailwindcss.com"></script>' in page_html
        assert (
            '<script id="tailwind-config">tailwind.config = { theme: { extend: {} } };</script>'
            in page_html
        )
        assert "evil.example.com" not in page_html
        assert "Clinic Home" in page_html
        assert "All rights reserved" in page_html
        assert "By Apex Physio" in page_html
        assert "Dec 16, 2026" in page_html
        assert "1 min read" in page_html
        assert '<details class="bt-faq-accordion">' in page_html
        assert "<summary>How often should I do knee rehab exercises?</summary>" in page_html
        assert '<figure class="blog-img blog-img-center">' in page_html
        assert 'src="https://cdn.example.com/knee.jpg"' in page_html
        assert "onerror=" not in page_html
        assert "javascript:alert" not in page_html
        assert "alert(8)" not in page_html
        assert "alert(9)" not in page_html

        with urllib.request.urlopen(f"{base_url}/blog/index.html", timeout=5) as idx_resp:
            index_html = idx_resp.read().decode("utf-8")

        assert 'class="bt-grid"' in index_html
        assert 'class="bt-card"' in index_html
        assert "Knee Rehab Guide" in index_html
        assert '<body class="dark bg-neutral-950 text-white">' in index_html
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_bridge_php_preserve_index_does_not_overwrite_custom_index(tmp_path: Path) -> None:
    php_bin = shutil.which("php")
    if not php_bin:
        pytest.skip("php CLI not available on PATH")

    docroot = tmp_path / "docroot"
    blog_dir = docroot / "blog"
    blog_dir.mkdir(parents=True)
    shutil.copy2("bridge/bridge.php", docroot / "bridge.php")
    shutil.copy2("bridge/template.html", docroot / "template.html")

    custom_index = "<!doctype html><html><body><h1>Custom Agency Blog Index</h1></body></html>"
    custom_sitemap = '<?xml version="1.0" encoding="UTF-8"?><urlset><custom/></urlset>'
    (blog_dir / "index.html").write_text(custom_index, encoding="utf-8")
    (blog_dir / "sitemap.xml").write_text(custom_sitemap, encoding="utf-8")

    secret = "bridge-preserve-secret"
    secret_file = tmp_path / "bridge_secret.txt"
    secret_file.write_text(secret, encoding="utf-8")

    clinic_id = uuid.uuid4()
    port = _find_free_port()
    env = os.environ.copy()
    env["CLINIC_BRIDGE_SECRET_FILE"] = str(secret_file)
    env["CLINIC_BRIDGE_CLINIC_ID"] = str(clinic_id)
    env["CLINIC_BRIDGE_STATE_DIR"] = str(tmp_path / "state")
    env["CLINIC_BRIDGE_PRESERVE_INDEX"] = "1"

    proc = subprocess.Popen(
        [php_bin, "-S", f"127.0.0.1:{port}", "-t", str(docroot)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(0.5)

    try:
        base_url = f"http://127.0.0.1:{port}"
        publisher = BridgePublisher(
            bridge_url=f"{base_url}/bridge.php",
            bridge_secret=secret,
            clinic_id=clinic_id,
        )
        res = publisher.publish(
            PublishPayload(
                slug="preserved-index-post",
                title="Preserved Index Post",
                meta_description="Should not overwrite custom index.",
                body_html="<p>Article content here.</p>",
            )
        )
        assert res.ok is True
        assert (blog_dir / "preserved-index-post" / "index.html").is_file()
        assert (blog_dir / "index.html").read_text(encoding="utf-8") == custom_index
        assert (blog_dir / "sitemap.xml").read_text(encoding="utf-8") == custom_sitemap
    finally:
        proc.terminate()
        proc.wait(timeout=5)
