"""WP UI smoke/contract checks; real WordPress acceptance remains required."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "wordpress/fresh-media-optimalizer"

PHP = r'''
define('ABSPATH', __DIR__);
define('FMO_PLUGIN_URL', 'https://example.test/wp-content/plugins/fresh-media-optimalizer/');
define('FMO_VERSION', 'test');
function current_user_can($cap) { return $cap === 'manage_options'; }
function get_option($key, $default = false) { return $GLOBALS['fixture'][$key] ?? $default; }
function get_transient($key) { return false; }
function delete_transient($key) {}
function get_current_user_id() { return 1; }
function admin_url($path) { return 'https://example.test/wp-admin/'.$path; }
function esc_html($s) { return htmlspecialchars((string)$s, ENT_QUOTES, 'UTF-8'); }
function esc_url($s) { return esc_html($s); }
function esc_attr($s) { return esc_html($s); }
function wp_nonce_field($s) { echo '<input name="_wpnonce" value="test">'; }
function selected($a,$b,$echo=false) { return $a===$b ? 'selected' : ''; }
function sanitize_text_field($s) { return strip_tags($s); }
function wp_unslash($s) { return $s; }
function size_format($s) { return (string)$s; }
function wp_enqueue_media() {}
function wp_get_attachment_url($id) {return 'https://example.test/linda.png';}
function wp_get_attachment_image($id,$size) {return '<img src="thumb.png">';}
function wp_date($format,$time) {return date($format,$time);}
function wp_enqueue_script(...$args) {}
function wp_enqueue_style(...$args) { $GLOBALS['assets'][] = $args[0]; }
require $argv[1];
$GLOBALS['fixture'] = json_decode($argv[2], true);
$GLOBALS['assets'] = [];
\Fresh_Media_Optimalizer\Remote::enqueue_admin('index.php');
if ($GLOBALS['assets']) throw new Exception('CSS leaked to unrelated admin page');
\Fresh_Media_Optimalizer\Remote::enqueue_admin('media_page_fresh-media-optimalizer');
if ($GLOBALS['assets'] !== ['fmo-remote-poppins','fmo-remote-admin']) throw new Exception('missing scoped styles');
\Fresh_Media_Optimalizer\Remote::page();
'''

class WordPressUX(unittest.TestCase):
    def test_console_metadata_matches_registered_page(self):
        header=(PLUGIN/"fresh-media-optimalizer.php").read_text()
        remote=(PLUGIN/"includes/class-fmo-remote.php").read_text()
        self.assertIn("Fresh Admin Slug: upload.php?page=fresh-media-optimalizer", header)
        self.assertNotIn("&tab=settings", header)
        self.assertIn("add_media_page('Fresh Media', 'Fresh Media', 'manage_options', 'fresh-media-optimalizer'", remote)

    @unittest.skipUnless(shutil.which("php"), "PHP CLI required")
    def test_page_keeps_pilot_controls(self):
        def render(fixture):
            return subprocess.check_output(["php","-r",PHP,str(PLUGIN/"includes/class-fmo-remote.php"),json.dumps(fixture)], text=True)
        disconnected=render({})
        self.assertIn('value="pair"', disconnected)
        self.assertNotIn('value="prepare"', disconnected)
        active=render({"fmo_remote_connection":{"state":"active"}})
        for marker in ('name="accept_charge"','name="auto_apply"','value="prepare"','value="sync"','value="settings"','value="status"'):
            self.assertIn(marker, active)
        ready=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_job":{"state":"ready","attachment_id":1,"id":"job","mode":"preview"}})
        self.assertIn('value="download_preview"',ready)
        self.assertNotIn('value="apply"',ready)
        self.assertNotIn('value="prepare"',ready)

        expired=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_job":{"state":"expired","key":"old","attachment_id":8216,"bytes":3097717,"result":{"after_bytes":3068618}}})
        self.assertIn('value="prepare"',expired)
        self.assertIn('value="repeat"',expired)
        self.assertIn('Vypršel časový limit',expired)
        self.assertNotIn('expired',expired)
        self.assertNotIn('8216',expired)
        self.assertIn('linda.png',expired)
        self.assertIn('thumb.png',expired)
        queued=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_job":{"state":"queued","attachment_id":1,"id":"job"}})
        self.assertIn('value="cancel"',queued)
        self.assertNotIn('value="repeat"',queued)
        self.assertIn('Čeká ve frontě',queued)
        self.assertIn('value="inventory"',expired)
        recovering=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_job":{"state":"failed","attachment_id":1,"migration":{"phase":"prepared"}}})
        self.assertNotIn('value="prepare"',recovering)
        inventory=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_inventory":{"total":120,"scanned":100,"local":90,"eligible":80,"marked":10,"bytes":2000000,"potential_bytes":1000000,"candidates":[11,12],"running":True}})
        self.assertIn('data-fmo-picker',inventory)
        self.assertNotIn('value="11,12"',inventory)
        self.assertIn('Analýza probíhá',inventory)

        completed=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_inventory":{"total":12,"scanned":12,"local":12,"eligible":12,"marked":0,"bytes":2000000,"potential_bytes":1000000,"candidates":[11,12],"running":False}})
        self.assertIn('value="start_library"',completed)
        running=render({"fmo_remote_connection":{"state":"active"},"fmo_remote_batch":{"library":True,"ids":[11,12],"index":0,"total":12,"scanned":0,"acked":0,"skipped":0,"failed":0}})
        self.assertIn('value="pause_library"',running)
        self.assertNotIn('value="start_library"',running)
        self.assertNotIn('value="reset_library"',running)
        self.assertNotIn('value="prepare"',running)
