<?php
declare(strict_types=1);

ini_set('display_errors', '0');
ini_set('display_startup_errors', '0');

const MAX_REQUEST_BYTES = 1048576; // 1 MiB
const MAX_TIMESTAMP_DRIFT_SECONDS = 300; // 5 minutes
const SLUG_PATTERN = '/^[a-z0-9-]{3,80}$/';
const ALLOWED_TAGS = '<p><h2><h3><h4><ul><ol><li><strong><em><a><br><blockquote><code><pre><table><thead><tbody><tr><th><td><figure><figcaption><img>';
const DEFAULT_BRAND_COLOR = '#0f766e';

function send_json(int $status, array $payload): never
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($payload, JSON_UNESCAPED_SLASHES);
    exit;
}

function get_secret(): ?string
{
    $secretFile = getenv('CLINIC_BRIDGE_SECRET_FILE');
    if (is_string($secretFile) && $secretFile !== '') {
        if (!is_file($secretFile) || !is_readable($secretFile)) {
            return null;
        }
        $content = file_get_contents($secretFile);
        if ($content === false) {
            return null;
        }
        $trimmed = trim($content);
        return $trimmed !== '' ? $trimmed : null;
    }

    $envSecret = getenv('CLINIC_BRIDGE_SECRET');
    if (is_string($envSecret) && trim($envSecret) !== '') {
        return trim($envSecret);
    }

    return null;
}

function get_expected_clinic_id(): ?string
{
    $envClinicId = getenv('CLINIC_BRIDGE_CLINIC_ID');
    if (is_string($envClinicId) && trim($envClinicId) !== '') {
        return trim($envClinicId);
    }
    return null;
}

function should_preserve_index(): bool
{
    $raw = getenv('CLINIC_BRIDGE_PRESERVE_INDEX');
    if (!is_string($raw)) {
        return false;
    }
    $normalized = strtolower(trim($raw));
    return $normalized === '1' || $normalized === 'true';
}

function get_docroot(): string
{
    $envRoot = getenv('CLINIC_BRIDGE_DOCROOT');
    if (is_string($envRoot) && $envRoot !== '') {
        $resolved = realpath($envRoot);
        if ($resolved !== false) {
            return $resolved;
        }
        return rtrim($envRoot, '/\\');
    }

    $serverRoot = $_SERVER['DOCUMENT_ROOT'] ?? '';
    if (is_string($serverRoot) && $serverRoot !== '') {
        $resolved = realpath($serverRoot);
        if ($resolved !== false) {
            return $resolved;
        }
        return rtrim($serverRoot, '/\\');
    }

    return __DIR__;
}

function get_nonce_dir(): string
{
    $envNonceDir = getenv('CLINIC_BRIDGE_NONCE_DIR');
    if (is_string($envNonceDir) && $envNonceDir !== '') {
        return rtrim($envNonceDir, '/\\');
    }
    return rtrim(sys_get_temp_dir(), '/\\') . DIRECTORY_SEPARATOR . 'clinic_bridge_nonces';
}

function get_state_dir(): string
{
    $envStateDir = getenv('CLINIC_BRIDGE_STATE_DIR');
    if (is_string($envStateDir) && trim($envStateDir) !== '') {
        return rtrim(trim($envStateDir), '/\\');
    }
    return get_nonce_dir();
}

function get_template_path(): string
{
    $envTemplate = getenv('CLINIC_BRIDGE_TEMPLATE');
    if (is_string($envTemplate) && $envTemplate !== '' && is_file($envTemplate)) {
        return $envTemplate;
    }
    return __DIR__ . DIRECTORY_SEPARATOR . 'template.html';
}

function get_base_url(): string
{
    $envBase = getenv('CLINIC_BRIDGE_BASE_URL');
    if (is_string($envBase) && trim($envBase) !== '') {
        $trimmed = rtrim(trim($envBase), '/');
        if (!is_valid_http_url($trimmed)) {
            send_json(500, ['ok' => false, 'error' => 'Invalid CLINIC_BRIDGE_BASE_URL']);
        }
        return $trimmed;
    }

    $host = $_SERVER['HTTP_HOST'] ?? '';
    if (!is_string($host) || $host === '' || !preg_match('/^[a-z0-9.-]+(?::\d{1,5})?$/i', $host)) {
        send_json(500, ['ok' => false, 'error' => 'Invalid or missing HTTP_HOST']);
    }

    $scheme = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') ? 'https' : 'http';
    return $scheme . '://' . $host;
}

function is_valid_http_url(string $url): bool
{
    if (preg_match('/[\x00-\x1F\x7F\s]/', $url) === 1) {
        return false;
    }
    if (filter_var($url, FILTER_VALIDATE_URL) === false) {
        return false;
    }
    $scheme = strtolower((string)parse_url($url, PHP_URL_SCHEME));
    $host = (string)parse_url($url, PHP_URL_HOST);
    return ($scheme === 'http' || $scheme === 'https') && $host !== '';
}

