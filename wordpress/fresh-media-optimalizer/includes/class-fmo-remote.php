<?php
namespace Fresh_Media_Optimalizer;
if (!defined('ABSPATH')) exit;
require_once __DIR__.'/class-fmo-migration.php';

/** Remote-only, single-attachment pilot. No image editor is called locally. */
class Remote {
    const API = 'https://aiengine.freshcrackers.cz/v1/media';
    const CONNECTION = 'fmo_remote_connection';
    const JOB = 'fmo_remote_job';
    const CRON = 'fmo_remote_poll';
    const MAX_BYTES = 16777216;
    const TERMINAL = ['acked','failed','expired','cancelled','changed','previewed'];

    public static function boot() {
        add_action('admin_menu', [__CLASS__, 'menu']);
        add_action('template_redirect',[Migration::class,'redirect'],0);
        add_action('admin_post_fmo_remote', [__CLASS__, 'action']);
        add_action('init', [__CLASS__, 'migrate'], 5);
        add_action(self::CRON, [__CLASS__, 'tick']);
        add_filter('cron_schedules', function ($s) {
            $s['fmo_remote_minute'] = ['interval'=>60, 'display'=>'Fresh Media pilot'];
            return $s;
        });
    }

    public static function migrate() {
        if (get_option('fmo_remote_migration') !== FMO_VERSION) {
            // Existing installations may update without an activation hook.
            Workflow::deactivate();
            update_option('fmo_remote_migration', FMO_VERSION, false);
        }
        $job = get_option(self::JOB, []);
        if ($job && !in_array($job['state'] ?? '', self::TERMINAL, true) && !wp_next_scheduled(self::CRON))
            wp_schedule_event(time() + 60, 'fmo_remote_minute', self::CRON);
    }

    public static function deactivate() {
        Workflow::deactivate();
        wp_clear_scheduled_hook(self::CRON);
    }

    public static function menu() {
        add_media_page('Fresh Media', 'Fresh Media', 'manage_options', 'fresh-media-optimalizer', [__CLASS__, 'page']);
    }

    private static function request($method, $path, $token='', $body=null, $binary=false, $file=null) {
        $args = ['method'=>$method, 'timeout'=>20, 'redirection'=>0,
            'sslverify'=>true, 'headers'=>['Accept'=>$file ? 'image/*' : 'application/json'],
            'limit_response_size'=>$file ? self::MAX_BYTES + 1 : 32768];
        if ($token) $args['headers']['Authorization'] = 'Bearer '.$token;
        if ($body !== null) {
            $args['headers']['Content-Type'] = $binary ? 'application/octet-stream' : 'application/json';
            $args['body'] = $binary ? $body : wp_json_encode($body);
        }
        if ($file) { $args['stream']=true; $args['filename']=$file; }
        $r = wp_safe_remote_request(self::API.$path, $args);
        if (is_wp_error($r)) throw new \RuntimeException('AI Engine není dostupný.');
        $status = wp_remote_retrieve_response_code($r);
        if ($status === 402) throw new \RuntimeException('Nedostatek kreditů v AI Engine.',402);
        if ($status < 200 || $status >= 300) throw new \RuntimeException('AI Engine HTTP '.intval($status),intval($status));
        if ($file) return [];
        $out = json_decode(wp_remote_retrieve_body($r), true);
        if (!is_array($out)) throw new \RuntimeException('Neplatná odpověď AI Engine.');
        return $out;
    }

    private static function with_lock($callback) {
        $path = trailingslashit(get_temp_dir()).'fmo-'.hash('sha256', home_url()).'.lock';
        $fp = fopen($path, 'c');
        if (!$fp) throw new \RuntimeException('Nelze vytvořit lokální zámek.');
        try {
            if (!flock($fp, LOCK_EX | LOCK_NB)) throw new \RuntimeException('Fresh Media právě pracuje.');
            return $callback();
        } finally { fclose($fp); }
    }

