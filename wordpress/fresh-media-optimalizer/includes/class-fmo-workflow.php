<?php
namespace Fresh_Media_Optimalizer;
if (!defined('ABSPATH')) exit;

/** Stable cursor-based jobs; no full image ID arrays in wp_options. */
class Workflow {
    const JOB = 'fmo2_job';
    const SETTINGS = 'fmo2_settings';
    const ITEM_TABLE = 'fmo2_items';
    const LOG_TABLE = 'fmo2_log';
    const LOCK = 'fmo2_worker_lock';

    public static function boot() {
        add_action('admin_menu', [__CLASS__, 'menu']);
        add_action('admin_enqueue_scripts', [__CLASS__, 'assets']);
        add_action('wp_ajax_fmo2_action', [__CLASS__, 'ajax_action']);
        add_action('wp_ajax_fmo2_status', [__CLASS__, 'ajax_status']);
        add_action('fmo2_worker', [__CLASS__, 'worker']);
        add_action('fmo2_watchdog', [__CLASS__, 'watchdog']);
        add_filter('cron_schedules', [__CLASS__, 'cron_intervals']);
        add_action('init', [__CLASS__, 'ensure_watchdog']);
        add_action('wp_generate_attachment_metadata', [__CLASS__, 'new_upload'], 90, 3);
        add_filter('plugin_action_links_' . plugin_basename(FMO_PLUGIN_FILE), [__CLASS__, 'action_link']);
    }
    public static function activate() {
        global $wpdb;
        require_once ABSPATH . 'wp-admin/includes/upgrade.php';
        $collate = $wpdb->get_charset_collate();
        $table = $wpdb->prefix . self::ITEM_TABLE;
        dbDelta("CREATE TABLE $table (
            id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
            job_id bigint(20) unsigned NOT NULL DEFAULT 0,
            attachment_id bigint(20) unsigned NOT NULL,
            kind varchar(16) NOT NULL DEFAULT 'library',
            status varchar(20) NOT NULL DEFAULT 'queued',
            sample tinyint(1) NOT NULL DEFAULT 0,
            before_bytes bigint(20) unsigned NOT NULL DEFAULT 0,
            after_bytes bigint(20) unsigned NOT NULL DEFAULT 0,
            saving_bytes bigint(20) NOT NULL DEFAULT 0,
            message text NULL,
            updated_at datetime NOT NULL,
            PRIMARY KEY  (id),
            UNIQUE KEY job_attachment (job_id,attachment_id),
            KEY job_status (job_id,status),
            KEY job_sample (job_id,sample,status)
        ) $collate;");
        $log = $wpdb->prefix . self::LOG_TABLE;
        dbDelta("CREATE TABLE $log (
            id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
            job_id bigint(20) unsigned NOT NULL DEFAULT 0,
            attachment_id bigint(20) unsigned NOT NULL DEFAULT 0,
            level varchar(12) NOT NULL DEFAULT 'info',
            message text NOT NULL,
            created_at datetime NOT NULL,
            PRIMARY KEY  (id),
            KEY job_id (job_id,id)
        ) $collate;");
        if (!get_option(self::SETTINGS)) add_option(self::SETTINGS, self::defaults(), '', false);
        if (!get_option(self::JOB)) add_option(self::JOB, [], '', false);
    }
    public static function deactivate() {
        wp_clear_scheduled_hook('fmo2_worker');
        wp_clear_scheduled_hook('fmo2_watchdog');
        // Stop queued Action Scheduler jobs as well as WordPress cron events.
        if (function_exists('as_unschedule_all_actions')) as_unschedule_all_actions('fmo2_worker', [], 'fresh-media-optimalizer');
    }
    private static function defaults() {
        return ['quality'=>82,'sample_size'=>50,'upload_enabled'=>0,'retain_png'=>1,
                'sample_max_seconds'=>12,'mode'=>'original','brand_enabled'=>1];
    }
    private static function settings() { return wp_parse_args((array)get_option(self::SETTINGS, []), self::defaults()); }
    private static function tables() { global $wpdb; return [$wpdb->prefix . self::ITEM_TABLE, $wpdb->prefix . self::LOG_TABLE]; }
    private static function job() { return (array)get_option(self::JOB, []); }
    private static function save_job($job) { update_option(self::JOB, $job, false); }
    private static function log($message, $level='info', $attachment=0, $jobid=null) {
        global $wpdb; list(,$table)=self::tables();
        $job=self::job();
        $wpdb->insert($table, ['job_id'=>null===$jobid ? (int)($job['id']??0):(int)$jobid,
            'attachment_id'=>(int)$attachment, 'level'=>$level, 'message'=>sanitize_text_field($message),
            'created_at'=>current_time('mysql', true)]);
    }
    public static function menu() {
        add_media_page('Fresh Media Optimalizer', 'Fresh Media Optimalizer', 'manage_options',
            'fresh-media-optimalizer', [__CLASS__, 'page']);
    }
    public static function action_link($links) {
        array_unshift($links, '<a href="'.esc_url(admin_url('upload.php?page=fresh-media-optimalizer')).'">Otevřít</a>');
        return $links;
    }
    public static function assets($hook) {
        if ('media_page_fresh-media-optimalizer'!==$hook) return;
        wp_enqueue_style('fmo2-admin', FMO_PLUGIN_URL.'assets/admin.css',[],FMO_VERSION);
        wp_enqueue_script('fmo2-admin',FMO_PLUGIN_URL.'assets/admin.js',[],FMO_VERSION,true);
        wp_localize_script('fmo2-admin','FMO2',['url'=>admin_url('admin-ajax.php'),
            'nonce'=>wp_create_nonce('fmo2_admin'), 'page'=>admin_url('upload.php?page=fresh-media-optimalizer')]);
    }
    public static function page() {
        if (!current_user_can('manage_options')) wp_die('Nedostatečná oprávnění');
        $s=self::settings(); $tab=(isset($_GET['tab']) && 'settings' === $_GET['tab'])?'settings':'overview';
        ?>
        <div class="wrap fmo2">
          <header class="fmo2-header"><div><h1>Fresh Media Optimalizer</h1><p>Analýza → test → kontrola → automatická optimalizace. Verze <?php echo esc_html(FMO_VERSION); ?></p></div><span class="fmo2-brand">by Fresh Crackers</span></header>
          <nav class="nav-tab-wrapper"><a class="nav-tab <?php echo 'overview'===$tab?'nav-tab-active':''; ?>" href="<?php echo esc_url(admin_url('upload.php?page=fresh-media-optimalizer')); ?>">Přehled a postup</a><a class="nav-tab <?php echo 'settings'===$tab?'nav-tab-active':''; ?>" href="<?php echo esc_url(admin_url('upload.php?page=fresh-media-optimalizer&tab=settings')); ?>">Nastavení</a></nav>
          <?php if ('settings'===$tab): ?>
            <section class="fmo2-panel"><h2>Jednoduché nastavení</h2><p>Většině webů stačí výchozí kvalita 82. Vyšší hodnota znamená kvalitnější, ale obvykle větší soubory.</p>
              <form id="fmo2-settings">
                <label>Kvalita JPEG (60–95) <input name="quality" type="number" min="60" max="95" value="<?php echo esc_attr($s['quality']); ?>"></label>
                <label>Velikost kontrolního vzorku <select name="sample_size"><option value="25" <?php selected($s['sample_size'],25); ?>>25 obrázků</option><option value="50" <?php selected($s['sample_size'],50); ?>>50 obrázků – doporučeno</option><option value="100" <?php selected($s['sample_size'],100); ?>>100 obrázků</option></select></label>
                <label><input name="upload_enabled" type="checkbox" value="1" <?php checked($s['upload_enabled'],1); ?>> Automaticky optimalizovat nové obrázky na pozadí</label>
                <p class="description">Nový obrázek se zveřejní okamžitě. Optimalizace proběhne později v samostatné úloze.</p>
                <label><input type="checkbox" name="retain_png" value="1" <?php checked($s['retain_png'],1); ?>> Zachovat transparentní PNG beze změny</label>
                <p class="description">Bezpečný režim zachovává URL a příponu souborů. První beta upravuje JPEG ztrátovou kompresí; PNG ponechává beze změny. Převod do WebP zatím není součástí hromadné optimalizace.</p>
                <label><input type="checkbox" name="brand_enabled" value="1" <?php checked($s['brand_enabled'],1); ?>> Zobrazit doporučení dalších nástrojů Fresh Crackers</label>
                <p><button class="button button-primary" type="submit">Uložit nastavení</button></p>
              </form>
            </section>
          <?php else: ?>
            <section class="fmo2-panel"><h2>Stav optimalizace</h2>
              <div class="fmo2-stats"><div>Obrázky v knihovně <strong id="fmo2-total">—</strong></div><div>Velikost souborů <strong id="fmo2-size">—</strong></div><div>Orientační úspora <strong id="fmo2-estimate">—</strong></div><div>Skutečná úspora <strong id="fmo2-saved">—</strong></div></div>
              <div class="fmo2-steps">1. Analýza &nbsp; → &nbsp; 2. Test <?php echo esc_html((int)$s['sample_size']); ?> obrázků &nbsp; → &nbsp; 3. Schválení &nbsp; → &nbsp; 4. Optimalizace &nbsp; → &nbsp; 5. Automatika</div>
              <p><strong id="fmo2-phase">Zjišťuji stav…</strong> <span id="fmo2-counts"></span></p>
              <div class="fmo2-progress"><div id="fmo2-progress"></div></div>
              <div class="fmo2-actions">
                <button class="button button-primary" data-fmo-action="scan">1. Analyzovat</button>
                <button class="button" data-fmo-action="sample">2. Otestovat vzorek</button>
                <button class="button button-primary" data-fmo-action="approve">3. Schválit a spustit vše</button>
                <button class="button button-primary" data-fmo-action="approve_pilot">Potvrdit prvních 100 a pokračovat</button>
                <button class="button" data-fmo-action="pause">Pozastavit</button>
                <button class="button" data-fmo-action="resume">Pokračovat</button>
              </div>
              <p class="description">Po dokončení analýzy se odhad zpřesní podle naměřeného testu. Než spustíte hromadnou nevratnou kompresi, doporučujeme stáhnout externí zálohu. Plugin trvale neukládá duplikáty souborů.</p>
            </section>
            <section class="fmo2-panel"><h2>Průběžný protokol</h2><p>Úlohy jsou uloženy v databázi. Tuto stránku můžete zavřít a vrátit se později.</p><div id="fmo2-log" class="fmo2-log" aria-live="polite"></div></section>
            <section class="fmo2-panel" id="fmo2-pilot-panel" style="display:none"><h2>První ostré soubory – kontrola na webu</h2><p>Po 100 ostrých médiích se worker automaticky pozastaví. Posledních 25 zpracovaných položek:</p><div class="fmo2-table-wrap"><table class="widefat striped"><thead><tr><th>Obrázek</th><th>Před</th><th>Po</th><th>Výsledek</th><th>Kontrola</th></tr></thead><tbody id="fmo2-pilot"></tbody></table></div></section>
            <section class="fmo2-panel"><h2>Kontrolní vzorek – umístění na webu</h2><p>Výsledek zpracování, náhled, změna velikosti a odkazy na používající produkty či stránky.</p><div class="fmo2-table-wrap"><table class="widefat striped"><thead><tr><th>Obrázek</th><th>Před</th><th>Po</th><th>Výsledek</th><th>Kde se používá</th></tr></thead><tbody id="fmo2-sample"><tr><td colspan="5">Nejprve spusťte analýzu.</td></tr></tbody></table></div></section>
          <?php endif; ?>
          <?php if (!empty($s['brand_enabled'])): ?><aside class="fmo2-promo"><strong>Další nástroje Fresh Crackers</strong><p>Fresh Core • Fresh AI Audit • Fresh Security</p><a href="https://www.freshcrackers.cz/" target="_blank" rel="noopener noreferrer">Prohlédnout nabídku Fresh Crackers</a></aside><?php endif; ?>
        </div><?php
    }
    private static function check_ajax() { check_ajax_referer('fmo2_admin','nonce'); if (!current_user_can('manage_options')) wp_send_json_error('Přístup zamítnut',403); }
    public static function ajax_action() {
        self::check_ajax();
        $action=sanitize_key($_POST['task']??''); $job=self::job();
        if ('settings'===$action) {
            if (in_array($job['phase']??'', ['optimize','pilot_review','paused'],true) && !empty($job['approved'])) wp_send_json_error('Při schválené hromadné optimalizaci nelze změnit profil. Nejprve dokončete dávku.');
            $s=self::settings();
            $s['quality']=max(60,min(95,(int)($_POST['quality']??82)));
            $s['sample_size']=in_array((int)($_POST['sample_size']??50),[25,50,100],true)?(int)$_POST['sample_size']:50;
            foreach(['upload_enabled','retain_png','brand_enabled'] as $k) $s[$k]=empty($_POST[$k])?0:1;
            update_option(self::SETTINGS,$s,false); wp_send_json_success('Nastavení uloženo. Novou kvalitu je nutné nejprve otestovat a schválit.');
        }
        if ('scan'===$action) {
            if (in_array($job['phase']??'', ['scan','sample','optimize'],true)) wp_send_json_error('Nejdříve pozastavte současnou úlohu.');
            global $wpdb; list($table,)=self::tables();
            $id=max(time(),(int)($job['id']??0)+1);
            $total=(int)$wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->posts} WHERE post_type='attachment' AND post_mime_type IN ('image/jpeg','image/png') AND post_status='inherit'");
            $job=['sample_safe'=>false,'approved'=>false,'id'=>$id,'phase'=>'scan','previous_phase'=>'scan','cursor'=>0,'total'=>$total,'scanned'=>0,'processed'=>0,'errors'=>0,
                 'bytes_before'=>0,'bytes_after'=>0,'saved'=>0,'sample_total'=>0,'sample_done'=>0,'sample_saved'=>0,'started'=>time(),
                 'quality'=>self::settings()['quality']];
            self::save_job($job); self::log('Analýza zahájena; médií ke kontrole: '.$total); self::schedule(); wp_send_json_success('Analýza spuštěna');
        }
        if ('sample'===$action && in_array($job['phase']??'', ['ready','review'],true)) {
            // Preserve the completed scan, but always start a fresh, NON-DESTRUCTIVE sample
            // with the configuration most recently saved by the administrator.
            global $wpdb; list($table,)=self::tables();
            $settings=self::settings();
            $id=(int)$job['id'];
            $n=min((int)$settings['sample_size'],(int)($job['scanned']??0));
            $wpdb->query($wpdb->prepare("UPDATE $table SET sample=0 WHERE job_id=%d",$id));
            $wpdb->query($wpdb->prepare("UPDATE $table SET sample=1, status='queued', after_bytes=before_bytes, saving_bytes=0, message='' WHERE job_id=%d ORDER BY CRC32(CONCAT(attachment_id,'-',%d)) LIMIT %d",$id,$id,$n));
            $job['quality']=(int)$settings['quality'];
            $job['sample_total']=$n;$job['sample_done']=0;$job['sample_saved']=0;$job['processed']=0;$job['saved']=0;$job['errors']=0;
            $job['sample_safe']=true; $job['approved']=false;
            $job['phase']='sample';$job['previous_phase']='sample';
            self::save_job($job);
            self::log('Nedestruktivní test zahájen: '.$n.' obrázků, kvalita JPEG '.$job['quality'].'. Originály se nemění.');
            self::schedule();wp_send_json_success('Bezpečný vzorek spuštěn');
        }
        if ('approve'===$action && ($job['phase']??'')==='review') {
            $settings=self::settings();
            if (empty($job['sample_safe']) || empty($job['sample_done']) || (int)$job['sample_done'] < (int)$job['sample_total']) {
                wp_send_json_error('Nejdříve spusťte nový bezpečný test vzorku ve verzi beta.3.');
            }
            if ((int)$job['quality'] !== (int)$settings['quality']) {
                wp_send_json_error('Kvalita v nastavení se změnila. Opakujte test vzorku se současnou kvalitou.');
            }
            global $wpdb; list($items_table,)=self::tables();
            $sample_errors=(int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM $items_table WHERE job_id=%d AND sample=1 AND status<>'done'", (int)$job['id']));
            if ($sample_errors) wp_send_json_error('Vzorek obsahuje chyby; hromadnou optimalizaci nelze schválit.');
            // Tested items were only previewed, therefore must also be optimized in bulk.
            $wpdb->query($wpdb->prepare("UPDATE $items_table SET status='queued', after_bytes=before_bytes, saving_bytes=0 WHERE job_id=%d AND sample=1 AND status='done'", (int)$job['id']));
            $job['phase']='optimize';$job['previous_phase']='optimize';$job['approved']=true;
            $job['approved_quality']=(int)$job['quality'];
            $job['pilot_target']=min(100,(int)$job['scanned']);$job['pilot_checked']=false;
            $job['last_progress']=time();
            $job['processed']=0;$job['saved']=0;$job['errors']=0;
            self::save_job($job);update_option('fmo2_approved_quality',(int)$job['quality'],false);
            self::log('Schválen profil JPEG '.$job['quality'].'. Ostrý provoz se automaticky pozastaví po prvních '.$job['pilot_target'].' médiích pro kontrolu.');self::schedule();wp_send_json_success('Optimalizace spuštěna');
        }
        if ('approve_pilot'===$action && ($job['phase']??'')==='pilot_review' && !empty($job['approved'])) {
            if ((int)($job['quality']??0)!==(int)($job['approved_quality']??-1)) wp_send_json_error('Profil optimalizace není shodný se schválenou kvalitou.');
            $job['pilot_checked']=true;
            $job['phase']='optimize';$job['previous_phase']='optimize';$job['last_progress']=time();
            self::save_job($job); self::log('Prvních '.$job['processed'].' médií ověřeno. Pokračuji v hromadné optimalizaci.');
            self::schedule(5);wp_send_json_success('Hromadná optimalizace obnovena.');
        }
        if ('pause'===$action && in_array($job['phase']??'', ['scan','sample','optimize'],true)) {
            $job['previous_phase']=$job['phase'];$job['phase']='paused';self::save_job($job);self::log('Úloha pozastavena.');wp_send_json_success('Pozastaveno');
        }
        if ('resume'===$action && ($job['phase']??'')==='paused') {
            if (($job['previous_phase']??'')==='optimize' && ((int)($job['approved_quality']??-1)!==(int)($job['quality']??0))) wp_send_json_error('Schválený profil se změnil.');
            $job['phase']=$job['previous_phase']??'scan';self::save_job($job);self::log('Úloha obnovena.');self::schedule();wp_send_json_success('Obnoveno');
        }
        wp_send_json_error('Akce není dostupná v aktuálním stavu.');
    }
    public static function ajax_status() {
        self::check_ajax(); global $wpdb;
        list($table,$logtable)=self::tables();$job=self::job();$id=(int)($job['id']??0);
        $log=$wpdb->get_results($wpdb->prepare("SELECT level,message,attachment_id,created_at FROM $logtable WHERE job_id=%d ORDER BY id DESC LIMIT 80",$id),ARRAY_A);
        $sample=$wpdb->get_results($wpdb->prepare("SELECT attachment_id,status,before_bytes,after_bytes,saving_bytes,message FROM $table WHERE job_id=%d AND sample=1 ORDER BY attachment_id ASC LIMIT 100",$id),ARRAY_A);
        $out=[];
        foreach((array)$sample as $r) {
            $aid=(int)$r['attachment_id'];$post=get_post($aid);$uses=get_transient('fmo2_uses_'.$aid);
            if (!is_array($uses)) { $uses=[];
            if ($post && $post->post_parent) $uses[]=['url'=>get_permalink($post->post_parent),'label'=>'Nadřazená stránka / produkt'];
            $product_ids=$wpdb->get_col($wpdb->prepare("SELECT post_id FROM {$wpdb->postmeta} WHERE meta_key='_thumbnail_id' AND meta_value=%s LIMIT 3",(string)$aid));
            foreach($product_ids as $pid) $uses[]=['url'=>get_permalink($pid),'label'=>get_the_title($pid)];
            // WooCommerce gallery ID references: index can be broad, so keep this query bounded.
            $gallery=$wpdb->get_col($wpdb->prepare("SELECT post_id FROM {$wpdb->postmeta} WHERE meta_key='_product_image_gallery' AND FIND_IN_SET(%d,meta_value) LIMIT 3",$aid));
            foreach($gallery as $pid) $uses[]=['url'=>get_permalink($pid),'label'=>get_the_title($pid)];
            set_transient('fmo2_uses_'.$aid,$uses,15*MINUTE_IN_SECONDS); }
            $out[]=['id'=>$aid,'name'=>get_the_title($aid),'thumb'=>wp_get_attachment_image_url($aid,'thumbnail'),
                'media'=>wp_get_attachment_url($aid),'uses'=>$uses,'status'=>$r['status'],
                'before'=>size_format((int)$r['before_bytes'],1),'after'=>size_format((int)$r['after_bytes'],1),
                'saving'=>(int)$r['saving_bytes'],'message'=>$r['message'],
                'preview'=>self::preview_url($id,$aid)];
        }
        $pilot_rows=$wpdb->get_results($wpdb->prepare("SELECT attachment_id,status,before_bytes,after_bytes,message FROM $table WHERE job_id=%d AND sample=0 AND status IN ('done','error') ORDER BY updated_at DESC,id DESC LIMIT 25",$id),ARRAY_A);
        $pilot=[];
        if (!empty($job['approved'])) foreach((array)$pilot_rows as $pr) {
            $aid=(int)$pr['attachment_id'];$post=get_post($aid);
            $target=$post && (int)$post->post_parent ? (int)$post->post_parent : 0;
            if (!$target) {
                $target=(int)$wpdb->get_var($wpdb->prepare("SELECT post_id FROM {$wpdb->postmeta} WHERE meta_key='_thumbnail_id' AND meta_value=%s LIMIT 1",(string)$aid));
            }
            $pilot[]=['id'=>$aid,'name'=>get_the_title($aid),'status'=>$pr['status'],'before'=>size_format((int)$pr['before_bytes'],1),
                'after'=>size_format((int)$pr['after_bytes'],1),'message'=>$pr['message'],
                'url'=>$target?get_permalink($target):wp_get_attachment_url($aid)];
        }
        $job['settings_quality']=(int)self::settings()['quality'];
        $job['auto_upload_approved']=((int)get_option('fmo2_approved_quality',0)===(int)self::settings()['quality']);
        $job['human_size']=size_format((int)($job['bytes_before']??0),2);
        $job['human_saved']=size_format((int)($job['saved']??0),2);
        $job['estimated_saving']=size_format((int)(($job['bytes_before']??0)*0.18),2); // heuristic, explicitly approximate
        if (!empty($job['sample_safe']) && ($job['sample_done']??0)>0 && ($job['phase']??'')!=='scan') {
            $sample_bytes=(int)$wpdb->get_var($wpdb->prepare("SELECT SUM(before_bytes) FROM $table WHERE job_id=%d AND sample=1 AND status='done'",$id));
            if ($sample_bytes>0) $job['estimated_saving']=size_format((int)($job['bytes_before']*($job['sample_saved']/$sample_bytes)),2);
        }
        wp_send_json_success(['job'=>$job,'logs'=>$log,'sample'=>$out,'pilot'=>$pilot]);
    }
    /** Only *pending* jobs count as a scheduled successor. The currently running
     * Action Scheduler action can otherwise hide the next run (beta.1 bug). */
    private static function has_pending_action() {
        if (!function_exists('as_get_scheduled_actions')) return false;
        $ids=as_get_scheduled_actions([
            'hook'=>'fmo2_worker',
            'group'=>'fresh-media-optimalizer',
            'status'=>'pending',
            'per_page'=>1,
        ], 'ids');
        return !empty($ids);
    }
    private static function schedule($delay=2) {
        if (function_exists('as_schedule_single_action') && function_exists('as_get_scheduled_actions')) {
            if (!self::has_pending_action()) {
                // Do not use unique=true: a running action must not suppress its successor.
                as_schedule_single_action(time()+max(1,(int)$delay),'fmo2_worker',[], 'fresh-media-optimalizer',false);
            }
        } elseif (!wp_next_scheduled('fmo2_worker')) {
            wp_schedule_single_event(time()+max(1,(int)$delay),'fmo2_worker');
        }
    }
    public static function cron_intervals($schedules) {
        $schedules['fmo2_every_five_minutes']=['interval'=>300,'display'=>'Fresh Media Optimalizer watchdog (5 min)'];
        return $schedules;
    }
    public static function ensure_watchdog() {
        if (!wp_next_scheduled('fmo2_watchdog')) {
            wp_schedule_event(time()+300,'fmo2_every_five_minutes','fmo2_watchdog');
        }
    }
    /** Idempotent recovery when there is work but neither AS nor WP-Cron is queued. */
    public static function watchdog() {
        $j=self::job();
        $phase=$j['phase']??'';
        if (!in_array($phase,['scan','sample','optimize'],true) &&
            !(in_array($phase,['ready','review','completed',''],true) && self::has_uploads())) return;
        if (function_exists('as_schedule_single_action') && function_exists('as_get_scheduled_actions')) {
            if (!self::has_pending_action()) {
                self::log('Automatická kontrola obnovila chybějící naplánovanou úlohu.');
                self::schedule(2);
            }
        } elseif (!wp_next_scheduled('fmo2_worker')) {
            self::log('Automatická kontrola obnovila chybějící WP-Cron úlohu.');
            self::schedule(2);
        }
    }
    public static function new_upload($metadata,$attachment_id,$context) {
        if (!in_array($context,['create','update'],true) || !self::settings()['upload_enabled'] || (int)get_option('fmo2_approved_quality',0)!==(int)self::settings()['quality']) return $metadata;
        if (!in_array(get_post_mime_type($attachment_id),['image/jpeg','image/png'],true)) return $metadata;
        global $wpdb;list($table,)=self::tables();
        $wpdb->replace($table,['job_id'=>0,'attachment_id'=>(int)$attachment_id,'kind'=>'upload','status'=>'queued',
            'sample'=>0,'updated_at'=>current_time('mysql',true)]);
        self::schedule(20);return $metadata;
    }
    /** DB option is acquired atomically. Expired lock is recovered only after 120s.
     * The random token prevents a stale worker from deleting another worker's lock. */
    private static function lease() {
        $token=wp_generate_uuid4();$expires=time()+120;
        if (add_option(self::LOCK,$token.'|'.$expires,'',false)) return $token;
        $raw=(string)get_option(self::LOCK,'');$parts=explode('|',$raw);
        $old_expiry=(int)end($parts);
        if ($old_expiry>=time()) return false;
        // Claim stale lease using a conditional UPDATE; one worker wins.
        global $wpdb;
        $updated=$wpdb->query($wpdb->prepare("UPDATE {$wpdb->options} SET option_value=%s WHERE option_name=%s AND option_value=%s",$token.'|'.$expires,self::LOCK,$raw));
        if ($updated===1) {wp_cache_delete(self::LOCK,'options');return $token;}
        return false;
    }
    private static function unlock($token) {
        global $wpdb;
        $raw=(string)get_option(self::LOCK,'');
        if (strpos($raw,$token.'|')!==0) return;
        $wpdb->query($wpdb->prepare("DELETE FROM {$wpdb->options} WHERE option_name=%s AND option_value=%s",self::LOCK,$raw));
        wp_cache_delete(self::LOCK,'options');
    }
    public static function worker() {
        $token=self::lease();if (!$token) return;
        $start=microtime(true);
        try { self::work(); }
        catch (\Throwable $e) { self::log('Worker selhal: '.$e->getMessage(),'error'); }
        finally {self::unlock($token);}
        $elapsed=microtime(true)-$start;
        $j=self::job();$phase=$j['phase']??'';
        if ($phase==='optimize') {
            $j['batch_duration_ms']=(int)round($elapsed*1000);
            self::save_job($j);
        }
        $delay=$elapsed>6 ? 35 : ($elapsed>3 ? 20 : 10);
        if (in_array($phase,['scan','sample','optimize'],true) ||
            (in_array($phase,['ready','review','completed',''],true) && self::has_uploads())) self::schedule($delay);
    }
    private static function has_uploads() {
        global $wpdb;list($t,)=self::tables();return (bool)$wpdb->get_var("SELECT id FROM $t WHERE job_id=0 AND status='queued' LIMIT 1");
    }
    private static function work() {
        global $wpdb;list($t,)=self::tables();$j=self::job();$phase=$j['phase']??'';
        $deadline=microtime(true)+8;
        if ('scan'===$phase) {
            $ids=$wpdb->get_col($wpdb->prepare("SELECT ID FROM {$wpdb->posts} WHERE post_type='attachment' AND post_mime_type IN ('image/jpeg','image/png') AND post_status='inherit' AND ID>%d ORDER BY ID LIMIT 40",(int)$j['cursor']));
            foreach($ids as $aid) {
                $aid=(int)$aid;$j['cursor']=$aid;
                $bytes=self::asset_bytes($aid);$j['scanned']++;$j['bytes_before']+=$bytes;
                $wpdb->replace($t,['job_id'=>(int)$j['id'],'attachment_id'=>$aid,'kind'=>'library', 'status'=>'queued','sample'=>0,
                    'before_bytes'=>$bytes,'after_bytes'=>$bytes,'saving_bytes'=>0,'updated_at'=>current_time('mysql',true)]);
                if (microtime(true)>$deadline) break;
            }
            if (!$ids || (count($ids)<40 && $j['scanned'] >= (int)$j['total'])) {
                $s=self::settings();$n=min((int)$s['sample_size'],(int)$j['scanned']);
                // Sample across the entire ID range; deterministic and repeatable for the job.
                $wpdb->query($wpdb->prepare("UPDATE $t SET sample=1 WHERE job_id=%d ORDER BY CRC32(CONCAT(attachment_id,'-',%d)) LIMIT %d",(int)$j['id'],(int)$j['id'],$n));
                $j['sample_total']=$n;$j['phase']='ready';
                self::log('Analýza dokončena. Zkontrolováno '.$j['scanned'].' obrázků; vzorek '.$n.'.');
            }
            self::save_job($j);
        } elseif (in_array($phase,['sample','optimize'],true)) {
            $id=(int)$j['id'];$sample= 'sample'===$phase ? 1 : null;
            $limit=('optimize'===$phase ? ((int)($j['batch_duration_ms']??4000)<3000 ? 4 : 2) : 4);$done=0;
            if ($phase==='optimize' && empty($j['pilot_checked'])) $limit=min($limit,max(0,(int)($j['pilot_target']??100)-(int)($j['processed']??0)));
            // On timeout/fatal error a previously claimed row might remain processing.
            // Since the worker has the single lock, it is safe to return stale rows to queue.
            $stale=gmdate('Y-m-d H:i:s',time()-180);
            $stale_rows=$wpdb->get_results($wpdb->prepare("SELECT id,message,attachment_id FROM $t WHERE job_id=%d AND status='processing' AND updated_at<%s LIMIT 10",$id,$stale),ARRAY_A);
            foreach((array)$stale_rows as $sr) {
                if (strpos((string)$sr['message'],'Obnoveno po pádu')===0) {
                    $wpdb->update($t,['status'=>'error','message'=>'Opakovaný pád workeru – položka přeskočena','updated_at'=>current_time('mysql',true)],['id'=>(int)$sr['id']]);
                    $j['errors']++; if ($phase==='optimize') $j['processed']++; else $j['sample_done']++;
                    self::log('Opakovaně selhávající obrázek přeskočen: '.(int)$sr['attachment_id'],'error',(int)$sr['attachment_id']);
                } else {
                    $wpdb->update($t,['status'=>'queued','message'=>'Obnoveno po pádu workeru','updated_at'=>current_time('mysql',true)],['id'=>(int)$sr['id']]);
                    self::log('Obnovuji přerušený obrázek '.(int)$sr['attachment_id'],'warning',(int)$sr['attachment_id']);
                }
            }
            if ($phase==='optimize' && (empty($j['approved']) || (int)($j['approved_quality']??-1)!==(int)($j['quality']??0))) {
                $j['phase']='paused';$j['previous_phase']='optimize';self::save_job($j);
                self::log('Worker zastaven: neschválená nebo odlišná kvalita JPEG.','error');return;
            }
            while($done<$limit && microtime(true)<$deadline) {
                $sql = 'sample'===$phase
                    ? $wpdb->prepare("SELECT * FROM $t WHERE job_id=%d AND sample=1 AND status='queued' ORDER BY id LIMIT 1",$id)
                    : $wpdb->prepare("SELECT * FROM $t WHERE job_id=%d AND status='queued' ORDER BY id LIMIT 1",$id);
                $row=$wpdb->get_row($sql,ARRAY_A);
                if (!$row) break;
                $aid=(int)$row['attachment_id'];
                // Never begin another file after an operator pauses the job.
                $live=self::job();
                if (($live['phase']??'')!==$phase || (int)($live['id']??0)!==$id) break;
                $wpdb->update($t,['status'=>'processing','updated_at'=>current_time('mysql',true)],['id'=>(int)$row['id']]);
                $r=('sample'===$phase) ? self::preview_optimize($aid,(int)$j['quality'],(int)$j['id']) : self::optimize($aid,(int)$j['quality']);
                $status=$r['ok']?'done':'error';$before=(int)$r['before'];$after=(int)$r['after'];
                $wpdb->update($t,['status'=>$status,'before_bytes'=>$before,'after_bytes'=>$after,
                    'saving_bytes'=>max(0,$before-$after),'message'=>$r['message'],'updated_at'=>current_time('mysql',true)],['id'=>(int)$row['id']]);
                if ('sample'!==$phase) {$j['processed']++;$j['saved']+=max(0,$before-$after);}
                if ('sample'===$phase) { $j['sample_done']++;$j['sample_saved']+=max(0,$before-$after); }
                if (!$r['ok']) $j['errors']++;
                $j['last_progress']=time();
                self::log(($r['ok']?'Hotovo: ':'Přeskočeno: ').$aid.' · '.$r['message'],$r['ok']?'info':'warning',$aid);
                $done++;
            }
            $pending=(int)$wpdb->get_var('sample'===$phase
                ? $wpdb->prepare("SELECT COUNT(*) FROM $t WHERE job_id=%d AND sample=1 AND status='queued'",$id)
                : $wpdb->prepare("SELECT COUNT(*) FROM $t WHERE job_id=%d AND status='queued'",$id));
            $in_progress=(int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM $t WHERE job_id=%d AND status='processing'",$id));
            if ($phase==='optimize' && (int)$j['processed']>=25 && (int)$j['errors']>=10 &&
                ((int)$j['errors']*100/max(1,(int)$j['processed']))>=20) {
                $j['phase']='paused';$j['previous_phase']='optimize';
                self::log('Automaticky pozastaveno: příliš mnoho chyb v prvních dávkách. Zkontrolujte protokol.','error');
            }
            if ($phase==='optimize' && $j['phase']==='optimize' && empty($j['pilot_checked']) && (int)$j['processed'] >= (int)($j['pilot_target']??100) && $pending) {
                $j['phase']='pilot_review';
                self::log('Kontrolní zastávka po '.$j['processed'].' ostrých médiích. Ověřte produkty a pokračujte potvrzením pilotní dávky.');
            }
            if (!$pending && !$in_progress) {
                $j['phase']='sample'===$phase?'review':'completed';
                self::log('sample'===$phase?'Vzorek dokončen – zkontrolujte obrázky a schvalte pokračování.':'Hromadná optimalizace dokončena.');
            }
            $latest=self::job();
            if (($latest['phase']??'')==='paused' && (int)($latest['id']??0)===$id) {
                $j['phase']='paused';$j['previous_phase']=$phase;
            }
            self::save_job($j);
        }
        // New uploads are independent of the one-time library run; do not compete with bulk work.
        if (in_array($phase,['ready','review','completed',''],true) && self::settings()['upload_enabled'] && (int)get_option('fmo2_approved_quality',0)===(int)self::settings()['quality']) {
            $rows=$wpdb->get_results("SELECT * FROM $t WHERE job_id=0 AND status='queued' ORDER BY id LIMIT 1",ARRAY_A);
            foreach((array)$rows as $row) {
                if (microtime(true)>$deadline) break;
                $result=self::optimize((int)$row['attachment_id'],(int)self::settings()['quality']);
                $wpdb->update($t,['status'=>$result['ok']?'done':'error','before_bytes'=>$result['before'],
                    'after_bytes'=>$result['after'],'saving_bytes'=>max(0,$result['before']-$result['after']),
                    'message'=>$result['message'],'updated_at'=>current_time('mysql',true)],['id'=>(int)$row['id']]);
            }
        }
    }
    private static function asset_bytes($aid) {
        $file=get_attached_file($aid);if (!$file || !is_file($file)) return 0;
        $bytes=(int)filesize($file);$meta=wp_get_attachment_metadata($aid);
        foreach((array)($meta['sizes']??[]) as $size) {
            if (empty($size['file'])) continue;
            $path=dirname($file).'/'.basename($size['file']);
            if (is_file($path) && realpath($path)!==realpath($file)) $bytes+=(int)filesize($path);
        }
        return $bytes;
    }
    /** Public temporary preview for side-by-side visual verification; not used by products. */
    private static function preview_path($jobid,$aid) {
        $uploads=wp_upload_dir();
        return trailingslashit($uploads['basedir']).'fmo-previews/'.absint($jobid).'/'.absint($aid).'.jpg';
    }
    private static function preview_url($jobid,$aid) {
        $file=self::preview_path($jobid,$aid);
        if (!is_file($file)) return '';
        $uploads=wp_upload_dir();
        return trailingslashit($uploads['baseurl']).'fmo-previews/'.absint($jobid).'/'.absint($aid).'.jpg';
    }
    /** Validate on temporary files; never replace the live original or any thumbnail. */
    private static function preview_optimize($aid,$quality,$jobid) {
        $file=get_attached_file($aid);$before=self::asset_bytes($aid);
        if (!$file || !is_file($file)) return ['ok'=>false,'before'=>$before,'after'=>$before,'message'=>'Soubor chybí'];
        $mime=get_post_mime_type($aid);
        if ($mime==='image/png') return ['ok'=>true,'before'=>$before,'after'=>$before,'message'=>'PNG ponecháno bez změny (aktuální režim JPEG)'];
        if ($mime!=='image/jpeg') return ['ok'=>false,'before'=>$before,'after'=>$before,'message'=>'Nepodporovaný formát'];
        $meta=wp_get_attachment_metadata($aid);$paths=[$file];
        foreach((array)($meta['sizes']??[]) as $size) if (!empty($size['file'])) $paths[]=dirname($file).'/'.basename($size['file']);
        $paths=array_unique($paths);$would_save=0;$errors=[];$warnings=[];
        $old_preview=self::preview_path($jobid,$aid);
        if (is_file($old_preview)) @unlink($old_preview);
        foreach($paths as $p) {
            if (!is_file($p)) {
                // Do not silently approve a missing registered thumbnail.
                $errors[]='Chybějící velikost: '.basename($p);
                continue;
            }
            $current=(int)filesize($p);
            $editor=wp_get_image_editor($p);
            if (is_wp_error($editor)) { $errors[]='Editor: '.basename($p).' ('.$editor->get_error_code().')'; continue; }
            $editor->set_quality($quality);
            // wp_tempnam() creates an empty .tmp file. WordPress image editors can
            // change the output extension on save; always inspect the returned path.
            $tmp=wp_tempnam('fmo-preview.jpg');
            if (!$tmp) { $errors[]='Nelze vytvořit dočasný soubor'; continue; }
            $result=$editor->save($tmp,'image/jpeg');
            $output=(!is_wp_error($result) && is_array($result) && !empty($result['path'])) ? $result['path'] : '';
            if (is_wp_error($result) || !$output || !is_file($output)) {
                $errors[]='Nelze uložit test: '.basename($p).(is_wp_error($result)?' ('.$result->get_error_code().')':'');
                if (is_file($tmp)) @unlink($tmp);
                if ($output && $output!==$tmp && is_file($output)) @unlink($output);
                continue;
            }
            $new=(int)filesize($output);
            $oldinfo=@getimagesize($p);$newinfo=@getimagesize($output);
            $valid=$oldinfo && $newinfo && (int)$oldinfo[0]===(int)$newinfo[0]
                && (int)$oldinfo[1]===(int)$newinfo[1] && $new>0
                && ($newinfo[2]??null)===IMAGETYPE_JPEG;
            if (!$valid) {
                $errors[]='Nesouhlasí rozměry nebo formát: '.basename($p);
            } elseif ($new<$current && ($current-$new)>=max(1024,(int)ceil($current*0.02))) {
                $would_save+=$current-$new;
                if ($p===$file) {
                    $preview=self::preview_path($jobid,$aid);
                    if (!wp_mkdir_p(dirname($preview)) || !@copy($output,$preview)) {
                        $errors[]='Nepodařilo se uložit náhled: '.basename($p);
                    }
                }
            }
            if (is_file($output)) @unlink($output);
            if ($output!==$tmp && is_file($tmp)) @unlink($tmp);
        }
        $message=($errors ? implode('; ',array_slice($errors,0,3)).'. ' : '').'Test bez změny originálu: '.
            ($would_save ? 'potenciálně '.size_format($would_save,1) : 'bez úspory');
        return ['ok'=>count($errors)===0,'before'=>$before,'after'=>max(0,$before-$would_save),'message'=>$message];
    }
    /** Validated, atomic, same-path JPEG replacement. No period when the public URL is missing. */
    private static function optimize($aid,$quality) {
        $file=get_attached_file($aid);$before=self::asset_bytes($aid);
        if (!$file || !is_file($file)) return ['ok'=>false,'before'=>$before,'after'=>$before,'message'=>'Originál není dostupný'];
        $mime=get_post_mime_type($aid);
        if ($mime==='image/png') return ['ok'=>true,'before'=>$before,'after'=>$before,'message'=>'PNG ponecháno bez změny'];
        if ($mime!=='image/jpeg') return ['ok'=>false,'before'=>$before,'after'=>$before,'message'=>'Nepodporovaný formát'];
        $meta=wp_get_attachment_metadata($aid);$paths=[$file];
        foreach ((array)($meta['sizes']??[]) as $size) if (!empty($size['file'])) $paths[]=dirname($file).'/'.basename($size['file']);
        $paths=array_unique($paths);$saved=0;$problems=[];
        foreach($paths as $p) {
            // Some JPEG attachments may reference a PNG/GIF thumbnail; do not convert its extension in place.
            if (!preg_match('/\.(?:jpg|jpeg)$/i',$p)) continue;
            if (!is_file($p) || !is_writable($p)) {$problems[]='Nelze otevřít '.basename($p);continue;}
            $oldinfo=@getimagesize($p);
            if (!$oldinfo || (int)$oldinfo[2]!==IMAGETYPE_JPEG) {$problems[]='Není JPEG: '.basename($p);continue;}
            $pixels=(int)$oldinfo[0]*(int)$oldinfo[1];
            if ($pixels>18000000) {$problems[]='Velmi velký obrázek přeskočen: '.basename($p);continue;}
            clearstatcache(true,$p);$current=(int)filesize($p);
            $editor=wp_get_image_editor($p);
            if (is_wp_error($editor)) {$problems[]='Editor nedostupný: '.basename($p);continue;}
            $editor->set_quality($quality);
            $tmp=dirname($p).'/.fmo-'.wp_generate_uuid4().'.jpg';
            $r=$editor->save($tmp,'image/jpeg');
            $output=(!is_wp_error($r) && is_array($r) && !empty($r['path']))?$r['path']:'';
            if (!$output || !is_file($output) || dirname($output)!==dirname($p)) {
                if (is_file($tmp)) @unlink($tmp);
                if ($output && $output!==$tmp && is_file($output)) @unlink($output);
                $problems[]='Dočasný JPEG nelze uložit: '.basename($p);continue;
            }
            clearstatcache(true,$output);$new=(int)filesize($output);
            $newinfo=@getimagesize($output);
            $valid=$newinfo && (int)$newinfo[2]===IMAGETYPE_JPEG &&
                (int)$oldinfo[0]===(int)$newinfo[0] && (int)$oldinfo[1]===(int)$newinfo[1];
            if (!$valid || $new<1 || ($current-$new)<max(1024,(int)ceil($current*0.02))) { @unlink($output);if ($output!==$tmp) @unlink($tmp);continue; }
            clearstatcache(true,$p);
            if (!is_file($p) || (int)filesize($p)!==$current) { @unlink($output);$problems[]='Zdroj se během komprese změnil: '.basename($p);continue; }
            @chmod($output,fileperms($p)&0777);
            // POSIX rename() over an existing file is atomic when both are in same directory.
            // The original remains in place if replacement fails.
            if (!@rename($output,$p)) { @unlink($output);$problems[]='Atomické nahrazení selhalo: '.basename($p);continue; }
            if ($output!==$tmp && is_file($tmp)) @unlink($tmp);
            $saved+=$current-$new;
        }
        clearstatcache();$after=self::asset_bytes($aid);
        if ($after<$before && is_array($meta)) {
            if (array_key_exists('filesize',$meta) && is_file($file)) $meta['filesize']=(int)filesize($file);
            foreach((array)($meta['sizes']??[]) as $key=>$size) {
                $p=dirname($file).'/'.basename($size['file']??'');
                if (!empty($size['file']) && isset($meta['sizes'][$key]['filesize']) && is_file($p)) $meta['sizes'][$key]['filesize']=(int)filesize($p);
            }
            wp_update_attachment_metadata($aid,$meta);
        }
        $ok=empty($problems);
        return ['ok'=>$ok,'before'=>$before,'after'=>$after,
            'message'=>($problems ? implode('; ',array_slice($problems,0,2)).'. ' : '').
                ($after<$before?'Ušetřeno '.size_format($before-$after,1):'Bez zmenšení')];
    }
}
