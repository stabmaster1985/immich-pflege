<?php
// immich-pflege – Passwort für diese Galerie (von immich-pflege angelegt und bei jeder Änderung ersetzt).
// Gespeichert ist nur ein Prüfwert (PBKDF2), nicht das Passwort. Nach richtiger Eingabe merkt sich der
// Browser die Freigabe 30 Tage (Cookie); bei Apache sperrt .htaccess ohne dieses Cookie auch die Dateien.
$ABLAUF = '__ABLAUF__';
$SALZ = '__SALZ__';
$PRUEF = '__HASH__';
$FREIGABE = '__TOKEN__';
$COOKIE = '__COOKIE__';
header('Cache-Control: no-store');
header('X-Robots-Tag: noindex');

function seite($titel, $inhalt, $code = 200) {
    http_response_code($code);
    header('Content-Type: text/html; charset=utf-8');
    echo '<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        . '<meta name="robots" content="noindex"><title>' . $titel . '</title><style>'
        . 'body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;font-family:system-ui,sans-serif;background:#f6f7f9;color:#1b1d22}'
        . 'form,.box{background:#fff;padding:20px;border-radius:12px;box-shadow:0 2px 12px rgba(0,0,0,.08);width:min(320px,90vw)}'
        . 'h1{font-size:1.1rem;margin:0 0 12px}input,button{width:100%;box-sizing:border-box;font-size:1rem;padding:10px;border-radius:8px;border:1px solid #c9ccd3;margin-top:8px}'
        . 'button{background:#2f5bd3;color:#fff;border:0;cursor:pointer}.f{color:#a3221b;font-size:.9rem;margin:8px 0 0}'
        . '@media (prefers-color-scheme: dark){body{background:#14161a;color:#e8eaee}form,.box{background:#1f2228}input{background:#14161a;color:#e8eaee;border-color:#3a3f49}.f{color:#ffb4ab}}'
        . '</style></head><body>' . $inhalt . '</body></html>';
    exit;
}

$titel = '__TITEL__';
if ($ABLAUF !== '' && date('Y-m-d') > $ABLAUF) {
    seite($titel, '<div class="box"><h1>' . $titel . '</h1><p>Diese Galerie ist nicht mehr verfügbar.</p></div>', 410);
}
$frei = isset($_COOKIE[$COOKIE]) && hash_equals($FREIGABE, (string)$_COOKIE[$COOKIE]);
$falsch = false;
if (!$frei && isset($_POST['pw'])) {
    $versuch = hash_pbkdf2('sha256', (string)$_POST['pw'], hex2bin($SALZ), 100000, 64);
    if (hash_equals($PRUEF, $versuch)) {
        $pfad = rtrim(str_replace('\\', '/', dirname($_SERVER['SCRIPT_NAME'] ?? '/')), '/') . '/';
        setcookie($COOKIE, $FREIGABE, ['expires' => time() + 30 * 86400, 'path' => $pfad, 'httponly' => true,
            'samesite' => 'Lax', 'secure' => !empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off']);
        header('Location: ' . strtok($_SERVER['REQUEST_URI'] ?? 'index.php', '?'), true, 303);
        exit;
    }
    $falsch = true;
    usleep(800000); // Raten bremsen
}
if (!$frei) {
    seite($titel, '<form method="post"><h1>' . $titel . '</h1><label>Passwort<input type="password" name="pw" autofocus autocomplete="current-password" required></label>'
        . ($falsch ? '<p class="f">Das Passwort stimmt nicht.</p>' : '') . '<button>Öffnen</button></form>', $falsch ? 403 : 200);
}
?>
