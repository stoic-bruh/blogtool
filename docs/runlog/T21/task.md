### Task 21: Safe Tailwind CDN & Config Allowlist in Branding Cloner

**Goal:** Support client websites (such as `sparxhaus.com`) that style their header/footer using Tailwind Play CDN (`https://cdn.tailwindcss.com`) and `<script id="tailwind-config">tailwind.config = { ... }</script>` without weakening XSS security against arbitrary `<script>` tags.

1. **`app/branding.py`:**
   - In `_BrandingHTMLParser`, capture:
     - External `<script src="https://cdn.tailwindcss.com...">` tags (strictly `https://cdn.tailwindcss.com` host, no inline body, no `on*` attributes).
     - Inline `<script id="tailwind-config">...</script>` ONLY when its content is strictly `tailwind.config = { ... }` with no `<`, `>`, `;function`, `eval`, or `</script>` injection (or validate/extract the `tailwind.config = {...}` object safely, e.g., balanced braces `{...}` with no `</` substring).
   - Append those allowlisted Tailwind tags into `head_assets_html` in `parse_branding_from_html`, while continuing to strip all other `<script>` tags everywhere (`<head>`, `<header>`, `<nav>`, `<footer>`).

2. **`bridge/bridge.php`:**
   - In `sanitize_branding_fragment($html, true)` (when `$allowHeadTags === true`), preserve ONLY:
     - `<script src="https://cdn.tailwindcss.com...">` (verified host `cdn.tailwindcss.com`, `https://` scheme, empty text content)
     - `<script id="tailwind-config">` whose text content starts with `tailwind.config = {` (balanced/safe config without `</` or `eval(` or `Function(`)
   - Continue stripping all other `<script>` tags in `<head>` and ALL `<script>` tags in `header_html` / `footer_html`.

3. **Tests (`tests/test_branding_and_editor.py`):**
   - Add tests verifying `parse_branding_from_html` and `bridge/bridge.php` preserve `https://cdn.tailwindcss.com` + `tailwind-config`, while still stripping `<script>alert(1)</script>` and `<script src="https://evil.example.com/x.js">`.

**Done when:** All existing 127 tests (ignoring `test_migrations.py` if live DB data is present, or full suite) + new Task 21 tests, `ruff`, `mypy`, and `scripts/e2e.ps1` pass.