    private static function asset($id) {
        if (get_post_type($id) !== 'attachment' || !wp_attachment_is_image($id))
            throw new \RuntimeException('Vyber platnou obrazovou přílohu.');
        $raw = get_attached_file($id, true);
        $base = realpath(wp_get_upload_dir()['basedir']);
        $path = $raw ? realpath($raw) : false;
        if (!$base || !$path || is_link($raw) || strpos($path, $base.DIRECTORY_SEPARATOR) !== 0 || !is_readable($path))
            throw new \RuntimeException('Soubor není v lokálním adresáři uploads.');
        clearstatcache(true, $path);
        $size = filesize($path);
        $info = getimagesize($path);
        if (!$size || $size > self::MAX_BYTES || !$info ||
            !in_array($info['mime'], ['image/jpeg','image/png','image/webp','image/gif'], true) ||
            $info['mime'] !== get_post_mime_type($id))
            throw new \RuntimeException('Nepodporovaný soubor nebo nesouhlasí MIME.');
        $sha = hash_file('sha256', $path);
        if (!$sha) throw new \RuntimeException('Soubor nelze ověřit.');
        return ['path'=>$path,'sha256'=>$sha,'bytes'=>$size,'mime'=>$info['mime'],'width'=>$info[0],'height'=>$info[1]];
    }

    private static function connection() {
        $c = get_option(self::CONNECTION, []);
        if (empty($c['token'])) throw new \RuntimeException('Nejdřív připoj účet AI Engine.');
        return $c;
    }

    private static function save_job($job) {
        update_option(self::JOB,$job,false);
        if (get_option(self::JOB,[])!==$job) throw new \RuntimeException('Nelze bezpečně uložit stav úlohy.');
    }

    private static function is_id($id) {
        return is_string($id) && preg_match('/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/D', $id);
    }

