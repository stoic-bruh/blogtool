### Task 19: Branding Cloner & Visual Post Editor (with Safe Image Support)

**Goal:** Bring the best two features from the user's earlier Blog Studio into our autonomous Python + PHP bridge system, cleanly and securely:

1. **Automatic Website Branding Cloner (`app/branding.py` + Admin UI + `bridge/`):**
   - Add `app/branding.py` with an SSRF-safe HTML fetcher (blocking private/loopback IPs, HTTP/HTTPS only, size-bounded) and `parse_branding_from_html(html: str, base_url: str)` that extracts:
     - `head_assets_html`: `<link rel="stylesheet">` (Google Fonts / stylesheets) and `<style>` blocks, with relative `href`/`src` rewritten to absolute `base_url` URLs.
     - `header_html`: first `<header>...</header>` (or `<nav>...</nav>` fallback), with relative `href`/`src` rewritten to absolute `base_url` URLs and `<script>` tags stripped.
     - `footer_html`: first `<footer>...</footer>`, with relative `href`/`src` rewritten to absolute `base_url` URLs and `<script>` tags stripped.
     - `brand_color`: extracted from `<meta name="theme-color">` or CSS hex variable if valid `#RRGGBB`, else default `#0f766e`.
   - Save extracted branding inside `Clinic.profile["branding"]` (no DB migration needed).
   - Add a **Clone Website Branding** button/action (`POST /admin/clinics/{clinic_id}/clone-branding` with CSRF) on the Edit Clinic page (`app/admin/router.py` & `clinic_form.html`) that fetches `clinic.website` and stores `branding` in `Clinic.profile["branding"]`.
   - Pass optional `branding` (`head_assets_html`, `header_html`, `footer_html`, `brand_color`) in `PublishPayload` (`publish/publisher.py`, `publish/worker.py`) to `bridge/bridge.php` and render it in `bridge/template.html` (falling back cleanly to the default minimal layout when `branding` is absent).

2. **Visual Post Editor & Safe Image Support (`app/admin/templates/` + `bridge/bridge.php`):**
   - Upgrade the pre-publish post editor on `app/admin/templates/post_detail.html` with a lightweight, dependency-free JS toolbar for each section (Bold, Italic, Link, Bullet List, and **Insert Image** prompt for `https://` image URL + Alt Text + alignment `full` / `center` / `left` / `right`), saving clean HTML/Markdown into `post.sections` as before.
   - Update `publish/worker.py` (`_render_sections_to_html`) and `bridge/bridge.php` (`ALLOWED_TAGS` + attribute sanitization) to allow safe `<figure>`, `<figcaption>`, and `<img src="https://..." alt="..." class="...">` (strictly `https://` or `http://` image URLs, no `javascript:` or `onerror=` attributes) so occasional stock images render cleanly inside published blog posts.

3. **Tests:**
   - Add `tests/test_branding_and_editor.py` covering `parse_branding_from_html` (relative URL rewriting, `<script>` stripping, `theme-color`), SSRF protection on branding fetch, `POST /admin/clinics/{clinic_id}/clone-branding`, and `bridge.php` publishing with `branding` + `<img>`/`<figure>` sanitization.

**Done when:** All existing 121 tests + new Task 19 tests, `ruff`, `mypy`, and `scripts/e2e.ps1` pass.
