<?php
namespace Fresh_Media_Optimalizer;
if (!defined('ABSPATH')) exit;

/**
 * Main-file conversion, one attachment at a time. No local image encoder.
 * Same-format resize preserves the URL. Format changes use a verified redirect
 * for the exact old upload URL; the original is removed only after validation.
 * Existing derivative files/metadata are deliberately retained for this pilot.
 */
final class Migration {
    private static function path($url) {
        $p = wp_parse_url($url, PHP_URL_PATH);
        return is_string($p) ? rawurldecode($p) : '';
    }

    private static function origin($url) {
        $p = wp_parse_url($url);
        if (!is_array($p) || empty($p['host']) || !in_array($p['scheme'] ?? '', ['https','http'], true)
            || isset($p['user']) || isset($p['pass'])) return '';
        return strtolower($p['scheme'].'://'.$p['host']).':'.($p['port'] ?? ($p['scheme']==='https'?443:80));
    }

    private static function local_url($url) {
        $u = wp_get_upload_dir();
        $base = rtrim(self::path($u['baseurl']),'/').'/';
        return self::origin($url) !== '' && self::origin($url) === self::origin(home_url())
            && self::origin($url) === self::origin($u['baseurl'])
            && strpos(self::path($url),$base) === 0;
    }

    private static function alias_key($url) {
        return 'fmo_alias_'.hash('sha256',self::path($url));
    }

    public static function redirect() {
        // Only requests already resolving to a 404 for an image in local uploads.
        if (!is_404()) return;
        $uri = $_SERVER['REQUEST_URI'] ?? '';
        $path = self::path($uri);
        $u = wp_get_upload_dir();
        $prefix = rtrim(self::path($u['baseurl']),'/').'/';
        if (strpos($path,$prefix) !== 0 || !preg_match('/\.(?:png|jpe?g|webp|gif)$/iD',$path)) return;
        $alias = get_option('fmo_alias_'.hash('sha256',$path),false);
        if (!is_array($alias) || ($alias['path'] ?? '') !== $path) return;
        $id = absint($alias['id'] ?? 0);
        if (get_post_type($id) !== 'attachment') return;
        $url = wp_get_attachment_url($id);
        $file = get_attached_file($id,true);
        if (!$url || !self::local_url($url) || self::path($url) === $path || !$file || !is_file($file)) return;
        nocache_headers();
        if (wp_safe_redirect($url,302,'Fresh Media')) exit;
    }

    private static function http($url,$limit) {
        if (!self::local_url($url)) throw new \RuntimeException('URL není v lokálním uploads.');
        $r = wp_safe_remote_get(add_query_arg('fmo_verify',wp_generate_uuid4(),$url),
            ['timeout'=>8,'redirection'=>0,'sslverify'=>true,'limit_response_size'=>$limit,
             'headers'=>['Cache-Control'=>'no-cache']]);
        if (is_wp_error($r)) throw new \RuntimeException('HTTP kontrola obrázku selhala.');
        return $r;
    }

    private static function same_file($path,$sha) {
        return is_string($path) && is_file($path) && !is_link($path) && hash_file('sha256',$path)===$sha;
    }

    private static function metadata_ok($id,$m) {
        $meta = wp_get_attachment_metadata($id,true);
        return get_post_meta($id,'_wp_attached_file',true)===$m['new_rel']
            && get_post_mime_type($id)===$m['new_mime'] && is_array($meta)
            && ($meta['file'] ?? '')===$m['new_rel']
            && (int)($meta['width'] ?? 0)===$m['width'] && (int)($meta['height'] ?? 0)===$m['height']
            && (int)($meta['filesize'] ?? 0)===$m['bytes'];
    }