    public static function action() {
        if (!current_user_can('manage_options')) wp_die('Přístup zamítnut', '', ['response'=>403]);
        check_admin_referer('fmo_remote');
        $message = '';
        try {
            if (sanitize_key($_POST['operation'] ?? '') === 'download_preview') {
                self::with_lock([__CLASS__, 'download_preview']);
                exit;
            }
            self::with_lock(function () {
                $action = sanitize_key($_POST['operation'] ?? '');
                if ($action === 'pair') {
                    if (get_option(self::JOB)) throw new \RuntimeException('Nejdřív uzavři pilotní úlohu.');
                    $email = sanitize_email(wp_unslash($_POST['email'] ?? ''));
                    if (!is_email($email)) throw new \RuntimeException('Zadej e-mail účtu.');
                    $c = self::request('POST','/pair','',['email'=>$email,'name'=>home_url(),'kind'=>'wordpress']);
                    if (!self::is_id($c['id'] ?? '') || empty($c['token']) || empty($c['code']))
                        throw new \RuntimeException('Neplatné párování.');
                    update_option(self::CONNECTION, ['token'=>$c['token'],'code'=>$c['code'],'state'=>'pending'], false);
                } elseif ($action === 'status') {
                    $c = self::connection();
                    $s = self::request('GET','/pair',$c['token']);
                    $c['state'] = $s['state'] ?? 'unknown';
                    update_option(self::CONNECTION,$c,false);
                } elseif ($action === 'prepare') {
                    if (get_option(self::JOB)) throw new \RuntimeException('Nejdřív uzavři předchozí úlohu.');
                    $c = self::connection();
                    $id = absint($_POST['attachment_id'] ?? 0);
                    $a = self::asset($id);
                    // Persist idempotency key before sending any request.
                    $j = ['attachment_id'=>$id,'key'=>hash('sha256',wp_generate_uuid4()),'sha256'=>$a['sha256'],
                        'bytes'=>$a['bytes'],'mime'=>$a['mime'],'width'=>$a['width'],'height'=>$a['height'],'state'=>'local'];
                    $mode = sanitize_key($_POST['mode'] ?? 'same');
                    if ($mode === 'preview') {
                        $width = absint($_POST['preview_width'] ?? 1400);
                        $format = strtoupper(sanitize_key($_POST['preview_format'] ?? 'webp'));
                        if ($format === 'ORIGINAL') $format = 'original';
                        if (!in_array($width,[1400,1920,2560],true) || !in_array($format,['WEBP','JPEG','original'],true))
                            throw new \RuntimeException('Neplatné parametry konverze.');
                        $j['preview'] = ['width'=>$width,'format'=>$format];
                    } elseif ($mode !== 'same') throw new \RuntimeException('Neznámý režim.');
                    self::save_job($j);
                    self::advance();
                } elseif ($action === 'poll') {
                    self::advance();
                } elseif ($action === 'apply') {
                    self::apply();
                } elseif ($action === 'cancel') {
                    $j=get_option(self::JOB,[]);
                    if (!empty($j['migration'])) throw new \RuntimeException('Nejdřív obnov či dokonči výměnu tlačítkem Aktualizovat stav.');
                    if (!empty($j['id'])) {
                        $c=self::connection();
                        $s=self::request('POST','/jobs/'.$j['id'].'/cancel',$c['token'],[]);
                        $j['state']=$s['state'];
                        self::save_job($j);
                    } else {
                        // A request may have been accepted even if its response was lost.
                        // Do not discard its idempotency key before status is known.
                        throw new \RuntimeException('Nejdřív ověř přijetí úlohy.');
                    }
                } elseif ($action === 'clear') {
                    $j = get_option(self::JOB, []);
                    if (!empty($j['preview']) && ($j['state'] ?? '') === 'ready') {
                        $c = self::connection();
                        $s = self::request('POST','/jobs/'.$j['id'].'/preview-close',$c['token'],[]);
                        $j['state'] = $s['state'];
                        self::save_job($j);
                    }
                    if (!in_array($j['state'] ?? '', self::TERMINAL, true))
                        throw new \RuntimeException('Aktivní úlohu nelze zahodit; vyčkej na dokončení nebo expiraci.');
                    delete_option(self::JOB);
                    wp_clear_scheduled_hook(self::CRON);
                } elseif ($action === 'disconnect') {
                    if (get_option(self::JOB)) throw new \RuntimeException('Nejdřív uzavři úlohu.');
                    delete_option(self::CONNECTION);
                } else throw new \RuntimeException('Neznámá akce.');
            });
            $message = 'Požadavek dokončen.';
        } catch (\Throwable $e) { $message = $e->getMessage(); }
        set_transient('fmo_remote_notice_'.get_current_user_id(), $message, 120);
        wp_safe_redirect(admin_url('upload.php?page=fresh-media-optimalizer'));
        exit;
    }

    public static function tick() {
        if (!get_option(self::JOB)) { wp_clear_scheduled_hook(self::CRON); return; }
        try { self::with_lock([__CLASS__, 'advance']); }
        catch (\Throwable $e) {
            // Transient network errors leave metadata intact for the next poll.
            update_option('fmo_remote_last_error', substr($e->getMessage(),0,200), false);
        }
    }

