### Task 20: Editorial Blog Template, FAQ Accordions, Card Grid Index & Safe Index Preservation

**Goal:** Upgrade `bridge/template.html`, `bridge/bridge.php`, and `app/branding.py` so published articles and `/blog/index.html` match modern clinic/agency websites (including dark-mode sites like `sparxhaus.com`), while adding an optional `CLINIC_BRIDGE_PRESERVE_INDEX` env flag for sites that already have a custom `/blog/index.html`.

1. **Extract Safe `body_class` in `app/branding.py`:**
   - In `parse_branding_from_html`, capture `<body class="...">` (sanitized against `^[a-zA-Z0-9 _:/-]+$`, stripping any invalid characters) as `"body_class"` in the returned branding dict (default `""`).
   - In `bridge/bridge.php` (`sanitize_branding`) and `bridge/template.html`, sanitize `body_class` and render `<body class="{{BODY_CLASS}}">`.

2. **Editorial Article Layout & FAQ Accordions (`bridge/template.html` + `bridge/bridge.php`):**
   - Upgrade `bridge/template.html` to a clean editorial layout that inherits the cloned site's background/text colors (`color: inherit`, `rgba(128, 128, 128, 0.2)` borders, `--clinic-brand-color` accents) so it looks native on both light and dark websites:
     - Top padding/container (`max-width: 820px; margin: 0 auto; padding: 96px 24px 72px;`)
     - Breadcrumb (`<a href="/blog/">Blog</a> / {{TITLE}}`), `<h1>{{TITLE}}</h1>`, author (`{{AUTHOR_NAME}}`), formatted date (`{{PUBLISHED_DATE}}`), and reading time (`{{READING_TIME}}`)
     - Clean typography for `h2`, `h3`, `p`, `ul`/`ol`, `blockquote`, `table`, and `.blog-img` (`full`, `center`, `left`, `right`)
     - Collapsible FAQ section (`{{FAQ_HTML}}` rendered as `<details class="bt-faq-accordion"><summary>...</summary><div>...</div></details>` whenever `faqs` is non-empty)
   - Keep `{{TITLE}}`, `{{META_DESCRIPTION}}`, `{{CANONICAL_URL}}`, `{{HEAD_ASSETS}}`, `{{HEADER_HTML}}`, `{{FOOTER_HTML}}`, `{{BRAND_COLOR}}`, `{{BODY_HTML}}`, `{{JSON_LD}}` working identically.

3. **Responsive Card Grid `/blog/index.html` & `CLINIC_BRIDGE_PRESERVE_INDEX` (`bridge/bridge.php`):**
   - When `bridge/bridge.php` generates `/blog/index.html`, render a responsive `.bt-grid` card layout (with `{{HEAD_ASSETS}}`, `{{HEADER_HTML}}`, `{{FOOTER_HTML}}`, `{{BODY_CLASS}}` from the latest publish branding if provided) instead of a plain `<ul><li>`.
   - Support optional `CLINIC_BRIDGE_PRESERVE_INDEX=1` env var in `bridge/bridge.php`: when set to `"1"` or `"true"`, `publish`/`update`/`unpublish` still write/remove `/blog/<slug>/index.html` and `.posts_manifest.json` without overwriting an existing `/blog/index.html` or `/blog/sitemap.xml`. (Default remains `"0"`, preserving all existing tests.)

4. **Tests:**
   - Add tests in `tests/test_branding_and_editor.py` covering `body_class` extraction/sanitization, FAQ accordion HTML + reading time rendering in `bridge/template.html`, `.bt-grid` card rendering in `/blog/index.html`, and `CLINIC_BRIDGE_PRESERVE_INDEX=1` preserving a pre-existing `/blog/index.html`.

**Done when:** All existing 127 tests + new Task 20 tests, `ruff`, `mypy`, and `scripts/e2e.ps1` pass.
