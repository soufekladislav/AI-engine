<?php
namespace Fresh_Media_Optimalizer;
if (!defined('ABSPATH')) exit;
class Updater {
    const URL = 'https://www.freshcrackers.cz/wp-content/uploads/fresh-crackers/fresh-media-optimalizer/manifest.json';
    public static function boot() {
        add_filter('site_transient_update_plugins', [__CLASS__, 'updates']);
        add_filter('plugins_api', [__CLASS__, 'info'], 20, 3);
        add_action('load-update-core.php', [__CLASS__, 'manual_check']);
    }
    public static function manual_check() {
        if (current_user_can('update_plugins') && !empty($_GET['force-check'])) delete_transient('fmo_remote_update_manifest_v3');
    }
    private static function remote() {
        $data = get_transient('fmo_remote_update_manifest_v3');
        if (is_array($data)) return $data;
        // Negative cache also prevents repeated requests after a failed check.
        set_transient('fmo_remote_update_manifest_v3', [], HOUR_IN_SECONDS);
        $response = wp_remote_get(self::URL, ['timeout'=>3, 'headers'=>['Accept'=>'application/json']]);
        if (is_wp_error($response) || 200 !== wp_remote_retrieve_response_code($response)) return [];
        $data = json_decode(wp_remote_retrieve_body($response), true);
        if (!is_array($data) || empty($data['version']) || empty($data['package'])) return [];
        set_transient('fmo_remote_update_manifest_v3', $data, 24 * HOUR_IN_SECONDS);
        return $data;
    }
    public static function updates($transient) {
        if (!is_object($transient) || empty($transient->checked)) return $transient;
        $remote = self::remote();
        if (empty($remote['version']) || empty($remote['package']) || !filter_var($remote['package'], FILTER_VALIDATE_URL)) return $transient;
        if (version_compare(FMO_VERSION, (string)$remote['version'], '>=')) return $transient;
        $key = plugin_basename(FMO_PLUGIN_FILE);
        $transient->response[$key] = (object) [
            'slug'=>'fresh-media-optimalizer', 'plugin'=>$key,
            'new_version'=>(string)$remote['version'],
            'url'=>(string)($remote['homepage'] ?? 'https://freshcrackers.cz/'),
            'package'=>(string)$remote['package'],
        ];
        return $transient;
    }
    public static function info($result, $action, $args) {
        if ('plugin_information' !== $action || empty($args->slug) || 'fresh-media-optimalizer' !== $args->slug) return $result;
        $remote = self::remote(); if (empty($remote['version'])) return $result;
        return (object)[
            'name'=>'Fresh Media Optimalizer', 'slug'=>'fresh-media-optimalizer',
            'version'=>$remote['version'], 'author'=>'Fresh Crackers',
            'homepage'=>$remote['homepage'] ?? 'https://freshcrackers.cz/',
            'download_link'=>$remote['package'] ?? '',
            'requires'=>$remote['requires'] ?? '6.2', 'requires_php'=>$remote['requires_php'] ?? '7.4',
            'sections'=>['description'=>wp_kses_post($remote['description'] ?? 'Optimalizace médií.'),
                        'changelog'=>wp_kses_post($remote['changelog'] ?? '')],
        ];
    }
}