    private static function restore($id,$m) {
        // Refuse to overwrite any file modified by a third party during migration.
        if (!self::same_file($m['backup'],$m['old_sha']) && !self::same_file($m['old'],$m['old_sha']))
            throw new \RuntimeException('Chybí ověřená záloha. Obnova vyžaduje zásah správce.');
        if (file_exists($m['old']) && !self::same_file($m['old'],$m['old_sha'])
            && !($m['old']===$m['new'] && self::same_file($m['old'],$m['new_sha'])))
            throw new \RuntimeException('Původní cesta byla mezitím změněna. Záloha zachována.');
        if (!self::same_file($m['old'],$m['old_sha'])) {
            // Copy via same-directory temp + rename; retain backup until metadata is restored.
            $tmp = tempnam(dirname($m['old']),'.fmo-restore-');
            if (!$tmp || !copy($m['backup'],$tmp) || !chmod($tmp,$m['permissions'])
                || !rename($tmp,$m['old'])) {
                if ($tmp && is_file($tmp)) @unlink($tmp);
                throw new \RuntimeException('Obnova souboru selhala. Záloha zachována.');
            }
        }
        update_post_meta($id,'_wp_attached_file',$m['old_rel']);
        $post = wp_update_post(['ID'=>$id,'post_mime_type'=>$m['old_mime']],true);
        if (is_wp_error($post)) throw new \RuntimeException('Obnova typu přílohy selhala.');
        if ($m['old_meta'] === false) delete_post_meta($id,'_wp_attachment_metadata');
        else update_post_meta($id,'_wp_attachment_metadata',$m['old_meta']);
        clean_post_cache($id);
        if (get_post_meta($id,'_wp_attached_file',true)!==$m['old_rel']
            || get_post_mime_type($id)!==$m['old_mime']
            || wp_get_attachment_metadata($id,true)!==$m['old_meta'])
            throw new \RuntimeException('Obnova metadat nebyla potvrzena. Záloha zachována.');
        if ($m['alias_key']) {
            $current = get_option($m['alias_key'],false);
            if ($current !== false && $current !== $m['alias_value'] && $current !== $m['old_alias'])
                throw new \RuntimeException('Přesměrování změnil jiný proces. Záloha zachována.');
            if ($m['old_alias'] === false) delete_option($m['alias_key']);
            else update_option($m['alias_key'],$m['old_alias'],false);
        }
        if ($m['new']!==$m['old'] && file_exists($m['new'])) {
            if (!self::same_file($m['new'],$m['new_sha']) || !unlink($m['new']))
                throw new \RuntimeException('Výstup nelze bezpečně odstranit. Záloha zachována.');
        }
        if (file_exists($m['backup']) && !unlink($m['backup'])) throw new \RuntimeException('Zálohu nelze uklidit.');
    }

    private static function finish($id,$m) {
        if (!self::same_file($m['new'],$m['new_sha']) || !self::metadata_ok($id,$m))
            throw new \RuntimeException('Změněný soubor či metadata. Záloha zachována.');
        if ($m['new']!==$m['old'] && (file_exists($m['old']) || get_option($m['alias_key'],false)!==$m['alias_value']))
            throw new \RuntimeException('Původní URL nelze bezpečně uzavřít. Záloha zachována.');
        if (file_exists($m['backup']) && (!self::same_file($m['backup'],$m['old_sha']) || !unlink($m['backup'])))
            throw new \RuntimeException('Nepodařilo se odstranit dočasnou zálohu.');
        update_post_meta($id,'_fmo_optimized_sha',$m['new_sha']);
    }

    /** Return true when verified migration is ready to acknowledge; otherwise restored. */
    public static function recover(&$j,$save) {
        $m = $j['migration'] ?? null;
        if (!$m) return false;
        $id = $j['attachment_id'];
        if ($m['phase']==='verified') {
            self::finish($id,$m);
            return true;
        }
        self::restore($id,$m);
        unset($j['migration']);
        $save($j);
        return false;
    }