    public static function advance() {
        $j = get_option(self::JOB, []);
        if (!$j || in_array($j['state'], self::TERMINAL, true)) {
            wp_clear_scheduled_hook(self::CRON); return;
        }
        $c = self::connection();
        if (!empty($j['migration'])) {
            if (Migration::recover($j,[__CLASS__,'save_job'])) {
                self::ack($j,$c);
                return;
            }
        }
        if (empty($j['id'])) {
            $payload = ['key'=>$j['key'],'sha256'=>$j['sha256'],'bytes'=>$j['bytes'],'mime'=>$j['mime']];
            if (!empty($j['preview'])) $payload['preview'] = $j['preview'];
            if (!empty($j['mode'])) {
                $payload['mode']=$j['mode'];
                $payload['overrides']=$j['overrides'] ?: (object)[];
            }
            $s = self::request('POST','/jobs',$c['token'],$payload);
            if (($j['mode'] ?? '')==='convert' && (!array_key_exists('preserve_geometry',$s) || $s['preserve_geometry'] || !empty($s['preview_only'])))
                throw new \RuntimeException('Aktualizuj nejdřív AI Engine; konverze není podporována.');
            if ((!empty($j['preview']) || ($j['mode'] ?? '')==='preview') && empty($s['preview_only']))
                throw new \RuntimeException('Nejdřív aktualizuj AI Engine: režim konverze není podporovaný.');
            if (!self::is_id($s['id'] ?? '')) throw new \RuntimeException('Neplatné ID úlohy.');
            $j['id'] = $s['id'];
            self::save_job($j);
        }
        $url = '/jobs/'.$j['id'];
        $s = self::request('GET',$url,$c['token']);
        $j['state'] = $s['state'] ?? 'unknown';
        $j['result'] = $s;
        self::save_job($j);
        if ($j['state'] === 'awaiting_upload') {
            $a = self::asset($j['attachment_id']);
            if ($a['sha256'] !== $j['sha256'] || $a['bytes'] !== $j['bytes']) {
                $j['state']='changed'; self::save_job($j); return;
            }
            $data = file_get_contents($a['path']);
            if ($data === false || strlen($data) !== $j['bytes'] || hash('sha256',$data) !== $j['sha256'])
                throw new \RuntimeException('Vstup se změnil při čtení.');
            $s = self::request('POST',$url.'/upload',$c['token'],$data,true);
            $j['state'] = $s['state']; $j['result'] = $s; self::save_job($j);
        } elseif ($j['state'] === 'ready' && empty($j['preview']) && ($j['mode'] ?? '')!=='preview') {
            // Recover from crash or failed acknowledgement after an atomic replacement.
            $a = self::asset($j['attachment_id']);
            if (!empty($s['sha256']) && $a['sha256'] === $s['sha256']) {
                self::finalize_metadata($j);
                self::ack($j,$c);
            }
        }
        if (in_array($j['state'], self::TERMINAL, true)) wp_clear_scheduled_hook(self::CRON);
        delete_option('fmo_remote_last_error');
    }

    private static function ack($j, $c) {
        $s = self::request('POST','/jobs/'.$j['id'].'/ack',$c['token'],['sha256'=>$j['result']['sha256']]);
        update_post_meta($j['attachment_id'],'_fmo_optimized_sha',$j['result']['sha256']);
        unset($j['migration']);
        $j['state']=$s['state']; $j['result']=$s;
        self::save_job($j);
        if ($j['state'] === 'acked') wp_clear_scheduled_hook(self::CRON);
    }

    private static function apply() {
        self::advance();
        $j = get_option(self::JOB, []);
        if (!empty($j['preview']) || ($j['mode'] ?? '')==='preview' || !empty($j['result']['preview_only']))
            throw new \RuntimeException('Náhled konverze nesmí přepsat původní přílohu.');
        if (($j['state'] ?? '') === 'acked') return;
        if (($j['state'] ?? '') !== 'ready') throw new \RuntimeException('Výsledek není připraven.');
        $c = self::connection();
        $a = self::asset($j['attachment_id']);
        $s = $j['result'];
        $convert = ($j['mode'] ?? '')==='convert';
        if ($a['sha256'] !== $j['sha256'] || (!$convert && ($a['mime'] !== $s['mime'] ||
            $a['width'] !== (int)$s['width'] || $a['height'] !== (int)$s['height'])) ||
            empty($s['sha256']) || !preg_match('/^[a-f0-9]{64}$/D',$s['sha256']) ||
            (int)$s['after_bytes'] >= $a['bytes'] || (int)$s['after_bytes'] <= 0)
            throw new \RuntimeException('Výsledek neodpovídá původnímu souboru.');
        // Same filesystem, private temporary file, atomic replacement after verification.
        $tmp = tempnam(dirname($a['path']), '.fmo-');
        if (!$tmp || dirname($tmp) !== dirname($a['path'])) {
            if ($tmp) @unlink($tmp);
            throw new \RuntimeException('Nelze vytvořit dočasný soubor vedle přílohy.');
        }
        try {
            @chmod($tmp,0600);
            self::request('GET','/jobs/'.$j['id'].'/result',$c['token'],null,false,$tmp);
            $info = getimagesize($tmp);
            clearstatcache(true,$tmp);
            if (!$info || $info['mime'] !== $s['mime'] || $info[0] !== (int)$s['width'] || $info[1] !== (int)$s['height'] ||
                filesize($tmp) !== (int)$s['after_bytes'] || hash_file('sha256',$tmp) !== $s['sha256'])
                throw new \RuntimeException('Kontrola staženého souboru selhala.');
            if (self::asset($j['attachment_id'])['sha256'] !== $j['sha256'])
                throw new \RuntimeException('Původní obrázek byl mezitím změněn.');
            if ($convert) {
                Migration::apply($j,$a,$tmp,[__CLASS__,'save_job']);
                self::ack($j,$c);
                return;
            }
            $mode = fileperms($a['path']);
            if ($mode === false || !chmod($tmp,$mode & 0777) || !rename($tmp,$a['path']))
                throw new \RuntimeException('Atomická výměna souboru selhala.');
            clearstatcache(true,$a['path']);
            if (hash_file('sha256',$a['path']) !== $s['sha256'])
                throw new \RuntimeException('Kontrola uloženého souboru selhala.');
            // Existing URL, format, dimensions and thumbnail references are unchanged.
            // WordPress stores filesize in attachment metadata in newer versions.
            self::finalize_metadata($j);
            self::ack($j,$c);
        } finally { if (is_file($tmp)) @unlink($tmp); }
    }

