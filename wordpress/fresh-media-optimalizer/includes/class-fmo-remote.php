<?php
namespace Fresh_Media_Optimalizer;
if (!defined('ABSPATH')) exit;
require_once __DIR__.'/class-fmo-migration.php';

/** Remote-only, single-attachment pilot. No image editor is called locally. */
class Remote {
    const API = 'https://aiengine.freshcrackers.cz/v1/media';
    const CONNECTION = 'fmo_remote_connection';
    const STANDARD = 'fmo_remote_standard';
    const OVERRIDES = 'fmo_remote_overrides';
    const BATCH = 'fmo_remote_batch';
    const JOB = 'fmo_remote_job';
    const INVENTORY = 'fmo_remote_inventory';
    const LIBRARY_BATCH = 10;
    const CRON = 'fmo_remote_poll';
    const MAX_BYTES = 16777216;
    const TERMINAL = ['acked','failed','expired','cancelled','changed','previewed','rejected'];

    public static function boot() {
        add_action('admin_menu', [__CLASS__, 'menu']);
        add_action('admin_enqueue_scripts', [__CLASS__, 'enqueue_admin']);
        add_action('template_redirect',[Migration::class,'redirect'],0);
        add_filter('bulk_actions-upload',static function($actions) {
            $actions['fmo_optimize']='Fresh Media – optimalizovat vybrané';
            return $actions;
        });
        add_filter('handle_bulk_actions-upload',static function($url,$action,$ids) {
            if ($action!=='fmo_optimize' || !current_user_can('manage_options')) return $url;
            return add_query_arg(['page'=>'fresh-media-optimalizer',
                'fmo_ids'=>implode(',',array_slice(array_map('absint',$ids),0,50)),
                'fmo_truncated'=>count($ids)>50?1:0],admin_url('upload.php'));
        },10,3);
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
        self::schedule();
    }