    public static function apply(&$j,$a,$tmp,$save) {
        $id = $j['attachment_id']; $s = $j['result'];
        $ext = ['image/jpeg'=>'jpg','image/png'=>'png','image/webp'=>'webp','image/gif'=>'gif'][$s['mime']] ?? '';
        if (!$ext || !self::same_file($a['path'],$a['sha256']) || !self::same_file($tmp,$s['sha256']))
            throw new \RuntimeException('Vstup nebo ověřený výstup se změnil.');
        $old_url = wp_get_attachment_url($id);
        if (!$old_url || !self::local_url($old_url))
            throw new \RuntimeException('Konverze vyžaduje lokální uploads na stejné doméně (bez CDN).');
        $rel = get_post_meta($id,'_wp_attached_file',true);
        $u = wp_get_upload_dir();
        if (!is_string($rel) || !$rel || realpath(trailingslashit($u['basedir']).$rel)!==$a['path'])
            throw new \RuntimeException('Neplatná cesta metadat přílohy.');
        $other = get_posts(['post_type'=>'attachment','post_status'=>'any','fields'=>'ids','numberposts'=>1,
            'post__not_in'=>[$id],'meta_key'=>'_wp_attached_file','meta_value'=>$rel,'suppress_filters'=>true]);
        if ($other) throw new \RuntimeException('Soubor používá více příloh; automatická výměna není bezpečná.');
        $new = $a['path']; $new_rel = $rel;
        $alias_key = ''; $alias_value = false; $old_alias = false;
        if ($s['mime']!==$a['mime']) {
            $new_name = wp_unique_filename(dirname($a['path']),pathinfo($a['path'],PATHINFO_FILENAME).'.'.$ext);
            $new = dirname($a['path']).DIRECTORY_SEPARATOR.$new_name;
            $new_rel = (dirname($rel)==='.'?'':trailingslashit(dirname($rel))).$new_name;
            if ($new===$a['path'] || file_exists($new)) throw new \RuntimeException('Cílový soubor již existuje.');
            $alias_key = self::alias_key($old_url);
            $alias_value = ['path'=>self::path($old_url),'id'=>$id];
            $old_alias = get_option($alias_key,false);
            if ($old_alias!==false && $old_alias!==$alias_value)
                throw new \RuntimeException('Původní URL má jiné přesměrování.');
        }
        $old_meta = wp_get_attachment_metadata($id,true);
        $permissions = fileperms($a['path']) & 0777;
        $backup = tempnam(dirname($a['path']),'.fmo-backup-');
        if (!$backup || !copy($a['path'],$backup) || !chmod($backup,0600) || !self::same_file($backup,$a['sha256'])) {
            if ($backup && is_file($backup)) @unlink($backup);
            throw new \RuntimeException('Nelze vytvořit ověřenou zálohu.');
        }
        $m = ['phase'=>'prepared','old'=>$a['path'],'new'=>$new,'backup'=>$backup,
            'old_sha'=>$a['sha256'],'new_sha'=>$s['sha256'],'old_rel'=>$rel,'new_rel'=>$new_rel,
            'old_mime'=>$a['mime'],'new_mime'=>$s['mime'],'old_meta'=>$old_meta,'permissions'=>$permissions,
            'alias_key'=>$alias_key,'alias_value'=>$alias_value,'old_alias'=>$old_alias,
            'width'=>(int)$s['width'],'height'=>(int)$s['height'],'bytes'=>(int)$s['after_bytes']];
        $j['migration']=$m;
        try {
            $save($j); // durable intent before any live path changes
            if (!chmod($tmp,$permissions) || !self::same_file($a['path'],$a['sha256']))
                throw new \RuntimeException('Originál se změnil nebo nelze nastavit práva.');
            // link() is exclusive for a new filename; rename() is atomic for same path.
            if ($new===$a['path'] ? !rename($tmp,$new) : !link($tmp,$new))
                throw new \RuntimeException('Bezpečné uložení výstupu selhalo.');
            if (!self::same_file($new,$s['sha256'])) throw new \RuntimeException('Uložený soubor nesouhlasí.');
            update_attached_file($id,$new);
            $post = wp_update_post(['ID'=>$id,'post_mime_type'=>$s['mime']],true);
            if (is_wp_error($post)) throw new \RuntimeException('Změna MIME přílohy selhala.');
            $meta = is_array($old_meta)?$old_meta:[];
            $meta['file']=$new_rel; $meta['width']=$m['width']; $meta['height']=$m['height']; $meta['filesize']=$m['bytes'];
            if (isset($meta['image_meta']['orientation'])) $meta['image_meta']['orientation']=1;
            wp_update_attachment_metadata($id,$meta);
            clean_post_cache($id);
            if (!self::metadata_ok($id,$m)) throw new \RuntimeException('Nová metadata se nepodařilo ověřit.');
            $new_url = wp_get_attachment_url($id);
            if (!$new_url || !self::local_url($new_url)) throw new \RuntimeException('Nová URL není lokální.');
            if ($alias_key) {
                if (self::path($new_url)===self::path($old_url)) throw new \RuntimeException('Nová URL se nezměnila.');
                update_option($alias_key,$alias_value,false);
                if (get_option($alias_key,false)!==$alias_value || !self::same_file($a['path'],$a['sha256']) || !unlink($a['path']))
                    throw new \RuntimeException('Původní URL nelze bezpečně přesměrovat.');
                $r = self::http($old_url,4096);
                if (wp_remote_retrieve_response_code($r)!==302 || wp_remote_retrieve_header($r,'location')!==$new_url)
                    throw new \RuntimeException('Původní URL nepřesměrovává. Originál bude obnoven.');
            }
            $r = self::http($new_url,$m['bytes']+1);
            if (wp_remote_retrieve_response_code($r)!==200 || hash('sha256',wp_remote_retrieve_body($r))!==$m['new_sha']
                || strtolower(trim(explode(';',(string)wp_remote_retrieve_header($r,'content-type'))[0]))!==$m['new_mime'])
                throw new \RuntimeException('HTTP kontrola výstupu selhala. Originál bude obnoven.');
            $m['phase']='verified'; $j['migration']=$m;
            $save($j);
            self::finish($id,$m);
        } catch (\Throwable $e) {
            if (($j['migration']['phase'] ?? '')!=='verified') {
                self::restore($id,$m);
                unset($j['migration']);
                $save($j);
            }
            throw $e;
        }
    }
}