    public static function download_preview() {
        self::advance();
        $j = get_option(self::JOB, []);
        $s = $j['result'] ?? [];
        if ((empty($j['preview']) && ($j['mode'] ?? '')!=='preview') || empty($s['preview_only']) || ($j['state'] ?? '') !== 'ready')
            throw new \RuntimeException('Náhled konverze není připraven.');
        $extensions = ['image/jpeg'=>'jpg','image/png'=>'png','image/webp'=>'webp','image/gif'=>'gif'];
        $ext = $extensions[$s['mime'] ?? ''] ?? '';
        if (!$ext || !preg_match('/^[a-f0-9]{64}$/D', $s['sha256'] ?? '') ||
            (int)($s['after_bytes'] ?? 0) <= 0 || (int)$s['after_bytes'] > self::MAX_BYTES)
            throw new \RuntimeException('Neplatná metadata náhledu.');
        $tmp = wp_tempnam('fmo-preview');
        if (!$tmp) throw new \RuntimeException('Nelze vytvořit dočasný soubor.');
        try {
            chmod($tmp,0600);
            $c = self::connection();
            self::request('GET','/jobs/'.$j['id'].'/result',$c['token'],null,false,$tmp);
            clearstatcache(true,$tmp);
            $info = getimagesize($tmp);
            if (!$info || $info['mime'] !== $s['mime'] || $info[0] !== (int)$s['width'] ||
                $info[1] !== (int)$s['height'] || filesize($tmp) !== (int)$s['after_bytes'] ||
                hash_file('sha256',$tmp) !== $s['sha256'])
                throw new \RuntimeException('Kontrola náhledu selhala.');
            if (headers_sent()) throw new \RuntimeException('Nelze odeslat soubor.');
            nocache_headers();
            header('Content-Type: '.$s['mime']);
            header('X-Content-Type-Options: nosniff');
            header('Content-Length: '.filesize($tmp));
            header('Content-Disposition: attachment; filename="fresh-media-'.absint($j['attachment_id']).'.'.$ext.'"');
            readfile($tmp);
        } finally { if (is_file($tmp)) @unlink($tmp); }
    }

    private static function finalize_metadata($j) {
        $meta = wp_get_attachment_metadata($j['attachment_id']);
        if (is_array($meta) && isset($meta['filesize'])) {
            $size = (int)$j['result']['after_bytes'];
            if ((int)$meta['filesize'] !== $size) {
                $meta['filesize'] = $size;
                wp_update_attachment_metadata($j['attachment_id'],$meta);
                $saved = wp_get_attachment_metadata($j['attachment_id']);
                if (!is_array($saved) || (int)($saved['filesize'] ?? 0) !== $size)
                    throw new \RuntimeException('Nepodařilo se potvrdit velikost v metadatech.');
            }
        }
    }