    private static function schedule() {
        $job=get_option(self::JOB,[]); $batch=get_option(self::BATCH,[]);
        $active = $batch ? empty($batch['paused']) && (int)$batch['index']<count($batch['ids'])
                         : $job && empty($job['paused']) && !in_array($job['state'] ?? '',self::TERMINAL,true);
        if (!empty($batch['library'])) $active=self::library_active($batch,$job);
        $inventory=get_option(self::INVENTORY,[]);
        $active=$active || (!empty($inventory['running']) || !empty($inventory['dirty']));
        if ($active && !wp_next_scheduled(self::CRON))
            wp_schedule_event(time()+60,'fmo_remote_minute',self::CRON);
        elseif (!$active && wp_next_scheduled(self::CRON)) wp_clear_scheduled_hook(self::CRON);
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
        if ($status===429 || $status===503) throw new \RuntimeException('Služba je dočasně nedostupná.', $status);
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
            $info['mime'] !== get_post_mime_type($id) || $info[0]*$info[1]>20000000)
            throw new \RuntimeException('Nepodporovaný soubor nebo nesouhlasí MIME.');
        $sha = hash_file('sha256', $path);
        if (!$sha) throw new \RuntimeException('Soubor nelze ověřit.');
        return ['path'=>$path,'sha256'=>$sha,'bytes'=>$size,'mime'=>$info['mime'],'width'=>$info[0],'height'=>$info[1]];
    }

    private static function library_active($b,$j) {
        return !empty($b['library']) && empty($b['complete']) && (empty($b['paused']) || (!empty($b['drain']) && $j));
    }
    private static function touch_inventory() {
        $i=get_option(self::INVENTORY,[]);
        if ($i) { $i['dirty']=true; update_option(self::INVENTORY,$i,false); }
    }
    private static function library_summary($b,$j) {
        if (empty($b['library'])) $b=[];
        $state=!$b?'idle':(!empty($b['complete'])?'complete':(!empty($b['drain'])?'draining':(!empty($b['paused'])?'paused':'running')));
        return ['state'=>$state,'total'=>(int)($b['total']??0),'scanned'=>(int)($b['scanned']??0),
            'acked'=>(int)($b['acked']??0),'skipped'=>(int)($b['skipped']??0),'failed'=>(int)($b['failed']??0),
            'saved_bytes'=>(int)($b['saved_bytes']??0),'current'=>$b?(int)($j['attachment_id']??0):0,'updated'=>(int)($b['updated']??0)];
    }
    private static function library_control($action) {
        $b=get_option(self::BATCH,[]); $j=get_option(self::JOB,[]);
        if ($action==='start_library') {
            if (!empty($b['library']) && empty($b['complete'])) {
                if (!empty($j['admission_rejected'])) { unset($j['admission_rejected']); self::save_job($j); }
                $b['paused']=false; $b['drain']=false; $b['reset']=false; $b['retry_count']=0; $b['retry_at']=0; self::save_batch($b); return;
            }
            if (!self::finished($j,$b)) throw new \RuntimeException('Nejdřív dokonči ruční test nebo aktivní dávku.');
            if (empty($_POST['accept_charge'])) throw new \RuntimeException('Potvrď účtování za přijatý obrázek.');
            $i=get_option(self::INVENTORY,[]);
            if (!$i || !empty($i['running'])) throw new \RuntimeException('Nejdřív dokonči analýzu knihovny.');
            $c=self::connection();
            if (($c['state']??'')!=='active') throw new \RuntimeException('Nejdřív ověř připojení.');
            $mode=sanitize_key($_POST['library_mode']??'convert');
            if (!in_array($mode,['convert','same'],true)) throw new \RuntimeException('Neplatný režim.');
            if ($mode==='convert' && !get_option('fmo_remote_verified_conversion',false))
                throw new \RuntimeException('Nejdřív ověř skutečnou konverzi jednoho obrázku a jeho původní URL, nebo zvol zachování formátu.');
            $overrides=self::effective_policy();
            if ($j) delete_option(self::JOB);
            delete_option('fmo_remote_last_error');
            self::save_batch(['library'=>true,'ids'=>[],'index'=>0,'cursor'=>0,'horizon'=>(int)$i['cursor'],
                'total'=>(int)$i['total'],'scanned'=>0,'acked'=>0,'skipped'=>0,'failed'=>0,'saved_bytes'=>0,
                'mode'=>$mode,'overrides'=>$overrides,'force'=>false,'paused'=>false,'complete'=>false,'results'=>[],
                'started'=>time(),'retry_count'=>0,'retry_at'=>0]); return;
        }
        if (empty($b['library'])) throw new \RuntimeException('Není spuštěná optimalizace knihovny.');
        $unsubmitted=$j && empty($j['id']) && empty($j['admission_started']) && empty($j['migration']);
        if ($action==='reset_library' && (!$j || $unsubmitted || !empty($j['admission_rejected']))) {
            if ($j) delete_option(self::JOB);
            delete_option(self::BATCH); self::touch_inventory(); return;
        }
        // Drain one already admitted or uncertain job. Never admit a new one.
        $b['paused']=true; $b['drain']=$j && !$unsubmitted && empty($j['admission_rejected']); $b['reset']=$action==='reset_library';
        $b['retry_at']=0; $b['retry_count']=0; self::save_batch($b);
    }
    private static function library_record(&$b,$j,$state) {
        $id=(int)$j['attachment_id'];
        // Replay after saving the batch but before deleting the job must not count twice.
        if ((int)($b['ids'][$b['index']]??0)!==$id) return;
        $b['index']++; $b['cursor']=$id; $b['scanned']++;
        if ($state==='acked') {
            $b['acked']++;
            $b['saved_bytes']+=max(0,(int)$j['bytes']-(int)($j['result']['after_bytes']??$j['bytes']));
        } elseif ($state==='skipped') $b['skipped']++;
        else {
            $b['failed']++;
            if (!empty($j['id']) && !empty($j['sha256'])) update_post_meta($id,'_fmo_auto_attempt_sha',$j['sha256']);
            $b['paused']=true; $b['drain']=false;
        }
        $b['results'][]=['id'=>$id,'state'=>$state]; $b['retry_count']=0; $b['retry_at']=0;
        self::save_batch($b);
    }
    private static function library_step($b) {
        $j=get_option(self::JOB,[]);
        if (!self::library_active($b,$j) || time()<(int)($b['retry_at']??0)) return;
        if (!$j) {
            if ((int)$b['index']>=count($b['ids'])) {
                global $wpdb;
                $ids=$wpdb->get_col($wpdb->prepare("SELECT ID FROM {$wpdb->posts} WHERE post_type='attachment' AND post_mime_type LIKE 'image/%%' AND ID>%d AND ID<=%d ORDER BY ID ASC LIMIT %d",(int)$b['cursor'],(int)$b['horizon'],self::LIBRARY_BATCH));
                if (!is_array($ids) || !empty($wpdb->last_error)) throw new \RuntimeException('Nelze načíst další dávku.');
                $b['ids']=array_map('intval',$ids); $b['index']=0; $b['results']=[];
                if (!$ids) { $b['complete']=true; $b['total']=$b['scanned']; self::save_batch($b); return; }
                self::save_batch($b);
            }
            // Cheap skips may consume this bounded window; only one real job is admitted.
            while ((int)$b['index']<count($b['ids'])) {
                $id=(int)$b['ids'][$b['index']];
                if (get_post_meta($id,'_fmo_optimized_sha',true) || !in_array(get_post_mime_type($id),['image/jpeg','image/png','image/webp'],true)) {
                    self::library_record($b,['attachment_id'=>$id],'skipped'); continue;
                }
                try { self::create_job($id,$b['mode'],$b['overrides']); }
                catch (\RuntimeException $e) {
                    if (get_option(self::JOB) || strpos($e->getMessage(),'uložit stav')!==false) throw $e;
                    self::library_record($b,['attachment_id'=>$id],'skipped'); continue;
                }
                $j=get_option(self::JOB,[]);
                if (get_post_meta($id,'_fmo_auto_attempt_sha',true)===$j['sha256']) {
                    $j['state']='changed'; $j['auto_skip']=true; self::save_job($j);
                }
                break;
            }
            if (!$j) return;
        }
        // Also check a persisted local job after a restart before any POST.
        if (empty($j['id']) && ($j['state']??'')==='local' && get_post_meta($j['attachment_id'],'_fmo_auto_attempt_sha',true)===$j['sha256']) {
            $j['state']='changed'; $j['auto_skip']=true; self::save_job($j);
        }
        self::advance();
        $j=get_option(self::JOB,[]);
        if (($j['state']??'')==='ready') { self::apply(false); $j=get_option(self::JOB,[]); }
        if ($j && in_array($j['state'],self::TERMINAL,true) && empty($j['migration'])) {
            self::library_record($b,$j,!empty($j['auto_skip'])?'skipped':$j['state']);
            delete_option(self::JOB);
            if (!empty($b['reset'])) { delete_option(self::BATCH); self::touch_inventory(); }
            elseif (!empty($b['paused'])) { $b['drain']=false; self::save_batch($b); }
        }
    }

    private static function finished($job,$batch) {
        return (!$job || (empty($job['migration']) && in_array($job['state'] ?? '',self::TERMINAL,true)))
            && (!$batch || (!empty($batch['library']) ? !empty($batch['complete']) : (int)$batch['index']>=count($batch['ids'])));
    }

    private static function inventory_start() {
        $c=self::connection();
        if (($c['state'] ?? '')!=='active') throw new \RuntimeException('Nejdřív ověř připojení.');
        $cache=get_option(self::STANDARD,[]);
        $standard=$cache['standard'] ?? self::sync_standard();
        $policy=array_replace($standard,(array)get_option(self::OVERRIDES,[]));
        global $wpdb;
        $total=(int)$wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->posts} WHERE post_type='attachment' AND post_mime_type LIKE 'image/%'");
        update_option(self::INVENTORY,['running'=>true,'dirty'=>true,'cursor'=>0,'total'=>$total,
            'scanned'=>0,'local'=>0,'bytes'=>0,'eligible'=>0,'candidate_bytes'=>0,'marked'=>0,
            'potential_bytes'=>0,'candidates'=>[],'target'=>max(0,(int)($policy['target_kb'] ?? 250))*1024,
            'updated'=>time(),'last_report'=>0,'attempts'=>0,'next_report'=>0],false);
        self::inventory_step();
    }

    private static function inventory_step() {
        $i=get_option(self::INVENTORY,[]);
        if (empty($i['running'])) return;
        global $wpdb;
        // Cursor by attachment ID, bounded filesystem metadata work; no decoding or hashing.
        $rows=$wpdb->get_results($wpdb->prepare("SELECT ID,post_mime_type FROM {$wpdb->posts} WHERE post_type='attachment' AND post_mime_type LIKE 'image/%%' AND ID>%d ORDER BY ID ASC LIMIT 100",(int)$i['cursor']));
        if (!is_array($rows)) throw new \RuntimeException('Knihovnu nelze načíst.');
        $base=realpath(wp_get_upload_dir()['basedir']);
        foreach ($rows as $row) {
            $id=(int)$row->ID;
            $i['cursor']=$id; $i['scanned']++;
            $raw=get_attached_file($id,true);
            $path=$raw ? realpath($raw) : false;
            if (!$base || !$path || is_link($raw) || strpos($path,$base.DIRECTORY_SEPARATOR)!==0 || !is_readable($path) || !is_file($path)) continue;
            $bytes=filesize($path);
            if ($bytes===false) continue;
            $i['local']++; $i['bytes']+=$bytes;
            if (get_post_meta($id,'_fmo_optimized_sha',true)) { $i['marked']++; continue; }
            if (!$bytes || $bytes>self::MAX_BYTES || !in_array($row->post_mime_type,['image/jpeg','image/png','image/webp'],true)) continue;
            $i['eligible']++; $i['candidate_bytes']+=$bytes;
            if ($i['target']>0) $i['potential_bytes']+=max(0,$bytes-$i['target']);
            if (count($i['candidates'])<50) $i['candidates'][]=$id;
        }
        $i['running']=count($rows)===100;
        $i['total']=max($i['total'],$i['scanned']);
        if (!$i['running']) $i['total']=$i['scanned'];
        $i['updated']=time(); $i['dirty']=true;
        update_option(self::INVENTORY,$i,false);
    }

    private static function inventory_report() {
        $i=get_option(self::INVENTORY,[]);
        if (empty($i['dirty']) || time()<(int)($i['next_report'] ?? 0)
            || (!empty($i['running']) && time()-(int)($i['last_report'] ?? 0)<300)) return;
        try {
            $c=self::connection();
            $data=array_intersect_key($i,array_flip(['total','scanned','local','bytes','eligible','candidate_bytes','marked','potential_bytes','target']));
            $data['complete']=empty($i['running']);
            $data['run']=self::library_summary(get_option(self::BATCH,[]),get_option(self::JOB,[]));
            self::request('POST','/inventory',$c['token'],$data);
            $i['dirty']=false; $i['last_report']=time(); $i['attempts']=0; $i['next_report']=0;
            unset($i['report_error']);
        } catch (\Throwable $e) {
            $i['attempts']=(int)($i['attempts'] ?? 0)+1;
            $i['next_report']=time()+300;
            $i['report_error']=substr($e->getMessage(),0,200);
            if ($i['attempts']>=3) $i['dirty']=false;
        }
        update_option(self::INVENTORY,$i,false);
    }

    private static function connection() {
        $c = get_option(self::CONNECTION, []);
        if (empty($c['token'])) throw new \RuntimeException('Nejdřív připoj účet AI Engine.');
        return $c;
    }

    private static function save_batch($batch) {
        if (!empty($batch['library'])) $batch['updated']=time();
        update_option(self::BATCH,$batch,false);
        if (get_option(self::BATCH,[])!==$batch) throw new \RuntimeException('Nelze uložit stav dávky.');
        if (!empty($batch['library'])) self::touch_inventory();
    }

    private static function sync_standard() {
        $c=self::connection();
        $s=self::request('GET','/standard',$c['token']);
        if (empty($s['version']) || !is_array($s['standard'] ?? null)
            || array_diff(['format','png_format','alpha_format','max_width','quality','target_kb'],array_keys($s['standard'])))
            throw new \RuntimeException('AI Engine neposkytuje podporovaný standard.');
        update_option(self::STANDARD,$s,false);
        return $s['standard'];
    }

    private static function override_values($prefix) {
        $allowed=['format'=>['JPEG','WEBP','original'],'png_format'=>['inherit','JPEG','WEBP','PNG','original'],
            'alpha_format'=>['PNG','WEBP','original','auto'],'max_width'=>[0,800,1200,1400,1600,1920,2560],
            'quality'=>range(50,100),'target_kb'=>[0,150,250,500]];
        $result=[];
        foreach ($allowed as $key=>$values) {
            $raw=wp_unslash($_POST[$prefix.$key] ?? '');
            if (!is_string($raw)) throw new \RuntimeException('Neplatná výjimka.');
            if ($raw==='') continue;
            $value=is_int($values[0]) && ctype_digit($raw)?(int)$raw:$raw;
            if (!in_array($value,$values,true)) throw new \RuntimeException('Neplatná výjimka: '.$key);
            $result[$key]=$value;
        }
        return $result;
    }

    private static function effective_policy() {
        $cache=get_option(self::STANDARD,[]);
        $standard=$cache['standard'] ?? self::sync_standard();
        return array_replace($standard,(array)get_option(self::OVERRIDES,[]),self::override_values('job_'));
    }

    private static function create_job($id,$mode,$overrides,$force=false) {
        $a=self::asset($id);
        if (!$force && get_post_meta($id,'_fmo_optimized_sha',true)===$a['sha256'])
            throw new \RuntimeException('Obrázek je již optimalizovaný. Povol opakování pouze záměrně.');
        $j=['attachment_id'=>$id,'key'=>hash('sha256',wp_generate_uuid4()),'sha256'=>$a['sha256'],
            'bytes'=>$a['bytes'],'mime'=>$a['mime'],'width'=>$a['width'],'height'=>$a['height'],
            'state'=>'local','mode'=>$mode,'overrides'=>$overrides];
        self::save_job($j);
        delete_option('fmo_remote_last_error');
    }

    private static function save_job($job) {
        $old=get_option(self::JOB,[]);
        if (($old['state']??null)!==$job['state'] || ($old['key']??null)!==($job['key']??null))
            $job['changed_at']=time();
        else $job['changed_at']=$old['changed_at']??time();
        update_option(self::JOB,$job,false);
        if (get_option(self::JOB,[])!==$job) throw new \RuntimeException('Nelze bezpečně uložit stav úlohy.');
        if (!empty(get_option(self::BATCH,[])['library'])) self::touch_inventory();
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
                if (in_array($action,['apply','clear','poll'],true) && (get_option(self::JOB,[])['key']??'')!==($_POST['previous_key']??''))
                    throw new \RuntimeException('Úloha se změnila. Zkontroluj aktuální stav.');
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
                    if ($c['state']==='active') self::sync_standard();
                } elseif ($action === 'sync') {
                    self::sync_standard();
                } elseif ($action === 'settings') {
                    update_option(self::OVERRIDES,self::override_values('site_'),false);
                } elseif (in_array($action,['start_library','pause_library','reset_library'],true)) {
                    self::library_control($action); self::inventory_report();
                } elseif ($action === 'inventory') {
                    $b=get_option(self::BATCH,[]);
                    if (!empty($b['library']) && empty($b['complete'])) throw new \RuntimeException('Analýzu obnov po dokončení nebo resetu knihovny.');
                    self::inventory_start();
                    self::inventory_report();
                } elseif ($action === 'repeat') {
                    $j=get_option(self::JOB,[]);
                    if (!$j || get_option(self::BATCH) || !self::finished($j,[]) ||
                        !hash_equals((string)($j['key']??''),(string)($_POST['previous_key']??'')) ||
                        empty($j['key']) || empty($_POST['accept_charge']))
                        throw new \RuntimeException('Úloha se změnila. Zkontroluj aktuální stav.');
                    $mode=!empty($j['preview'])?'preview':($j['mode']??'same');
                    self::create_job($j['attachment_id'],$mode,$j['overrides']??[],true);
                    self::advance();
                } elseif ($action === 'prepare' || $action === 'test_first') {
                    $previous=get_option(self::JOB,[]); $previous_batch=get_option(self::BATCH,[]);
                    if (!self::finished($previous,$previous_batch))
                        throw new \RuntimeException('Nejdřív dokonči nebo pozastav a uzavři aktivní práci.');
                    $raw=wp_unslash($_POST['attachment_ids'] ?? ($_POST['attachment_id'] ?? ''));
                    if (!is_string($raw) || !preg_match('/^\s*\d+(?:[\s,]+\d+)*\s*$/D',$raw))
                        throw new \RuntimeException('Vyber obrázek z knihovny médií.');
                    $ids=array_values(array_unique(array_filter(array_map('absint',preg_split('/[\s,]+/',trim($raw))))));
                    if (!$ids || count($ids)>50) throw new \RuntimeException('Dávka musí mít 1–50 obrázků.');
                    if ($action==='test_first') $ids=array_slice($ids,0,1);
                    $mode=$action==='test_first'?'preview':sanitize_key($_POST['mode'] ?? 'convert');
                    if (!in_array($mode,['convert','preview','same'],true)) throw new \RuntimeException('Neplatný režim.');
                    if (empty($_POST['accept_charge'])) throw new \RuntimeException('Potvrď účtování za přijatý obrázek.');
                    $overrides=self::effective_policy();
                    $force=!empty($_POST['force']);
                    if (count($ids)>1) {
                        if ($mode==='preview') throw new \RuntimeException('Náhled testuj po jednom obrázku.');
                        if ($mode==='convert' && !get_option('fmo_remote_verified_conversion',false))
                            throw new \RuntimeException('Nejdřív na tomto webu ověř jednu skutečnou změnu formátu a původní URL.');
                        if (empty($_POST['auto_apply'])) throw new \RuntimeException('Dávka vyžaduje potvrzení automatické výměny.');
                        if ($previous) delete_option(self::JOB);
                        self::save_batch(['ids'=>$ids,'index'=>0,'mode'=>$mode,'overrides'=>$overrides,
                            'force'=>$force,'paused'=>false,'results'=>[]]);
                        self::batch_step();
                    } else {
                        if ($previous_batch) delete_option(self::BATCH);
                        self::create_job($ids[0],$mode,$overrides,$force);
                        self::advance();
                    }
                } elseif ($action === 'poll') {
                    if (get_option(self::BATCH)) {
                        $batch=get_option(self::BATCH);
                        if (!empty($batch['library'])) { self::library_step($batch); self::inventory_report(); return; }
                        if (!empty($batch['paused'])) throw new \RuntimeException('Dávka je pozastavena. Obnov ji nebo ukonči.');
                        self::batch_step();
                    } else {
                        $j=get_option(self::JOB,[]);
                        if ($j && !empty($j['paused'])) { unset($j['paused']); self::save_job($j); }
                        self::advance();
                    }
                } elseif ($action === 'apply') {
                    if (!empty(get_option(self::BATCH,[])['library'])) throw new \RuntimeException('Použij ovládání optimalizace knihovny.');
                    self::apply();
                } elseif ($action === 'resume_batch') {
                    if (!empty(get_option(self::BATCH,[])['library'])) throw new \RuntimeException('Použij ovládání optimalizace knihovny.');
                    $batch=get_option(self::BATCH,[]);
                    if (!$batch) throw new \RuntimeException('Dávka neexistuje.');
                    $batch['paused']=false; self::save_batch($batch);
                    self::batch_step();
                } elseif ($action === 'stop_batch') {
                    if (!empty(get_option(self::BATCH,[])['library'])) throw new \RuntimeException('Použij ovládání optimalizace knihovny.');
                    $batch=get_option(self::BATCH,[]);
                    if ($batch) { $batch['paused']=true; self::save_batch($batch); }
                } elseif ($action === 'close_batch') {
                    if (!empty(get_option(self::BATCH,[])['library'])) throw new \RuntimeException('Použij ovládání optimalizace knihovny.');
                    if (get_option(self::JOB)) throw new \RuntimeException('Nejdřív uzavři právě zpracovávanou úlohu.');
                    delete_option(self::BATCH);
                    wp_clear_scheduled_hook(self::CRON);
                } elseif ($action === 'cancel') {
                    if (get_option(self::BATCH)) throw new \RuntimeException('Použij ovládání dávky.');
                    $j=get_option(self::JOB,[]);
                    if (!$j || !empty($j['migration']) || in_array($j['state'],self::TERMINAL,true)
                        || ($j['key']??'')!==($_POST['previous_key']??''))
                        throw new \RuntimeException('Úloha se změnila. Zkontroluj aktuální stav.');
                    if (empty($j['id'])) {
                        // An admission response may be missing. Preserve the key until resumed.
                        $j['paused']=true; self::save_job($j);
                    } else {
                        $j['stopping']=true; unset($j['paused']); self::save_job($j);
                        self::advance();
                    }
                } elseif ($action === 'clear') {
                    if (!empty(get_option(self::BATCH,[])['library'])) throw new \RuntimeException('Použij ovládání optimalizace knihovny.');
                    $j = get_option(self::JOB, []);
                    if ((!empty($j['preview']) || ($j['mode'] ?? '')==='preview') && ($j['state'] ?? '') === 'ready') {
                        $c = self::connection();
                        $s = self::request('POST','/jobs/'.$j['id'].'/preview-close',$c['token'],[]);
                        $j['state'] = $s['state'];
                        self::save_job($j);
                    }
                    if (!empty($j['migration']) || !in_array($j['state'] ?? '', self::TERMINAL, true))
                        throw new \RuntimeException('Aktivní úlohu nelze zahodit; vyčkej na dokončení nebo expiraci.');
                    if (get_option(self::BATCH)) {
                        $batch=get_option(self::BATCH);
                        if (($batch['ids'][$batch['index']] ?? 0)===$j['attachment_id']) {
                            $batch['results'][]=['id'=>$j['attachment_id'],'state'=>$j['state']];
                            $batch['index']++;
                        }
                        $batch['paused']=true; self::save_batch($batch);
                    }
                    delete_option(self::JOB);
                    wp_clear_scheduled_hook(self::CRON);
                } elseif ($action === 'disconnect') {
                    if (get_option(self::JOB) || get_option(self::BATCH)) throw new \RuntimeException('Nejdřív uzavři úlohu a dávku.');
                    delete_option(self::CONNECTION);
                    delete_option(self::STANDARD);
                    delete_option(self::INVENTORY);
                } else throw new \RuntimeException('Neznámá akce.');
            });
            $message = '';
        } catch (\Throwable $e) {
            $message = $e->getMessage();
            if (in_array(sanitize_key($_POST['operation'] ?? ''),['poll','resume_batch','apply'],true) && $message!=='Úloha se změnila. Zkontroluj aktuální stav.')
                try { self::with_lock(static function() use ($e) { self::pause_on_error($e); }); }
                catch (\Throwable $ignored) {}
        }
        self::schedule();
        set_transient('fmo_remote_notice_'.get_current_user_id(), $message, 120);
        wp_safe_redirect(admin_url('upload.php?page=fresh-media-optimalizer'));
        exit;
    }

    private static function pause_on_error($e) {
        // Persist errors and stop polling a rejected debit or a failed migration.
        // Network errors during a batch also pause; resume retries the same key.
        update_option('fmo_remote_last_error',substr($e->getMessage(),0,200),false);
        $batch=get_option(self::BATCH,[]);
        if (!empty($batch['library'])) {
            $code=(int)$e->getCode();
            $j=get_option(self::JOB,[]);
            if ($j && empty($j['id']) && in_array($code,[402,428],true)) {
                $j['admission_rejected']=true; self::save_job($j);
            }
            $retry=in_array($code,[429,503],true) || $e->getMessage()==='AI Engine není dostupný.';
            if ($retry && (int)($batch['retry_count']??0)<3) {
                $batch['retry_count']=(int)($batch['retry_count']??0)+1; $batch['retry_at']=time()+60*$batch['retry_count'];
            } else { $batch['paused']=true; $batch['drain']=false; }
            self::save_batch($batch); self::schedule(); return;
        }
        if ($batch) { $batch['paused']=true; self::save_batch($batch); }
        elseif (($j=get_option(self::JOB,[])) && !in_array($j['state'],self::TERMINAL,true)) {
            $j['paused']=true; self::save_job($j);
        }
        if (!$batch && in_array((int)$e->getCode(),[402,428],true)) {
            $j=get_option(self::JOB,[]);
            if ($j && empty($j['id'])) { unset($j['paused']); $j['state']='rejected'; self::save_job($j); }
        }
        self::schedule();
    }

    private static function batch_step() {
        $batch=get_option(self::BATCH,[]);
        if (!$batch || !empty($batch['paused'])) return;
        $j=get_option(self::JOB,[]);
        if (!$j) {
            if ((int)$batch['index']>=count($batch['ids'])) return;
            $id=$batch['ids'][$batch['index']];
            // Avoid hashing an entire library or submitting 50 HTTP calls at once.
            // A previously optimized attachment is skipped before central acceptance.
            try { self::create_job($id,$batch['mode'],$batch['overrides'],$batch['force']); }
            catch (\Throwable $e) {
                $batch['results'][]=['id'=>$id,'state'=>'skipped','reason'=>$e->getMessage()];
                $batch['index']++; self::save_batch($batch); return;
            }
        }
        self::advance();
        $j=get_option(self::JOB,[]);
        if (($j['state'] ?? '')==='ready') {
            self::apply(false);
            $j=get_option(self::JOB,[]);
        }
        if ($j && in_array($j['state'],self::TERMINAL,true)) {
            // Record the result before deleting the active job. A replay after a
            // crash must not advance twice: index belongs to the attachment ID.
            if (($batch['ids'][$batch['index']] ?? 0)===$j['attachment_id']) {
                $batch['results'][]=['id'=>$j['attachment_id'],'state'=>$j['state']];
                $batch['index']++;
                if ($j['state']!=='acked') $batch['paused']=true;
                self::save_batch($batch);
            }
            delete_option(self::JOB);
        }
        self::schedule();
    }

    public static function tick() {
        try {
            self::with_lock(static function() {
                $batch=get_option(self::BATCH,[]);
                if (!empty($batch['library'])) self::library_step($batch);
                elseif ($batch) self::batch_step();
                else {
                    $j=get_option(self::JOB,[]);
                    if ($j && empty($j['paused'])) self::advance();
                }
                self::inventory_step();
                self::inventory_report();
            });
        } catch (\Throwable $e) {
            // No state mutation outside the lock if another request is active.
            try { self::with_lock(static function() use ($e) { self::pause_on_error($e); }); }
            catch (\Throwable $ignored) {}
        }
        self::schedule();
    }

    public static function advance() {
        $j = get_option(self::JOB, []);
        if (!$j || in_array($j['state'], self::TERMINAL, true)) {
            if (!get_option(self::BATCH)) wp_clear_scheduled_hook(self::CRON); return;
        }
        $c = self::connection();
        if (!empty($j['stopping']) && !empty($j['id']) && empty($j['migration'])) {
            try {
                $s=self::request('POST','/jobs/'.$j['id'].'/cancel',$c['token'],[]);
            } catch (\RuntimeException $e) {
                if ($e->getCode()!==409) throw $e;
                $s=self::request('GET','/jobs/'.$j['id'],$c['token']);
            }
            $j['state']=$s['state']; $j['result']=$s;
            if (in_array($j['state'],self::TERMINAL,true)) unset($j['stopping']);
            self::save_job($j); delete_option('fmo_remote_last_error'); return;
        }
        if (!empty($j['migration'])) {
            if (Migration::recover($j,static function($value) { self::save_job($value); })) {
                self::ack($j,$c);
                return;
            }
        }
        $s=null;
        if (empty($j['id'])) {
            if (empty($j['admission_started'])) { $j['admission_started']=true; self::save_job($j); }
            $payload = ['key'=>$j['key'],'sha256'=>$j['sha256'],'bytes'=>$j['bytes'],'mime'=>$j['mime'],'billing_version'=>1];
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
        if ($s===null) $s=self::request('GET',$url,$c['token']);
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
        } elseif (in_array($j['state'],['ready','expired'],true) && empty($j['preview']) && ($j['mode'] ?? '')!=='preview' && !empty($s['sha256'])) {
            // Recover from crash or failed acknowledgement after an atomic replacement.
            $a = self::asset($j['attachment_id']);
            if (!empty($s['sha256']) && $a['sha256'] === $s['sha256']) {
                self::finalize_metadata($j);
                self::ack($j,$c);
            }
        }
        if (in_array($j['state'], self::TERMINAL, true) && !get_option(self::BATCH)) wp_clear_scheduled_hook(self::CRON);
        delete_option('fmo_remote_last_error');
    }

    private static function ack($j, $c) {
        $s = self::request('POST','/jobs/'.$j['id'].'/ack',$c['token'],['sha256'=>$j['result']['sha256']]);
        update_post_meta($j['attachment_id'],'_fmo_optimized_sha',$j['result']['sha256']);
        if (($j['migration']['phase'] ?? '')==='verified' && !empty($j['migration']['alias_key']))
            update_option('fmo_remote_verified_conversion',true,false);
        unset($j['migration']);
        $j['state']=$s['state']; $j['result']=$s;
        self::save_job($j);
        if ($j['state'] === 'acked' && !get_option(self::BATCH)) wp_clear_scheduled_hook(self::CRON);
    }

    private static function apply($refresh=true) {
        if ($refresh) self::advance();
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
                Migration::apply($j,$a,$tmp,static function($value) { self::save_job($value); });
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
        if ((get_option(self::JOB,[])['key']??'')!==($_POST['previous_key']??''))
            throw new \RuntimeException('Úloha se změnila. Zkontroluj aktuální stav.');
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

    private static function fields($prefix,$current=[]) {
        $fields=[
            'format'=>['Preferovaný formát'=>['JPEG'=>'JPEG','WEBP'=>'WebP','original'=>'Původní']],
            'png_format'=>['Neprůhledné PNG'=>['inherit'=>'Preferovaný formát','JPEG'=>'JPEG','WEBP'=>'WebP','PNG'=>'PNG']],
            'alpha_format'=>['Průhledné obrázky'=>['PNG'=>'PNG','WEBP'=>'WebP','original'=>'Původní']],
            'max_width'=>['Max. šířka'=>[800=>'800 px',1200=>'1200 px',1400=>'1400 px',1600=>'1600 px',1920=>'1920 px',2560=>'2560 px',0=>'Původní']],
            'quality'=>['Kvalita'=>array_combine(range(50,100),range(50,100))],
            'target_kb'=>['Cílová velikost'=>[150=>'150 KiB',250=>'250 KiB',500=>'500 KiB',0=>'Bez cíle']]
        ];
        foreach ($fields as $key=>$field) {
            $label=key($field); $values=current($field);
            echo '<p><label>'.esc_html($label).' <select name="'.esc_attr($prefix.$key).'">';
            echo '<option value="">'.($prefix==='site_'?'Standard AI Engine':'Nastavení webu').'</option>';
            foreach ($values as $v=>$name)
                echo '<option value="'.esc_attr($v).'" '.selected((string)($current[$key] ?? ''),(string)$v,false).'>'.esc_html($name).'</option>';
            echo '</select></label></p>';
        }
    }

    /** Page-scoped assets; Fresh Core remains optional. */
    public static function enqueue_admin($hook) {
        if ($hook !== 'media_page_fresh-media-optimalizer') return;
        wp_enqueue_style('fmo-remote-poppins', 'https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600;700&display=swap', [], null);
        wp_enqueue_style('fmo-remote-admin', FMO_PLUGIN_URL.'assets/remote-admin.css', ['fmo-remote-poppins'], FMO_VERSION);
        wp_enqueue_media();
        wp_enqueue_script('fmo-remote-live',FMO_PLUGIN_URL.'assets/remote-live.js',[],FMO_VERSION,true);
    }

    private static function connection_label($state) {
        return ['active'=>'Připojeno','pending'=>'Čeká na potvrzení','revoked'=>'Odpojeno','rejected'=>'Odmítnuto','unknown'=>'Neznámý stav'][$state] ?? ($state ?: 'Nepřipojeno');
    }

    private static function label($state) {
        return ['local'=>'Odesíláme požadavek','queued'=>'Čeká ve frontě','awaiting_upload'=>'Čeká na odeslání obrázku',
            'uploaded'=>'Obrázek odeslán','processing'=>'Optimalizujeme','ready'=>'Výsledek je připraven',
            'acked'=>'Uloženo na webu','previewed'=>'Náhled uzavřen','failed'=>'Zpracování se nezdařilo',
            'expired'=>'Vypršel časový limit','cancelled'=>'Zastaveno','changed'=>'Soubor se změnil',
            'skipped'=>'Přeskočeno','rejected'=>'Požadavek nebyl přijat'][$state]??'Stav nelze zjistit';
    }

    private static function thumb($id) {
        $url=wp_get_attachment_url($id);
        $name=$url?rawurldecode(basename(parse_url($url,PHP_URL_PATH))):'Obrázek není dostupný';
        return '<span class="fmo-photo">'.wp_get_attachment_image($id,'thumbnail').'<span>'.esc_html($name).'</span></span>';
    }

    public static function page() {
        if (!current_user_can('manage_options')) return;
        $c=get_option(self::CONNECTION,[]); $j=get_option(self::JOB,[]); $batch=get_option(self::BATCH,[]);
        $notice=get_transient('fmo_remote_notice_'.get_current_user_id());
        delete_transient('fmo_remote_notice_'.get_current_user_id());
        $active=($c['state'] ?? '')==='active';
        echo '<div class="wrap fmo-remote"><header class="fmo-heading"><div><h1>'.(class_exists('\\Fresh_Core_Console')?'Přehled optimalizace obrázků':'Fresh Media – přehled optimalizace obrázků').'</h1><p>Centrální zpracování obrázků v AI Engine</p></div><a class="button" href="https://aiengine.freshcrackers.cz/account/media" target="_blank" rel="noopener noreferrer">Otevřít AI Engine ↗</a></header>';
        if ($notice) echo '<div class="fmo-message" role="status">'.esc_html($notice).'</div>';
        echo '<div class="fmo-summary"><div class="fmo-card"><span>Připojení</span><strong>'.esc_html(self::connection_label($c['state'] ?? '')).'</strong></div>';
        echo '<div class="fmo-card"><span>Aktuální úloha</span><strong>'.esc_html($j ? (!empty($j['paused'])?'Pozastaveno':(!empty($j['stopping'])?'Zastavujeme':self::label($j['state']))) : 'Žádná').'</strong></div>';
        echo '<div class="fmo-card"><span>Dávka</span><strong>'.esc_html(!empty($batch['library'])?'Celá knihovna':($batch ? ($batch['index'].' / '.count($batch['ids'])) : 'Žádná')).'</strong></div></div>';
        echo '<section class="fmo-pilot"><h2>Pilotní režim</h2><p>Za každý přijatý obrázek se odečte 1 kredit i při zastavení. Pokračování stejné úlohy je zdarma.</p><details><summary>Podmínky bezpečného testování</summary><p>Nejprve ověř jednotlivou zálohovanou přílohu. Při změně formátu se ověřuje i původní URL. Stávající náhledy zůstávají zatím beze změny. Přesměrování původních URL je závislé na aktivním pluginu. Hromadnou konverzi lze spustit až po ověření jednoho převodu formátu na tomto webu.</p></details></section>';

        if ($j && empty($batch['library'])) {
            echo '<section class="fmo-card"><h2>'.esc_html(self::label($j['state'])).'</h2>'.self::thumb($j['attachment_id']);
            if (!empty($j['changed_at'])) echo '<p>Poslední změna '.esc_html(wp_date('j. n. H:i:s',$j['changed_at'])).'</p>';
            if ($j['state']==='rejected') echo '<p>'.esc_html(get_option('fmo_remote_last_error','Zkontroluj připojení a kredity.')).'</p>';
            if ($j['state']==='expired') echo '<p>Čas na přenos nebo převzetí výsledku vypršel. Uložení není potvrzené.</p>';
            if ($j['state']==='queued' && !empty($j['changed_at']) && time()-$j['changed_at']>600 && empty($j['paused']) && empty($j['stopping'])) echo '<p>Čekání trvá přes 10 minut. Pokud se stav nezmění, požádej správce o kontrolu plánovaného zpracování.</p>';
            if ($j['state']==='queued' && empty($j['paused']) && empty($j['stopping']) && empty($batch['paused'])) echo '<p>Čekáme na volné místo na serveru. Stav se obnoví automaticky.</p>';
            if ($j['state']==='ready' && !empty($j['result']['deadline'])) echo '<p>Výsledek je dostupný do '.esc_html(wp_date('j. n. H:i:s',$j['result']['deadline'])).'.</p>';
            if (!empty($j['result']['after_bytes'])) echo '<div class="fmo-summary"><div class="fmo-card"><span>Původní velikost</span><strong>'.esc_html(size_format($j['bytes'],2)).'</strong></div><div class="fmo-card"><span>Velikost po zpracování</span><strong>'.esc_html(size_format($j['result']['after_bytes'],2)).'</strong></div></div>';
            if (!empty($j['result']['after_bytes']) && !in_array($j['state'],['expired','cancelled'],true)) echo '<p>Rozdíl: '.esc_html(size_format(max(0,$j['bytes']-$j['result']['after_bytes']),2)).' ('.esc_html(number_format(100*max(0,$j['bytes']-$j['result']['after_bytes'])/max(1,$j['bytes']),2)).' %). Skutečná úspora pouze po potvrzené výměně.</p>';
            if (!empty($j['result']['width'])) echo '<p>Výstup: '.esc_html($j['result']['width'].' × '.$j['result']['height'].' · '.$j['result']['mime']).'</p>';
            $error=get_option('fmo_remote_last_error','');
            if ($error && !in_array($j['state'],self::TERMINAL,true)) echo '<p class="fmo-message" role="alert">'.esc_html($error).'</p>';
            $preview=!empty($j['preview']) || ($j['mode'] ?? '')==='preview';
            if ($preview) echo '<p>Náhled konverze – originál se nemění. Nezapočítává se jako skutečná úspora.</p>';
            self::form_start();
            if (!$batch && !empty($j['paused']) && empty($j['id'])) echo '<p>Odesílání je pozastavené. Při pokračování ověříme přijetí se stejným klíčem. Za první přijetí se účtuje 1 kredit.</p>';
            echo '<div class="fmo-actions"><input type="hidden" name="previous_key" value="'.esc_attr($j['key']??'').'">';
            if ($batch) echo '<p>'.(!empty($batch['paused'])?'Dávka je pozastavena. Při delším čekání může vypršet čas pro převzetí výsledku.':'Dávka řídí zpracování automaticky.').'</p>';
            elseif (!empty($j['migration']) || !empty($j['paused'])) {
                echo '<button class="button button-primary" name="operation" value="poll">▶ Pokračovat ve stejné úloze</button>';
                if (!empty($j['id']) && empty($j['migration']) && empty($j['stopping'])) echo '<button class="button" name="operation" value="cancel">■ Zastavit</button>';
            } elseif (in_array($j['state'],self::TERMINAL,true)) {
                if (!empty($j['key'])) echo '<input type="hidden" name="accept_charge" value="1"><button class="button button-primary" name="operation" value="repeat">↻ Zopakovat za 1 kredit</button>';
                echo '<button class="button" name="operation" value="clear">Zavřít</button>';
            } elseif (!empty($j['stopping'])) echo '<p>Čekáme na zastavení na serveru. Výsledek se nepoužije.</p>';
            elseif ($preview && $j['state']==='ready') echo '<button class="button button-primary" name="operation" value="download_preview">Stáhnout náhled</button> <button class="button" name="operation" value="clear">Zavřít náhled</button>';
            else {
                if ($j['state']==='ready') echo '<button class="button button-primary" name="operation" value="apply">Uložit na web</button> ';
                echo '<button class="button" name="operation" value="cancel">■ Zastavit</button>';
            }
            echo '</div></form></section>';
        }
        if ($active && self::finished($j,$batch)) {
            echo '<section class="fmo-card"><h2>Vybrané obrázky</h2>';
            $ids=array_slice(array_filter(array_map('intval',explode(',',(string)wp_unslash($_GET['fmo_ids']??'')))),0,50);
            self::form_start();
            echo '<button type="button" class="button" data-fmo-picker>Vybrat obrázky</button><input type="hidden" name="attachment_ids" value="'.esc_attr(implode(',',$ids)).'"><div class="fmo-grid" aria-live="polite">';
            foreach ($ids as $id) echo self::thumb($id);
            echo '</div><p data-fmo-info role="status"></p><noscript>Vyber obrázky hromadnou akcí v knihovně médií.</noscript>';
            echo '<label>Co udělat <select name="mode"><option value="convert">Optimalizovat podle doporučení</option><option value="same">Zachovat formát a rozměry</option><option value="preview">Pouze náhled jednoho obrázku</option></select></label>';
            echo '<details class="fmo-details"><summary>Výjimky pouze pro tento výběr</summary><div class="fmo-fields">';
            self::fields('job_');
            echo '</div><label><input type="checkbox" name="force" value="1"> Zahrnout i dříve optimalizované obrázky</label></details>';
            echo '<p data-fmo-bulk><label><input type="checkbox" name="auto_apply" value="1"> Při výběru více obrázků souhlasím s automatickou výměnou souborů.</label></p>';
            echo '<input type="hidden" name="accept_charge" value="1"><button class="button button-primary" name="operation" value="prepare">▶ Spustit za 1 kredit za obrázek</button></form></section>';
        }

        if ($batch && empty($batch['library'])) {
            echo '<section class="fmo-card"><h2>Dávka</h2><p>Uzavřeno '.esc_html($batch['index'].' / '.count($batch['ids'])).' · '.($batch['index']>=count($batch['ids'])?'Dokončeno':(!empty($batch['paused'])?'Pozastaveno':'Aktivní')).'</p>';
            if (!empty($batch['results'])) {
                echo '<div class="fmo-table-wrap"><table class="widefat striped"><thead><tr><th>Příloha</th><th>Výsledek</th></tr></thead><tbody>';
                foreach ($batch['results'] as $r) echo '<tr><td>'.self::thumb($r['id']).'</td><td>'.esc_html(self::label($r['state']).' '.($r['reason'] ?? '')).'</td></tr>';
                echo '</tbody></table></div>';
            }
            self::form_start();
            echo '<div class="fmo-actions">';
            if (!empty($batch['paused']) && $batch['index']<count($batch['ids'])) echo '<button class="button" name="operation" value="resume_batch">▶ Pokračovat</button> ';
            elseif ($batch['index']<count($batch['ids'])) echo '<button class="button" name="operation" value="stop_batch">■ Zastavit dávku</button> ';
            if (!$j && (!empty($batch['paused']) || self::finished($j,$batch))) echo '<button class="button" name="operation" value="close_batch">Ukončit dávku</button> ';
            echo '</div></form></section>';
        }

        if ($active && (!empty($batch['library']) || (self::finished($j,$batch) && get_option(self::INVENTORY,[])))) {
            $i=get_option(self::INVENTORY,[]); $run=self::library_summary($batch,$j);
            echo '<section class="fmo-card"><h2>Průběh optimalizace knihovny</h2>';
            $labels=['idle'=>'Připraveno','running'=>'Probíhá','paused'=>'Pozastaveno','draining'=>'Dokončuje aktuální obrázek','complete'=>'Dokončeno'];
            echo '<p><strong>'.esc_html($labels[$run['state']]).'</strong> · '.esc_html($run['scanned'].' / '.$run['total']).' prověřených příloh</p>';
            if ($run['total']>0) echo '<progress max="'.esc_attr(max(1,$run['total'])).'" value="'.esc_attr(min($run['total'],$run['scanned'])).'" style="width:100%"></progress>';
            echo '<div class="fmo-summary"><div class="fmo-card"><span>Potvrzeno</span><strong>'.esc_html($run['acked']).'</strong></div><div class="fmo-card"><span>Přeskočeno / neúspěšné</span><strong>'.esc_html($run['skipped'].' / '.$run['failed']).'</strong></div><div class="fmo-card"><span>Skutečná úspora tohoto běhu</span><strong>'.esc_html(size_format($run['saved_bytes'],2)).'</strong></div></div>';
            if ($j && !empty($batch['library'])) echo self::thumb($j['attachment_id']).esc_html(self::label($j['state']));
            if (($batch['retry_at']??0)>time()) echo '<p>Automaticky zkusíme pokračovat v '.esc_html(wp_date('H:i:s',$batch['retry_at'])).'.</p>';
            if ($run['updated']) echo '<p>Poslední změna: '.esc_html(gmdate('Y-m-d H:i:s',$run['updated'])).' UTC</p>';
            $error=get_option('fmo_remote_last_error','');
            if ($error && !empty($batch['library'])) echo '<p class="fmo-message">'.esc_html($error).'</p>';
            if (!empty($batch['library']) && empty($batch['complete'])) {
                self::form_start();
                if (!empty($batch['drain'])) echo '<p>Dokončujeme poslední obrázek. Další už nezačneme.</p>';
                elseif (!empty($batch['paused'])) echo '<button class="button button-primary" name="operation" value="start_library">▶ Pokračovat</button> <button class="button" name="operation" value="reset_library">Ukončit běh</button>';
                else echo '<button class="button" name="operation" value="pause_library">■ Zastavit po obrázku</button>';
                echo '</form>';
            } elseif (self::finished($j,$batch) && $i && empty($i['running'])) {
                self::form_start();
                echo '<label>Režim <select name="library_mode"><option value="convert">Doporučený standard</option><option value="same">Zachovat formát a rozměry</option></select></label> ';
                echo '<p><label><input type="checkbox" name="accept_charge" value="1"> Souhlasím s 1 kreditem za každou přijatou přílohu.</label></p><button class="button button-primary" name="operation" value="start_library">Spustit optimalizaci</button> ';
                if (!empty($batch['library'])) echo '<button class="button" name="operation" value="reset_library">Uzavřít přehled</button>';
                echo '</form>';
            }
            echo '</section>';
        }

        echo '<section class="fmo-card"><h2>Připojení k AI Engine</h2>';
        if (!$c) {
            echo '<p>Připoj tento web k účtu AI Engine. Žádost potvrdíš v uživatelském účtu.</p>';
            self::form_start();
            echo '<div class="fmo-actions"><label>E-mail účtu AI Engine <input type="email" name="email" required></label> <button class="button button-primary" name="operation" value="pair">Připojit</button></div></form>';
        } else {
            echo '<p>Stav: <strong>'.esc_html(self::connection_label($c['state'] ?? '')).'</strong>';
            if (($c['state'] ?? '')==='pending') echo ' · Ověřovací kód: <strong>'.esc_html($c['code'] ?? '').'</strong>';
            echo '</p>';
            self::form_start();
            echo '<div class="fmo-actions"><button class="button" name="operation" value="status">Ověřit připojení</button> ';
            if (!$j && !$batch) echo '<button class="button" name="operation" value="disconnect">Zapomenout lokální připojení</button><small>Token odvolej také v AI Engine.</small>';
            echo '</div></form>';
        }
        echo '</section>';

        if ($active) {
            $cache=get_option(self::STANDARD,[]);
            echo '<section class="fmo-card"><h2>Doporučený standard</h2>';
            if (!empty($cache['standard'])) {
                $s=$cache['standard'];
                echo '<dl class="fmo-standard">';
                foreach (['format'=>'Formát','max_width'=>'Max. šířka','quality'=>'Kvalita','target_kb'=>'Cílová velikost (KiB)','alpha_format'=>'Průhlednost','png_format'=>'Neprůhledné PNG'] as $key=>$label) {
                    echo '<div><dt>'.esc_html($label).'</dt><dd>'.esc_html((string)($s[$key] ?? '—')).'</dd></div>';
                }
                echo '</dl>';
            } else echo '<p>Standard ještě nebyl načten.</p>';
            self::form_start();
            echo '<div class="fmo-actions"><button class="button" name="operation" value="sync">Obnovit standard</button></div></form>';
            echo '<details class="fmo-details"><summary>Výjimky tohoto webu</summary>';
            self::form_start();
            echo '<div class="fmo-fields">';
            self::fields('site_',get_option(self::OVERRIDES,[]));
            echo '</div><button class="button" name="operation" value="settings">Uložit výjimky</button></form></details></section>';
        }

        if ($active) {
            $i=get_option(self::INVENTORY,[]);
            echo '<section class="fmo-card"><h2>Knihovna obrázků</h2>';
            if ($i) {
                echo '<div class="fmo-summary">';
                foreach (['total'=>'Obrazové přílohy','scanned'=>'Prozkoumáno','local'=>'Lokální hlavní soubory','eligible'=>'Kandidáti','marked'=>'Dříve označené jako optimalizované'] as $key=>$label)
                    echo '<div class="fmo-card"><span>'.esc_html($label).'</span><strong>'.esc_html($i[$key] ?? 0).'</strong></div>';
                foreach (['bytes'=>'Kapacita hlavních souborů','potential_bytes'=>'Orientační rozdíl vůči cílové velikosti'] as $key=>$label)
                    echo '<div class="fmo-card"><span>'.esc_html($label).'</span><strong>'.esc_html(size_format($i[$key] ?? 0,2)).'</strong></div>';
                echo '</div><p>'.(!empty($i['running'])?'Analýza probíhá po 100 přílohách.':'Poslední inventura dokončena.').' · '.esc_html(gmdate('Y-m-d H:i',(int)($i['updated'] ?? 0))).' UTC</p>';
                echo '<p>Jde o snímek hlavních souborů, bez náhledů a odvozených originálů. Rozdíl vůči cíli není změřená ani garantovaná úspora. Po výměně obnov inventuru.</p>';
                if (!empty($i['report_error'])) echo '<p>Souhrn do AI Engine: '.esc_html($i['report_error']).'</p>';
            } else echo '<p>Inventura zatím neproběhla. Analýza je bez kreditů a obrázky nikam neodesílá.</p>';
            if (empty($batch['library']) || !empty($batch['complete'])) {
                self::form_start();
                echo '<button class="button" name="operation" value="inventory">'.($i?'Obnovit analýzu':'Analyzovat knihovnu').'</button></form>';
            }
            echo '</section>';
        }

        $running=!empty(get_option(self::INVENTORY,[])['running']) || self::library_active($batch,$j)
            || (empty($batch['library']) && empty($batch['paused']) && empty($j['paused']) && !self::finished($j,$batch));
        echo '<span hidden data-fmo-poll="'.(($active && $running)?'1':'0').'"></span></div>';
    }
}
