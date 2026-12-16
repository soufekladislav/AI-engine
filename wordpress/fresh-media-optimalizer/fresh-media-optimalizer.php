<?php
/**
 * Plugin Name: Fresh Media Optimalizer
 * Description: Pilotní vzdálená optimalizace obrázků v AI Engine.
 * Version: 2.1.0-beta.2
 * Author: Fresh Crackers
 * Author URI: https://www.freshcrackers.cz/
 * Plugin URI: https://www.freshcrackers.cz/nase-pluginy/fresh-media-optimalizer/
 * Update URI: https://www.freshcrackers.cz/
 * Text Domain: fresh-media-optimalizer
 * Fresh Console: yes
 * Fresh Admin Slug: fresh-media-optimalizer
 * Fresh Icon: dashicons-format-image
 * Fresh Description: Optimalizace obrázků a úspora místa
 * Fresh Tabs: Přehled|upload.php?page=fresh-media-optimalizer;Nastavení|upload.php?page=fresh-media-optimalizer&tab=settings
 * Requires at least: 6.2
 * Requires PHP: 7.4
 */
if (!defined('ABSPATH')) exit;
define('FMO_VERSION', '2.1.0-beta.2');
define('FMO_PLUGIN_FILE', __FILE__);
define('FMO_PLUGIN_DIR', plugin_dir_path(__FILE__));
define('FMO_PLUGIN_URL', plugin_dir_url(__FILE__));
require_once FMO_PLUGIN_DIR . 'includes/class-fmo-workflow.php';
require_once FMO_PLUGIN_DIR . 'includes/class-fmo-updater.php';
require_once FMO_PLUGIN_DIR . 'includes/class-fmo-remote.php';
\Fresh_Media_Optimalizer\Remote::boot();
\Fresh_Media_Optimalizer\Updater::boot();
register_activation_hook(__FILE__, ['\Fresh_Media_Optimalizer\Remote', 'migrate']);
register_deactivation_hook(__FILE__, ['\Fresh_Media_Optimalizer\Remote', 'deactivate']);