    private static function form_start() {
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><input type="hidden" name="action" value="fmo_remote">';
        wp_nonce_field('fmo_remote');
    }

    public static function page() {
        if (!current_user_can('manage_options')) return;
        $c=get_option(self::CONNECTION,[]); $j=get_option(self::JOB,[]);
        $notice=get_transient('fmo_remote_notice_'.get_current_user_id());
        delete_transient('fmo_remote_notice_'.get_current_user_id());
        echo '<div class="wrap"><h1>Fresh Media – pilot AI Engine</h1>';
        echo '<p>Lokální komprese a hromadná optimalizace jsou vypnuté. Pilot pracuje pouze s hlavním souborem jedné vybrané přílohy. Použij testovací web a kopii obrázku.</p>';
        if ($notice) echo '<p>'.esc_html($notice).'</p>';
        if (!$c) {
            self::form_start();
            echo '<label>E-mail účtu AI Engine <input type="email" name="email" required></label> <button class="button button-primary" name="operation" value="pair">Připojit</button></form>';
        } else {
            echo '<p>Stav: '.esc_html($c['state'] ?? '').' · Kód: '.esc_html($c['code'] ?? '').'</p><p><a href="https://aiengine.freshcrackers.cz/account/media" target="_blank" rel="noopener">Potvrdit připojení v AI Engine</a></p>';
            self::form_start();
            echo '<button class="button" name="operation" value="status">Ověřit připojení</button> ';
            if (!$j) echo '<button class="button" name="operation" value="disconnect">Zapomenout lokální připojení</button> (token odvolej také v AI Engine)';
            echo '</form>';
        }
        if (($c['state'] ?? '') === 'active' && !$j) {
            self::form_start();
            echo '<p><label>ID testovací přílohy <input type="number" min="1" name="attachment_id" required></label></p>';
            echo '<p><label>Režim <select name="mode"><option value="preview">Náhled konverze (bez změny originálu)</option><option value="same">Komprese při zachování URL, formátu a rozměrů</option></select></label></p>';
            echo '<p><label>Max. šířka náhledu <select name="preview_width"><option value="1400">1400 px – běžné obrázky</option><option value="1920">1920 px – header</option><option value="2560">2560 px – výjimka</option></select></label> <label>Formát <select name="preview_format"><option value="webp">WebP</option><option value="jpeg">JPEG</option><option value="original">Původní</option></select></label></p>';
            echo '<button class="button button-primary" name="operation" value="prepare">Připravit vzorek</button></form>';
        }
        if ($j) {
            echo '<h2>Úloha</h2><p>ID přílohy: '.esc_html($j['attachment_id']).' · Stav: '.esc_html($j['state']).'</p>';
            if (!empty($j['result']['after_bytes'])) echo '<p>Původní velikost: '.esc_html(size_format($j['bytes'])).' · Výsledek: '.esc_html(size_format($j['result']['after_bytes'])).'</p>';
            $error=get_option('fmo_remote_last_error','');
            if ($error) echo '<p>'.esc_html($error).'</p>';
            self::form_start();
            echo '<button class="button" name="operation" value="poll">Aktualizovat stav</button> ';
            if (!empty($j['preview'])) {
                echo '<p>Náhled konverze – originál se nemění. Nezapočítává se jako skutečná úspora.</p>';
                if (!empty($j['result']['width'])) echo '<p>Výstup: '.esc_html($j['result']['width'].' × '.$j['result']['height'].' · '.$j['result']['mime']).'</p>';
                if ($j['state'] === 'ready') echo '<button class="button button-primary" name="operation" value="download_preview">Stáhnout náhled</button> ';
            } elseif ($j['state'] === 'ready') echo '<button class="button button-primary" name="operation" value="apply">Potvrdit nahrazení souboru</button> ';
            if (in_array($j['state'],self::TERMINAL,true) || (!empty($j['preview']) && $j['state'] === 'ready')) echo '<button class="button" name="operation" value="clear">Uzavřít vzorek</button>';
            echo '</form>';
        }
        echo '</div>';
    }
}
