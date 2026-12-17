"""Simulated WP state transitions for the bounded library cursor (no HTTP)."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT=Path(__file__).resolve().parents[1]
PLUGIN=ROOT/"wordpress/fresh-media-optimalizer/includes/class-fmo-remote.php"
PHP=r'''
define('ABSPATH', __DIR__);
$GLOBALS['o']=[];
function get_option($k,$d=false){return $GLOBALS['o'][$k]??$d;}
function update_option($k,$v,$autoload=false){$GLOBALS['o'][$k]=$v;return true;}
function delete_option($k){unset($GLOBALS['o'][$k]);return true;}
function get_post_meta($id,$key,$single=true){return $key==='_fmo_optimized_sha'?'already':null;}
function get_post_mime_type($id){return 'image/jpeg';}
function update_post_meta($id,$key,$value){return true;}
function wp_next_scheduled($name){return false;}
function wp_schedule_event(...$args){}
function wp_json_encode($v){return json_encode($v);}
function wp_safe_remote_request($url,$args){$GLOBALS['calls'][]=$url; return array_shift($GLOBALS['responses']);}
function is_wp_error($r){return false;}
function wp_remote_retrieve_response_code($r){return $r[0];}
function wp_remote_retrieve_body($r){return json_encode(['state'=>$r[1]]);}
class DB {
 public $posts='wp_posts';public $last_error='';
 function prepare($sql,...$args){return $args;}
 function get_col($args){[$cursor,$horizon,$limit]=$args;return array_slice(array_values(array_filter(range(1,12),fn($id)=>$id>$cursor&&$id<=$horizon)),0,$limit);}
}
$GLOBALS['wpdb']=new DB();
require $argv[1];
function call_private($name,...$args){$m=new ReflectionMethod(\Fresh_Media_Optimalizer\Remote::class,$name);$m->setAccessible(true);return $m->invoke(null,...$args);}
function check($ok,$msg){if(!$ok)throw new Exception($msg);}
$k='fmo_remote_batch';$jk='fmo_remote_job';
$b=['library'=>true,'ids'=>[],'index'=>0,'cursor'=>0,'horizon'=>12,'total'=>12,'scanned'=>0,'acked'=>0,'skipped'=>0,'failed'=>0,'saved_bytes'=>0,'results'=>[],'paused'=>false,'complete'=>false];
update_option($k,$b);
call_private('library_step',get_option($k));
check(get_option($k)['scanned']===10,'first bounded window');
check(get_option($k)['cursor']===10,'cursor after ten');
call_private('library_control','pause_library');
call_private('library_step',get_option($k));
check(get_option($k)['scanned']===10,'pause must not advance');
call_private('library_control','start_library');
call_private('library_step',get_option($k));
check(get_option($k)['scanned']===12,'next window');
call_private('library_step',get_option($k));
check(get_option($k)['complete']===true,'completion');
call_private('library_control','reset_library');
check(!get_option($k),'reset clears only finished run');
update_option($k,$b);
update_option($jk,['attachment_id'=>1,'state'=>'local','key'=>'known','admission_started'=>true]);
call_private('library_control','reset_library');
check(get_option($k)['drain']===true && get_option($jk)['key']==='known','uncertain job must drain, preserve key');
call_private('library_control','start_library');
check(!get_option($k)['paused'] && get_option($jk)['key']==='known','resume preserves key');
$j=get_option($jk);$j['admission_rejected']=true;update_option($jk,$j);
call_private('library_control','reset_library');
check(!get_option($k)&&!get_option($jk),'known rejected admission can be reset without a new debit');
update_option($k,$b);
update_option($jk,['attachment_id'=>1,'state'=>'local','key'=>'known','admission_started'=>true]);
for ($n=1;$n<=4;$n++) {
    call_private('pause_on_error',new RuntimeException('busy',503));
    check((bool)get_option($k)['paused']===($n===4),'only pause after 3 retries');
    check(get_option($jk)['key']==='known','never change admission key');
}
delete_option($k);
update_option('fmo_remote_connection',['token'=>'fixture']);
update_option($jk,['id'=>'job','state'=>'processing','key'=>'known','stopping'=>true]);
$GLOBALS['responses']=[[409,''],[200,'processing'],[200,'cancelled']];
call_private('advance');
check(get_option($jk)['stopping']===true,'must wait for encoder');
call_private('advance');
check(get_option($jk)['state']==='cancelled','cancel confirmed');
check(count($GLOBALS['calls'])===3 && substr($GLOBALS['calls'][2],-7)==='/cancel','no new submission');
'''
class LibraryTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("php"),"PHP CLI required")
    def test_cursor_pause_resume_and_safe_reset(self):
        subprocess.run(["php","-r",PHP,str(PLUGIN)],check=True)