function is_valid_canonical_url(string $url, string $baseUrl): bool
{
    if (!is_valid_http_url($url)) {
        return false;
    }
    $urlScheme = strtolower((string)parse_url($url, PHP_URL_SCHEME));
    $urlHost = strtolower((string)parse_url($url, PHP_URL_HOST));
    $urlPort = parse_url($url, PHP_URL_PORT);

    $baseScheme = strtolower((string)parse_url($baseUrl, PHP_URL_SCHEME));
    $baseHost = strtolower((string)parse_url($baseUrl, PHP_URL_HOST));
    $basePort = parse_url($baseUrl, PHP_URL_PORT);

    $effectiveUrlPort = $urlPort ?? ($urlScheme === 'https' ? 443 : 80);
    $effectiveBasePort = $basePort ?? ($baseScheme === 'https' ? 443 : 80);

    return $urlScheme === $baseScheme
        && $urlHost === $baseHost
        && $effectiveUrlPort === $effectiveBasePort;
}

function get_header_value(string $name): string
{
    $serverKey = 'HTTP_' . strtoupper(str_replace('-', '_', $name));
    if (isset($_SERVER[$serverKey]) && is_string($_SERVER[$serverKey])) {
        return trim($_SERVER[$serverKey]);
    }
    return '';
}

function validate_and_consume_nonce(string $nonce, int $now): bool
{
    if (!preg_match('/^[a-fA-F0-9]{16,128}$/', $nonce)) {
        return false;
    }

    $dir = get_nonce_dir();
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        return false;
    }

    $storePath = $dir . DIRECTORY_SEPARATOR . 'nonces.json';
    $fh = fopen($storePath, 'c+');
    if ($fh === false) {
        return false;
    }

    try {
        if (!flock($fh, LOCK_EX)) {
            return false;
        }
        rewind($fh);
        $raw = stream_get_contents($fh);
        $records = [];
        if (is_string($raw) && trim($raw) !== '') {
            $decoded = json_decode($raw, true);
            if (is_array($decoded)) {
                $records = $decoded;
            }
        }

        $cutoff = $now - MAX_TIMESTAMP_DRIFT_SECONDS;
        $pruned = [];
        foreach ($records as $existingNonce => $ts) {
            if (is_string($existingNonce) && is_int($ts) && $ts >= $cutoff) {
                $pruned[$existingNonce] = $ts;
            }
        }

        if (isset($pruned[$nonce])) {
            return false;
        }

        $pruned[$nonce] = $now;
        $encoded = json_encode($pruned, JSON_PRETTY_PRINT);
        if ($encoded === false) {
            return false;
        }

        ftruncate($fh, 0);
        rewind($fh);
        fwrite($fh, $encoded);
        fflush($fh);
        return true;
    } finally {
        flock($fh, LOCK_UN);
        fclose($fh);
    }
}

function is_valid_slug(string $slug): bool
{
    if (str_contains($slug, '/') || str_contains($slug, '\\') || str_contains($slug, '..')) {
        return false;
    }
    return preg_match(SLUG_PATTERN, $slug) === 1;
}

function sanitize_href(string $rawHref): ?string
{
    $cleaned = preg_replace('/[\x00-\x20\x7F]+/', '', $rawHref);
    if (!is_string($cleaned) || $cleaned === '') {
        return null;
    }

    if (str_starts_with($cleaned, '/')) {
        if (str_starts_with($cleaned, '//')) {
            return null;
        }
        return $cleaned;
    }

    $colonPos = strpos($cleaned, ':');
    if ($colonPos === false) {
        return null;
    }

    $scheme = strtolower(substr($cleaned, 0, $colonPos));
    if ($scheme === 'http' || $scheme === 'https') {
        if (filter_var($cleaned, FILTER_VALIDATE_URL) === false) {
            return null;
        }
        $parsedScheme = strtolower((string)parse_url($cleaned, PHP_URL_SCHEME));
        $parsedHost = (string)parse_url($cleaned, PHP_URL_HOST);
        if (($parsedScheme !== 'http' && $parsedScheme !== 'https') || $parsedHost === '') {
            return null;
        }
        return $cleaned;
    }

    if ($scheme === 'mailto') {
        $addr = substr($cleaned, $colonPos + 1);
        if ($addr === '' || str_contains($addr, '?') || str_contains($addr, '#')) {
            return null;
        }
        if (filter_var($addr, FILTER_VALIDATE_EMAIL) === false) {
            return null;
        }
        return 'mailto:' . $addr;
    }

    return null;
}

