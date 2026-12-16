<?php
// Isolated filesystem/metadata/HTTP contract simulation. Live WordPress/LiteSpeed
// acceptance is intentionally separate; no WordPress server is assumed in CI.
define('ABSPATH',__DIR__);
function check($condition,$message) { if (!$condition) throw new RuntimeException($message); }
function wp_parse_url($u,$component=-1) { return parse_url($u,$component); }
function home_url() { return 'https://test.example'; }
function wp_get_upload_dir() { return ['basedir'=>$GLOBALS['dir'],'baseurl'=>home_url().'/uploads']; }
function trailingslashit($p) { return rtrim($p,'/').'/'; }
function get_post_meta($id,$key,$single) { return $GLOBALS['meta'][$key] ?? ''; }
function update_post_meta($id,$key,$v) { $GLOBALS['meta'][$key]=$v; return true; }
function delete_post_meta($id,$key) { unset($GLOBALS['meta'][$key]); }
function wp_get_attachment_metadata($id,$unfiltered=false) { return $GLOBALS['meta']['_wp_attachment_metadata'] ?? false; }
function wp_update_attachment_metadata($id,$v) { return update_post_meta($id,'_wp_attachment_metadata',$v); }
function wp_get_attachment_url($id) { return home_url().'/uploads/'.get_post_meta($id,'_wp_attached_file',true); }
function update_attached_file($id,$p) { update_post_meta($id,'_wp_attached_file',basename($p)); }
function get_post_mime_type($id) { return $GLOBALS['mime']; }
function wp_update_post($p,$error=false) { $GLOBALS['mime']=$p['post_mime_type']; return 1; }
function clean_post_cache($id) {}
function get_posts($q) { return []; }
function wp_unique_filename($dir,$n) { return $n; }
function get_option($k,$d=false) { return $GLOBALS['options'][$k] ?? $d; }
function update_option($k,$v,$a=false) { $GLOBALS['options'][$k]=$v; }
function delete_option($k) { unset($GLOBALS['options'][$k]); }
function wp_generate_uuid4() { return '00000000-0000-4000-8000-000000000001'; }
function add_query_arg($k,$v,$u) { return $u.'?'.$k.'='.$v; }
function is_wp_error($v) { return false; }
function wp_remote_retrieve_response_code($r) { return $r['status']; }
function wp_remote_retrieve_header($r,$k) { return $r[$k] ?? ''; }
function wp_remote_retrieve_body($r) { return $r['body'] ?? ''; }
function wp_safe_remote_get($url,$args) {
    $path=parse_url($url,PHP_URL_PATH); $file=$GLOBALS['dir'].'/'.basename($path);
    if (is_file($file)) {
        $body=file_get_contents($file);
        if ($GLOBALS['http_mode']==='corrupt') $body='unexpected';
        return ['status'=>200,'body'=>$body,'content-type'=>$GLOBALS['mime']];
    }
    $alias=get_option('fmo_alias_'.hash('sha256',$path),false);
    if ($alias && $GLOBALS['http_mode']!=='missing_alias')
        return ['status'=>302,'location'=>wp_get_attachment_url(1)];
    return ['status'=>404];
}
require __DIR__.'/../wordpress/fresh-media-optimalizer/includes/class-fmo-migration.php';
use Fresh_Media_Optimalizer\Migration;
function run_case($mode,$same=false,$crash=false) {
    $GLOBALS['dir']=sys_get_temp_dir().'/fmo-test-'.bin2hex(random_bytes(6));
    mkdir($GLOBALS['dir'],0700);
    $old=$GLOBALS['dir'].'/sample.png'; $new=$GLOBALS['dir'].'/sample.jpg';
    file_put_contents($old,str_repeat('original',100));
    $tmp=tempnam($GLOBALS['dir'],'.fmo-test-'); file_put_contents($tmp,'optimized');
    $meta=['file'=>'sample.png','width'=>2000,'height'=>1500,'filesize'=>800,'sizes'=>['thumb'=>['file'=>'sample-150x150.png']]];
    $GLOBALS['meta']=['_wp_attached_file'=>'sample.png','_wp_attachment_metadata'=>$meta];
    $GLOBALS['mime']='image/png'; $GLOBALS['options']=[]; $GLOBALS['http_mode']=$mode;
    $a=['path'=>$old,'sha256'=>hash_file('sha256',$old),'mime'=>'image/png'];
    $j=['attachment_id'=>1,'result'=>['mime'=>$same?'image/png':'image/jpeg','sha256'=>hash_file('sha256',$tmp),
        'width'=>1400,'height'=>1050,'after_bytes'=>9]];
    $durable=[]; $saves=0;
    $save=static function($v) use (&$durable,&$saves,$crash) {
        $saves++;
        if ($crash && $saves===2) throw new RuntimeException('simulated crash before verified journal save');
        $durable=$v;
    };
    try {
        $failed=false;
        try { Migration::apply($j,$a,$tmp,$save); }
        catch (Throwable $e) { $failed=true; }
        if ($crash) {
            check($failed && ($durable['migration']['phase'] ?? '')==='prepared','expected durable prepared journal');
            $j=$durable; $saves=3;
            check(!Migration::recover($j,$save),'prepared journal should roll back');
        }
        if ($mode!=='ok' || $crash) {
            check($failed,'expected rollback');
            check(is_file($old) && hash_file('sha256',$old)===$a['sha256'],'original restored');
            check(!file_exists($new),'converted file removed');
            check($GLOBALS['meta']['_wp_attachment_metadata']===$meta && $GLOBALS['mime']==='image/png','metadata restored');
            check(empty($GLOBALS['options']) && empty($j['migration']),'alias and journal removed');
        } else {
            check(!$failed,'conversion must succeed');
            check(is_file($same?$old:$new),'output installed');
            check($same || !file_exists($old),'obsolete source removed');
            check($GLOBALS['meta']['_wp_attachment_metadata']['width']===1400,'width updated');
            check($GLOBALS['meta']['_wp_attachment_metadata']['sizes']===$meta['sizes'],'derivatives preserved');
            check(Migration::recover($j,$save),'verified journal recovers idempotently');
        }
        check(!glob($GLOBALS['dir'].'/.fmo-backup-*'),'backup removed after success or rollback');
    } finally {
        foreach (glob($GLOBALS['dir'].'/{*,.*}',GLOB_BRACE) as $p) if (is_file($p)) unlink($p);
        rmdir($GLOBALS['dir']);
    }
}
run_case('ok');
run_case('ok',true);
run_case('missing_alias');
run_case('corrupt');
run_case('corrupt',true);
run_case('ok',false,true);
echo "Fresh Media migration contract OK\n";
