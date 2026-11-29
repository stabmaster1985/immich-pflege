<?php
// immich-pflege – Zugriffszähler für die Galerien (von immich-pflege angelegt, wird bei Bedarf ersetzt).
// Speichert keine IP-Adressen: nur Zähler je Datei und ein nicht umkehrbares Kürzel je Besucher.
// Die Zahlen liegen je Galerie-Ordner in .zugriffe.php (im Browser nicht lesbar, das Tool holt sie per FTP).
header('Content-Type: application/json');
header('Cache-Control: no-store');
header('X-Robots-Tag: noindex');
$SALZ = '__SALZ__';

function antwort($code, $daten) { http_response_code($code); echo json_encode($daten); exit; }

if (isset($_GET['test'])) {
    $probe = __DIR__ . '/.pflege-test-' . bin2hex(random_bytes(3));
    $schreiben = @file_put_contents($probe, 'x') !== false;
    if ($schreiben) { @unlink($probe); }
    antwort(200, ['ok' => true, 'php' => PHP_VERSION, 'schreiben' => $schreiben, 'version' => 1]);
}

$ordner = basename((string)($_GET['o'] ?? ''));
$typ = (string)($_GET['t'] ?? '');
$datei = basename((string)($_GET['f'] ?? ''));
if ($ordner === '' || $ordner[0] === '.' || !in_array($typ, ['seite', 'ansehen', 'abspielen', 'laden'], true)
    || !is_file(__DIR__ . "/$ordner/index.html")) {
    antwort(400, ['ok' => false]);
}
if ($typ !== 'seite' && ($datei === '' || $datei[0] === '.' || !is_file(__DIR__ . "/$ordner/$datei"))) {
    antwort(400, ['ok' => false]);
}

$pfad = __DIR__ . "/$ordner/.zugriffe.php";
$fh = @fopen($pfad, 'c+');
if (!$fh) { antwort(500, ['ok' => false, 'fehler' => 'Ordner nicht beschreibbar']); }
flock($fh, LOCK_EX);
$roh = stream_get_contents($fh);
$nl = strpos($roh, "\n");
$d = json_decode($nl === false ? $roh : substr($roh, $nl + 1), true);
if (!is_array($d)) { $d = []; }
$d += ['seite' => 0, 'besucher' => [], 'dateien' => []];

$jetzt = gmdate('c');
$wer = substr(hash('sha256', $SALZ . '|' . ($_SERVER['REMOTE_ADDR'] ?? '') . '|' . ($_SERVER['HTTP_USER_AGENT'] ?? '') . '|' . $ordner), 0, 12);
if (!isset($d['besucher'][$wer]) && count($d['besucher']) < 5000) { $d['besucher'][$wer] = $jetzt; }
if ($typ === 'seite') {
    $d['seite']++;
} else {
    $e = $d['dateien'][$datei] ?? [];
    $e[$typ] = ($e[$typ] ?? 0) + 1;
    $e['zuletzt'] = $jetzt;
    $d['dateien'][$datei] = $e;
}
$d['zuletzt'] = $jetzt;

ftruncate($fh, 0);
rewind($fh);
fwrite($fh, "<?php exit; ?>\n" . json_encode($d));
fflush($fh);
flock($fh, LOCK_UN);
fclose($fh);
antwort(200, ['ok' => true]);