function sanitize_html(string $html): string
{
    $stripped = strip_tags($html, ALLOWED_TAGS);
    if (trim($stripped) === '') {
        return '';
    }

    $dom = new DOMDocument();
    $previousUseErrors = libxml_use_internal_errors(true);
    $wrapped = '<!DOCTYPE html><html><body><div id="__root__">' . $stripped . '</div></body></html>';
    $loaded = @$dom->loadHTML('<?xml encoding="utf-8" ?>' . $wrapped, LIBXML_HTML_NOIMPLIED | LIBXML_HTML_NODEFDTD);
    libxml_clear_errors();
    libxml_use_internal_errors($previousUseErrors);

    if (!$loaded) {
        return htmlspecialchars(strip_tags($html), ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
    }

    $xpath = new DOMXPath($dom);
    foreach ($xpath->query('//script|//style|//iframe|//object|//embed|//form|//input|//meta|//link') ?: [] as $dangerous) {
        if ($dangerous->parentNode !== null) {
            $dangerous->parentNode->removeChild($dangerous);
        }
    }

    foreach ($xpath->query('//@*') ?: [] as $attr) {
        if (!$attr instanceof DOMAttr) {
            continue;
        }
        $attrName = strtolower($attr->name);
        $parentTag = $attr->ownerElement ? strtolower($attr->ownerElement->tagName) : '';
        if (str_starts_with($attrName, 'on') || $attrName === 'style') {
            $attr->ownerElement?->removeAttributeNode($attr);
            continue;
        }
        if ($attrName === 'href') {
            if ($parentTag !== 'a') {
                $attr->ownerElement?->removeAttributeNode($attr);
                continue;
            }
            $safeHref = sanitize_href($attr->value);
            if ($safeHref === null) {
                $attr->ownerElement?->removeAttributeNode($attr);
                continue;
            }
            $attr->value = $safeHref;
            $scheme = strtolower((string)parse_url($safeHref, PHP_URL_SCHEME));
            if ($scheme === 'http' || $scheme === 'https') {
                $attr->ownerElement?->setAttribute('rel', 'noopener noreferrer');
            }
            continue;
        }
        if ($attrName === 'src') {
            if ($parentTag !== 'img') {
                $attr->ownerElement?->removeAttributeNode($attr);
                continue;
            }
            $cleanedSrc = trim($attr->value);
            if (!is_valid_http_url($cleanedSrc)) {
                $attr->ownerElement?->removeAttributeNode($attr);
                continue;
            }
            $attr->value = $cleanedSrc;
            continue;
        }
        if ($attrName === 'class') {
            if (!in_array($parentTag, ['figure', 'figcaption', 'img'], true)
                || preg_match('/^[a-zA-Z0-9 _-]+$/', $attr->value) !== 1) {
                $attr->ownerElement?->removeAttributeNode($attr);
            }
            continue;
        }
        if ($attrName === 'alt') {
            if ($parentTag !== 'img') {
                $attr->ownerElement?->removeAttributeNode($attr);
            }
            continue;
        }
        if ($attrName === 'id' && $parentTag === 'div' && $attr->value === '__root__') {
            continue;
        }
        if ($attrName !== 'rel' || $parentTag !== 'a') {
            $attr->ownerElement?->removeAttributeNode($attr);
        }
    }

    foreach ($xpath->query('//img') ?: [] as $imgNode) {
        if ($imgNode instanceof DOMElement && !$imgNode->hasAttribute('src')) {
            $imgNode->parentNode?->removeChild($imgNode);
        }
    }

    $root = $dom->getElementById('__root__');
    if ($root === null) {
        return '';
    }

    $out = '';
    foreach ($root->childNodes as $child) {
        $out .= $dom->saveHTML($child);
    }
    return $out;
}

function has_balanced_braces(string $text): bool
{
    $depth = 0;
    $inString = null;
    $escaped = false;
    $started = false;
    $endIdx = -1;
    $len = strlen($text);

    for ($i = 0; $i < $len; $i++) {
        $ch = $text[$i];
        if ($inString !== null) {
            if ($escaped) {
                $escaped = false;
            } elseif ($ch === '\\') {
                $escaped = true;
            } elseif ($ch === $inString) {
                $inString = null;
            }
            continue;
        }

        if ($ch === "'" || $ch === '"') {
            $inString = $ch;
        } elseif ($ch === '{') {
            $started = true;
            $depth++;
        } elseif ($ch === '}') {
            $depth--;
            if ($depth < 0) {
                return false;
            }
            if ($depth === 0 && $started) {
                $endIdx = $i;
                break;
            }
        }
    }

    if (!$started || $depth !== 0 || $inString !== null || $endIdx === -1) {
        return false;
    }

    $trailing = trim(substr($text, $endIdx + 1));
    return $trailing === '' || $trailing === ';';
}

function is_safe_tailwind_config(string $rawBody): bool
{
    $trimmed = trim($rawBody);
    if ($trimmed === '') {
        return false;
    }
    if (preg_match('/^tailwind\.config\s*=\s*\{/', $trimmed) !== 1) {
        return false;
    }
    if (preg_match('/(<|>|<\/|\beval\s*\(|\bFunction\s*\(|\bimport\s*\(|;\s*function\b|\bdocument\.|\bwindow\.|\bfetch\s*\()/i', $trimmed) === 1) {
        return false;
    }
    $braceStart = strpos($trimmed, '{');
    if ($braceStart === false) {
        return false;
    }
    return has_balanced_braces(substr($trimmed, $braceStart));
}

function is_allowed_tailwind_head_script(DOMElement $node): bool
{
    $src = trim($node->getAttribute('src'));
    $id = trim($node->getAttribute('id'));
    $body = $node->textContent ?? '';

    if ($src !== '') {
        if (trim($body) !== '') {
            return false;
        }
        if (!is_valid_http_url($src)) {
            return false;
        }
        $scheme = strtolower((string)parse_url($src, PHP_URL_SCHEME));
        $host = strtolower((string)parse_url($src, PHP_URL_HOST));
        if ($scheme !== 'https' || $host !== 'cdn.tailwindcss.com') {
            return false;
        }
        // Strip all attributes except src
        $attrNames = [];
        foreach ($node->attributes as $attr) {
            if ($attr instanceof DOMAttr) {
                $attrNames[] = $attr->name;
            }
        }
        foreach ($attrNames as $name) {
            $node->removeAttribute($name);
        }
        $node->setAttribute('src', $src);
        return true;
    }

    if ($id === 'tailwind-config' && is_safe_tailwind_config($body)) {
        $attrNames = [];
        foreach ($node->attributes as $attr) {
            if ($attr instanceof DOMAttr) {
                $attrNames[] = $attr->name;
            }
        }
        foreach ($attrNames as $name) {
            $node->removeAttribute($name);
        }
        $node->setAttribute('id', 'tailwind-config');
        return true;
    }

    return false;
}

function sanitize_branding_fragment(string $html, bool $allowHeadTags): string
{
    if (trim($html) === '') {
        return '';
    }
    $dom = new DOMDocument();
    $previousUseErrors = libxml_use_internal_errors(true);
    $wrapped = '<!DOCTYPE html><html><body><div id="__brand__">' . $html . '</div></body></html>';
    $loaded = @$dom->loadHTML('<?xml encoding="utf-8" ?>' . $wrapped, LIBXML_HTML_NOIMPLIED | LIBXML_HTML_NODEFDTD);
    libxml_clear_errors();
    libxml_use_internal_errors($previousUseErrors);
    if (!$loaded) {
        return '';
    }

    $xpath = new DOMXPath($dom);
    $blockedQuery = $allowHeadTags
        ? '//iframe|//object|//embed'
        : '//script|//iframe|//object|//embed|//style|//link|//meta';
    foreach ($xpath->query($blockedQuery) ?: [] as $node) {
        $node->parentNode?->removeChild($node);
    }

    if ($allowHeadTags) {
        foreach ($xpath->query('//script') ?: [] as $scriptNode) {
            if (!$scriptNode instanceof DOMElement || !is_allowed_tailwind_head_script($scriptNode)) {
                $scriptNode->parentNode?->removeChild($scriptNode);
            }
        }
    }

    foreach ($xpath->query('//@*') ?: [] as $attr) {
        if (!$attr instanceof DOMAttr) {
            continue;
        }
        $name = strtolower($attr->name);
        if (str_starts_with($name, 'on')) {
            $attr->ownerElement?->removeAttributeNode($attr);
            continue;
        }
        if ($name === 'href' || $name === 'src') {
            $val = trim($attr->value);
            $lower = strtolower($val);
            if (str_starts_with($lower, 'javascript:') || str_starts_with($lower, 'vbscript:') || str_starts_with($lower, 'data:')) {
                $attr->ownerElement?->removeAttributeNode($attr);
            }
        }
    }

    $root = $dom->getElementById('__brand__');
    if ($root === null) {
        return '';
    }
    $out = '';
    foreach ($root->childNodes as $child) {
        $out .= $dom->saveHTML($child);
    }
    return $out;
}

function sanitize_body_class(string $rawClass): string
{
    $cleaned = preg_replace('/[^a-zA-Z0-9 _:\\/-]+/', '', $rawClass);
    if (!is_string($cleaned)) {
        return '';
    }
    $collapsed = preg_replace('/\s+/', ' ', trim($cleaned));
    return is_string($collapsed) ? $collapsed : '';
}

function sanitize_branding(mixed $rawBranding): array
{
    $result = [
        'head_assets_html' => '',
        'header_html' => '',
        'footer_html' => '',
        'brand_color' => DEFAULT_BRAND_COLOR,
        'body_class' => '',
    ];
    if (!is_array($rawBranding)) {
        return $result;
    }

    $color = trim((string)($rawBranding['brand_color'] ?? ''));
    if (preg_match('/^#[0-9a-fA-F]{6}$/', $color) === 1) {
        $result['brand_color'] = strtolower($color);
    }

    if (isset($rawBranding['head_assets_html']) && is_string($rawBranding['head_assets_html'])) {
        $result['head_assets_html'] = sanitize_branding_fragment($rawBranding['head_assets_html'], true);
    }
    if (isset($rawBranding['header_html']) && is_string($rawBranding['header_html'])) {
        $result['header_html'] = sanitize_branding_fragment($rawBranding['header_html'], false);
    }
    if (isset($rawBranding['footer_html']) && is_string($rawBranding['footer_html'])) {
        $result['footer_html'] = sanitize_branding_fragment($rawBranding['footer_html'], false);
    }
    if (isset($rawBranding['body_class']) && is_string($rawBranding['body_class'])) {
        $result['body_class'] = sanitize_body_class($rawBranding['body_class']);
    }

    return $result;
}

function build_faq_html(array $faqs): string
{
    $items = [];
    foreach ($faqs as $item) {
        if (!is_array($item)) {
            continue;
        }
        $q = trim((string)($item['question'] ?? ''));
        $a = trim((string)($item['answer'] ?? ''));
        if ($q === '' || $a === '') {
            continue;
        }
        $safeQ = htmlspecialchars($q, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $safeA = htmlspecialchars($a, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $items[] = "      <details class=\"bt-faq-accordion\">\n"
            . "        <summary>{$safeQ}</summary>\n"
            . "        <div class=\"bt-faq-answer\"><p>{$safeA}</p></div>\n"
            . "      </details>";
    }
    if (count($items) === 0) {
        return '';
    }
    return "<section class=\"bt-faq-section\">\n"
        . "      <h2>Frequently Asked Questions</h2>\n"
        . implode("\n", $items)
        . "\n    </section>";
}

function compute_reading_time(string $cleanBodyHtml): string
{
    $plain = trim(strip_tags($cleanBodyHtml));
    $words = $plain === '' ? 0 : str_word_count($plain);
    $minutes = max(1, (int)ceil($words / 200));
    return $minutes . ' min read';
}

function format_published_date(string $publishedAt, int $fallbackTs): string
{
    $parsed = strtotime($publishedAt);
    $ts = ($parsed !== false) ? $parsed : $fallbackTs;
    return gmdate('M j, Y', $ts);
}

function encode_json_ld(array $data): string
{
    $flags = JSON_UNESCAPED_SLASHES
        | JSON_UNESCAPED_UNICODE
        | JSON_HEX_TAG
        | JSON_HEX_AMP
        | JSON_HEX_APOS
        | JSON_HEX_QUOT;
    $encoded = json_encode($data, $flags);
    if ($encoded === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to encode JSON-LD']);
    }
    return $encoded;
}

function build_json_ld(
    string $title,
    string $metaDescription,
    string $canonicalUrl,
    string $publishedAt,
    string $authorName,
    array $faqs
): string {
    $blogPosting = [
        '@context' => 'https://schema.org',
        '@type' => 'BlogPosting',
        'headline' => $title,
        'description' => $metaDescription,
        'mainEntityOfPage' => [
            '@type' => 'WebPage',
            '@id' => $canonicalUrl,
        ],
        'url' => $canonicalUrl,
        'datePublished' => $publishedAt,
        'author' => [
            '@type' => 'Organization',
            'name' => $authorName,
        ],
    ];

    $scripts = [
        '<script type="application/ld+json">'
        . encode_json_ld($blogPosting)
        . '</script>',
    ];

    $faqEntities = [];
    foreach ($faqs as $item) {
        if (!is_array($item)) {
            continue;
        }
        $q = trim((string)($item['question'] ?? ''));
        $a = trim((string)($item['answer'] ?? ''));
        if ($q !== '' && $a !== '') {
            $faqEntities[] = [
                '@type' => 'Question',
                'name' => $q,
                'acceptedAnswer' => [
                    '@type' => 'Answer',
                    'text' => $a,
                ],
            ];
        }
    }

    if (count($faqEntities) > 0) {
        $faqPage = [
            '@context' => 'https://schema.org',
            '@type' => 'FAQPage',
            'mainEntity' => $faqEntities,
        ];
        $scripts[] = '<script type="application/ld+json">'
            . encode_json_ld($faqPage)
            . '</script>';
    }

    return implode("\n  ", $scripts);
}

function ensure_blog_dir(string $docroot): string
{
    $blogDir = $docroot . DIRECTORY_SEPARATOR . 'blog';
    if (!is_dir($blogDir) && !mkdir($blogDir, 0755, true) && !is_dir($blogDir)) {
        send_json(500, ['ok' => false, 'error' => 'Failed to create /blog directory']);
    }
    $resolvedBlog = realpath($blogDir);
    if ($resolvedBlog === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to resolve /blog directory']);
    }
    return $resolvedBlog;
}

function ensure_state_dir(): string
{
    $stateDir = get_state_dir();
    if (!is_dir($stateDir) && !mkdir($stateDir, 0700, true) && !is_dir($stateDir)) {
        send_json(500, ['ok' => false, 'error' => 'Failed to create state directory']);
    }
    $resolvedState = realpath($stateDir);
    if ($resolvedState === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to resolve state directory']);
    }
    return $resolvedState;
}

function acquire_manifest_lock(string $resolvedStateDir)
{
    $lockPath = $resolvedStateDir . DIRECTORY_SEPARATOR . '.posts_manifest.lock';
    $fh = fopen($lockPath, 'c+');
    if ($fh === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to open manifest lock file']);
    }
    if (!flock($fh, LOCK_EX)) {
        fclose($fh);
        send_json(500, ['ok' => false, 'error' => 'Failed to acquire manifest lock']);
    }
    return $fh;
}

function release_manifest_lock($fh): void
{
    if (is_resource($fh)) {
        flock($fh, LOCK_UN);
        fclose($fh);
    }
}

function resolve_post_dir(string $resolvedBlogDir, string $slug): string
{
    $targetDir = $resolvedBlogDir . DIRECTORY_SEPARATOR . $slug;
    $parentReal = realpath(dirname($targetDir));
    if ($parentReal === false || $parentReal !== $resolvedBlogDir) {
        send_json(400, ['ok' => false, 'error' => 'Invalid slug path']);
    }
    return $targetDir;
}

function load_manifest_unlocked(string $resolvedStateDir): array
{
    $manifestPath = $resolvedStateDir . DIRECTORY_SEPARATOR . '.posts_manifest.json';
    if (!is_file($manifestPath)) {
        return [];
    }
    $raw = file_get_contents($manifestPath);
    if ($raw === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to read manifest']);
    }
    if (trim($raw) === '') {
        return [];
    }
    $decoded = json_decode($raw, true);
    if (!is_array($decoded)) {
        send_json(500, ['ok' => false, 'error' => 'Corrupt manifest JSON']);
    }
    return $decoded;
}

function atomic_write_file(string $targetPath, string $content): void
{
    $dir = dirname($targetPath);
    $tmpName = tempnam($dir, '.tmp_bridge_');
    if ($tmpName === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to create temporary file']);
    }

    $written = file_put_contents($tmpName, $content);
    if ($written === false || $written !== strlen($content)) {
        unlink($tmpName);
        send_json(500, ['ok' => false, 'error' => 'Failed to write temporary file']);
    }

    chmod($tmpName, 0644);
    if (!rename($tmpName, $targetPath)) {
        unlink($tmpName);
        send_json(500, ['ok' => false, 'error' => 'Failed to atomically replace target file']);
    }
}

function save_manifest_and_feeds_unlocked(
    string $resolvedStateDir,
    string $resolvedBlogDir,
    array $entries,
    string $baseUrl,
    ?array $branding = null
): void {
    $manifestPath = $resolvedStateDir . DIRECTORY_SEPARATOR . '.posts_manifest.json';
    ksort($entries);
    $encodedManifest = json_encode($entries, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES);
    if ($encodedManifest === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to encode manifest JSON']);
    }
    atomic_write_file($manifestPath, $encodedManifest);

    $preserveIndex = should_preserve_index();
    $indexPath = $resolvedBlogDir . DIRECTORY_SEPARATOR . 'index.html';
    $sitemapPath = $resolvedBlogDir . DIRECTORY_SEPARATOR . 'sitemap.xml';

    $brand = $branding ?? [
        'head_assets_html' => '',
        'header_html' => '',
        'footer_html' => '',
        'brand_color' => DEFAULT_BRAND_COLOR,
        'body_class' => '',
    ];

    $cardsHtml = [];
    $sitemapUrls = [];
    foreach ($entries as $slug => $meta) {
        if (!is_array($meta)) {
            continue;
        }
        $title = htmlspecialchars((string)($meta['title'] ?? $slug), ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $desc = htmlspecialchars((string)($meta['description'] ?? ''), ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $url = htmlspecialchars((string)($meta['url'] ?? ($baseUrl . '/blog/' . $slug . '/index.html')), ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $cardsHtml[] = "      <article class=\"bt-card\">\n"
            . "        <h2><a href=\"{$url}\">{$title}</a></h2>\n"
            . "        <p>{$desc}</p>\n"
            . "        <a class=\"bt-card-link\" href=\"{$url}\">Read article &rarr;</a>\n"
            . "      </article>";

        $sitemapUrls[] = "  <url>\n    <loc>{$url}</loc>\n  </url>";
    }

    if (!$preserveIndex || !is_file($indexPath)) {
        $safeColor = htmlspecialchars((string)$brand['brand_color'], ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $safeBodyClass = htmlspecialchars((string)$brand['body_class'], ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $headAssets = (string)$brand['head_assets_html'];
        $headerHtml = (string)$brand['header_html'];
        $footerHtml = (string)$brand['footer_html'];

        $indexHtml = "<!doctype html>\n<html lang=\"en\">\n<head>\n"
            . "  <meta charset=\"utf-8\">\n"
            . "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            . "  <title>Clinic Blog</title>\n"
            . "  {$headAssets}\n"
            . "  <style>\n"
            . "    :root { --clinic-brand-color: {$safeColor}; }\n"
            . "    main.bt-index-main { max-width: 1120px; margin: 0 auto; padding: 96px 24px 72px; color: inherit; }\n"
            . "    main.bt-index-main h1 { font-size: 2.25rem; margin-bottom: 2rem; color: inherit; }\n"
            . "    .bt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 1.5rem; }\n"
            . "    .bt-card { border: 1px solid rgba(128, 128, 128, 0.2); border-radius: 12px; padding: 1.5rem; display: flex; flex-direction: column; justify-content: space-between; }\n"
            . "    .bt-card h2 { font-size: 1.25rem; margin: 0 0 0.75rem; line-height: 1.35; }\n"
            . "    .bt-card h2 a { color: inherit; text-decoration: none; }\n"
            . "    .bt-card h2 a:hover { color: var(--clinic-brand-color); }\n"
            . "    .bt-card p { opacity: 0.85; line-height: 1.6; margin: 0 0 1rem; }\n"
            . "    .bt-card-link { color: var(--clinic-brand-color); font-weight: 600; text-decoration: none; }\n"
            . "  </style>\n"
            . "</head>\n<body class=\"{$safeBodyClass}\">\n"
            . "  {$headerHtml}\n"
            . "  <main class=\"bt-index-main\">\n"
            . "    <h1>Clinic Blog</h1>\n"
            . "    <div class=\"bt-grid\">\n"
            . implode("\n", $cardsHtml)
            . "\n    </div>\n"
            . "  </main>\n"
            . "  {$footerHtml}\n"
            . "</body>\n</html>\n";
        atomic_write_file($indexPath, $indexHtml);
    }

    if (!$preserveIndex || !is_file($sitemapPath)) {
        $sitemapXml = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">\n"
            . implode("\n", $sitemapUrls)
            . "\n</urlset>\n";
        atomic_write_file($sitemapPath, $sitemapXml);
    }
}

function delete_directory_recursive(string $dir): void
{
    if (!is_dir($dir)) {
        return;
    }
    $items = scandir($dir);
    if ($items === false) {
        send_json(500, ['ok' => false, 'error' => 'Failed to list directory contents']);
    }
    foreach ($items as $item) {
        if ($item === '.' || $item === '..') {
            continue;
        }
        $path = $dir . DIRECTORY_SEPARATOR . $item;
        if (is_dir($path) && !is_link($path)) {
            delete_directory_recursive($path);
        } elseif (!unlink($path)) {
            send_json(500, ['ok' => false, 'error' => 'Failed to remove file during cleanup']);
        }
    }
    if (!rmdir($dir)) {
        send_json(500, ['ok' => false, 'error' => 'Failed to remove directory during cleanup']);
    }
}

if (($_SERVER['REQUEST_METHOD'] ?? 'GET') !== 'POST') {
    send_json(405, ['ok' => false, 'error' => 'Method not allowed']);
}

$contentLengthHeader = $_SERVER['CONTENT_LENGTH'] ?? null;
if (is_numeric($contentLengthHeader) && (int)$contentLengthHeader > MAX_REQUEST_BYTES) {
    send_json(413, ['ok' => false, 'error' => 'Request body too large']);
}

$rawBody = file_get_contents('php://input');
if ($rawBody === false) {
    send_json(400, ['ok' => false, 'error' => 'Unable to read request body']);
}
if (strlen($rawBody) > MAX_REQUEST_BYTES) {
    send_json(413, ['ok' => false, 'error' => 'Request body too large']);
}

$secret = get_secret();
if ($secret === null) {
    send_json(500, ['ok' => false, 'error' => 'Bridge secret not configured']);
}

$signature = get_header_value('X-Signature');
$timestampRaw = get_header_value('X-Timestamp');
$nonce = get_header_value('X-Nonce');

if ($signature === '' || $timestampRaw === '' || $nonce === '') {
    send_json(401, ['ok' => false, 'error' => 'Missing authentication headers']);
}

if (!preg_match('/^-?\d+$/', $timestampRaw)) {
    send_json(401, ['ok' => false, 'error' => 'Invalid timestamp header']);
}

$now = time();
$timestamp = (int)$timestampRaw;
if (abs($now - $timestamp) > MAX_TIMESTAMP_DRIFT_SECONDS) {
    send_json(401, ['ok' => false, 'error' => 'Timestamp outside allowed window']);
}

$method = strtoupper((string)($_SERVER['REQUEST_METHOD'] ?? 'POST'));
$requestUri = (string)($_SERVER['REQUEST_URI'] ?? '/');
$requestPath = parse_url($requestUri, PHP_URL_PATH);
$canonicalPath = (is_string($requestPath) && $requestPath !== '') ? $requestPath : '/';
$canonicalSigningInput = $method . "\n" . $canonicalPath . "\n" . $timestampRaw . "\n" . $nonce . "\n" . $rawBody;

$expectedSignature = hash_hmac('sha256', $canonicalSigningInput, $secret);
if (!hash_equals($expectedSignature, strtolower($signature))) {
    send_json(401, ['ok' => false, 'error' => 'Invalid signature']);
}

if (!validate_and_consume_nonce($nonce, $now)) {
    send_json(409, ['ok' => false, 'error' => 'Nonce already used or invalid']);
}

$payload = json_decode($rawBody, true);
if (!is_array($payload)) {
    send_json(400, ['ok' => false, 'error' => 'Invalid JSON payload']);
}

$expectedClinicId = get_expected_clinic_id();
if ($expectedClinicId !== null) {
    $providedClinicId = $payload['clinic_id'] ?? null;
    if (!is_string($providedClinicId) || trim($providedClinicId) === '' || !hash_equals($expectedClinicId, trim($providedClinicId))) {
        send_json(403, ['ok' => false, 'error' => 'Invalid or missing clinic_id']);
    }
}

$action = (string)($payload['action'] ?? '');
$slug = (string)($payload['slug'] ?? '');

if (!is_valid_slug($slug)) {
    send_json(400, ['ok' => false, 'error' => 'Invalid slug format']);
}

$docroot = get_docroot();
$resolvedBlogDir = ensure_blog_dir($docroot);
$resolvedStateDir = ensure_state_dir();
$baseUrl = get_base_url();
$postDir = resolve_post_dir($resolvedBlogDir, $slug);
$postIndexPath = $postDir . DIRECTORY_SEPARATOR . 'index.html';
$publicUrl = $baseUrl . '/blog/' . $slug . '/index.html';

if ($action === 'verify') {
    $exists = is_file($postIndexPath);
    send_json(200, [
        'ok' => true,
        'action' => 'verify',
        'slug' => $slug,
        'url' => $publicUrl,
        'exists' => $exists,
        'status_code' => $exists ? 200 : 404,
    ]);
}

if ($action === 'unpublish') {
    $lockHandle = acquire_manifest_lock($resolvedStateDir);
    try {
        delete_directory_recursive($postDir);
        $entries = load_manifest_unlocked($resolvedStateDir);
        $removed = isset($entries[$slug]);
        unset($entries[$slug]);
        save_manifest_and_feeds_unlocked($resolvedStateDir, $resolvedBlogDir, $entries, $baseUrl);
    } finally {
        release_manifest_lock($lockHandle);
    }
    send_json(200, [
        'ok' => true,
        'action' => 'unpublish',
        'slug' => $slug,
        'url' => $publicUrl,
        'removed' => $removed || !is_file($postIndexPath),
    ]);
}

if ($action !== 'publish' && $action !== 'update') {
    send_json(400, ['ok' => false, 'error' => 'Unsupported action']);
}

$title = trim((string)($payload['title'] ?? ''));
$metaDescription = trim((string)($payload['meta_description'] ?? ''));
$bodyHtmlRaw = (string)($payload['body_html'] ?? '');
$canonicalUrl = trim((string)($payload['canonical_url'] ?? ''));
if ($canonicalUrl === '') {
    $canonicalUrl = $publicUrl;
} elseif (!is_valid_canonical_url($canonicalUrl, $baseUrl)) {
    send_json(400, ['ok' => false, 'error' => 'Invalid canonical_url']);
}
$publishedAt = trim((string)($payload['published_at'] ?? ''));
if ($publishedAt === '') {
    $publishedAt = gmdate('c', $now);
}
$authorName = trim((string)($payload['author_name'] ?? ''));
if ($authorName === '') {
    $authorName = 'Clinic Editorial Team';
}
$faqs = is_array($payload['faqs'] ?? null) ? $payload['faqs'] : [];
$branding = sanitize_branding($payload['branding'] ?? null);

if ($title === '' || $bodyHtmlRaw === '') {
    send_json(400, ['ok' => false, 'error' => 'title and body_html are required']);
}

$templatePath = get_template_path();
$template = file_get_contents($templatePath);
if ($template === false) {
    send_json(500, ['ok' => false, 'error' => 'Failed to read template.html']);
}

if (!is_dir($postDir) && !mkdir($postDir, 0755, true) && !is_dir($postDir)) {
    send_json(500, ['ok' => false, 'error' => 'Failed to create post directory']);
}

$cleanBodyHtml = sanitize_html($bodyHtmlRaw);
$faqHtml = build_faq_html($faqs);
$readingTime = compute_reading_time($cleanBodyHtml);
$publishedDate = format_published_date($publishedAt, $now);
$jsonLdHtml = build_json_ld(
    $title,
    $metaDescription,
    $canonicalUrl,
    $publishedAt,
    $authorName,
    $faqs
);

$rendered = strtr($template, [
    '{{TITLE}}' => htmlspecialchars($title, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{META_DESCRIPTION}}' => htmlspecialchars($metaDescription, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{CANONICAL_URL}}' => htmlspecialchars($canonicalUrl, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{BODY_HTML}}' => $cleanBodyHtml,
    '{{FAQ_HTML}}' => $faqHtml,
    '{{AUTHOR_NAME}}' => htmlspecialchars($authorName, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{PUBLISHED_DATE}}' => htmlspecialchars($publishedDate, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{READING_TIME}}' => htmlspecialchars($readingTime, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{JSON_LD}}' => $jsonLdHtml,
    '{{HEAD_ASSETS}}' => $branding['head_assets_html'],
    '{{HEADER_HTML}}' => $branding['header_html'],
    '{{FOOTER_HTML}}' => $branding['footer_html'],
    '{{BRAND_COLOR}}' => htmlspecialchars($branding['brand_color'], ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
    '{{BODY_CLASS}}' => htmlspecialchars($branding['body_class'], ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'),
]);

atomic_write_file($postIndexPath, $rendered);

$lockHandle = acquire_manifest_lock($resolvedStateDir);
try {
    $entries = load_manifest_unlocked($resolvedStateDir);
    $entries[$slug] = [
        'slug' => $slug,
        'title' => $title,
        'description' => $metaDescription,
        'url' => $publicUrl,
    ];
    save_manifest_and_feeds_unlocked($resolvedStateDir, $resolvedBlogDir, $entries, $baseUrl, $branding);
} finally {
    release_manifest_lock($lockHandle);
}

send_json(200, [
    'ok' => true,
    'action' => $action,
    'slug' => $slug,
    'url' => $publicUrl,
]);

