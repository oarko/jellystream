<?php
require_once '../config/config.php';
require_once '../includes/api_client.php';

$api = new ApiClient();

$channel_id = isset($_GET['id']) ? intval($_GET['id']) : null;
$is_edit    = $channel_id !== null;

// Load existing channel data when editing
$channel = null;
if ($is_edit) {
    $resp = $api->getChannel($channel_id);
    if ($resp['success']) {
        $channel = $resp['data'];
    } else {
        die('Channel not found');
    }
}

// Load Jellyfin libraries for the picker
$lib_resp  = $api->getJellyfinLibraries();
$jf_libraries = ($lib_resp['success'] && isset($lib_resp['data']['libraries']))
    ? $lib_resp['data']['libraries']
    : [];

// Pre-fill JellyStream public URL from health endpoint (JELLYSTREAM_PUBLIC_URL setting)
// Falls back to the browser hostname if not configured.
$health_resp = $api->healthCheck();
$configured_public_url = $health_resp['data']['public_url'] ?? null;
if ($configured_public_url) {
    $public_url_default = $configured_public_url;
} else {
    $hostname = strtok($_SERVER['HTTP_HOST'] ?? 'localhost', ':');
    $public_url_default = "http://{$hostname}:8000";
}
$public_url_is_local = in_array(
    parse_url($public_url_default, PHP_URL_HOST),
    ['localhost', '127.0.0.1', '::1']
);
?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title><?php echo $is_edit ? 'Edit' : 'Create'; ?> Channel - <?php echo APP_NAME; ?></title>
    <link rel="stylesheet" href="/static/css/style.css">
    <style>
        body { font-family: Arial, sans-serif; background: #181818; color: #fff; margin: 0; padding: 20px; }
        .container { max-width: 800px; margin: 0 auto; }
        .card { background: #1F1F1F; border-radius: 8px; padding: 24px; margin-bottom: 20px; }
        h1 { color: #00A4DC; margin: 0 0 4px; }
        h2 { color: #ccc; font-size: 16px; margin: 0 0 16px; border-bottom: 1px solid #333; padding-bottom: 8px; }
        .form-group { margin-bottom: 16px; }
        label { display: block; margin-bottom: 6px; color: #aaa; font-size: 14px; }
        input[type=text], input[type=number], select, textarea {
            width: 100%; padding: 9px 12px; background: #2a2a2a; border: 1px solid #444;
            border-radius: 4px; color: #fff; font-size: 14px; box-sizing: border-box;
        }
        input[type=text]:focus, select:focus { outline: none; border-color: #00A4DC; }
        .toggle-row { display: flex; align-items: center; gap: 12px; }
        .toggle-row label { margin: 0; color: #ccc; }
        .switch { position: relative; display: inline-block; width: 44px; height: 24px; }
        .switch input { opacity: 0; width: 0; height: 0; }
        .slider { position: absolute; cursor: pointer; inset: 0; background: #444; border-radius: 24px; transition: .3s; }
        .slider:before { position: absolute; content:""; height:18px; width:18px; left:3px; bottom:3px; background:#fff; border-radius:50%; transition:.3s; }
        input:checked + .slider { background: #00A4DC; }
        input:checked + .slider:before { transform: translateX(20px); }

        /* Library list */
        .lib-list { list-style: none; margin: 0; padding: 0; }
        .lib-item { display: flex; align-items: center; gap: 10px; background: #2a2a2a; border-radius: 6px; padding: 8px 12px; margin-bottom: 8px; }
        .lib-item .lib-name { flex: 1; font-size: 14px; }
        .lib-item .lib-type { font-size: 12px; color: #888; }
        .lib-item button { background: #c0392b; border: none; color: #fff; border-radius: 4px; padding: 4px 10px; cursor: pointer; font-size: 12px; }
        .add-row { display: flex; gap: 8px; align-items: center; margin-top: 8px; }
        .add-row select { flex: 1; }
        .add-row button { background: #00A4DC; border: none; color: #fff; border-radius: 4px; padding: 8px 14px; cursor: pointer; white-space: nowrap; }

        /* Genre filters */
        .genre-list { list-style: none; margin: 0; padding: 0; }
        .genre-item { display: flex; align-items: center; gap: 10px; background: #2a2a2a; border-radius: 6px; padding: 8px 12px; margin-bottom: 8px; }
        .genre-item .genre-ft { font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 10px; flex-shrink: 0; }
        .genre-item .genre-ft.ft-include { background: #1b5e20; color: #a5d6a7; }
        .genre-item .genre-ft.ft-exclude { background: #7f0000; color: #ef9a9a; }
        .genre-item .genre-name { flex: 1; font-size: 14px; }
        .genre-item .genre-ct { font-size: 12px; color: #888; }
        .genre-item button { background: #c0392b; border: none; color: #fff; border-radius: 4px; padding: 4px 10px; cursor: pointer; font-size: 12px; }
        .genre-add-row { display: flex; gap: 8px; align-items: center; margin-top: 8px; flex-wrap: wrap; }
        .genre-add-row select { flex: 2; min-width: 120px; }
        .genre-add-row select.ct-select { flex: 1; min-width: 100px; }
        .genre-add-row select.ft-select { flex: 1; min-width: 100px; }
        .genre-add-row button { background: #00A4DC; border: none; color: #fff; border-radius: 4px; padding: 8px 14px; cursor: pointer; white-space: nowrap; }
        .genre-loading { font-size: 12px; color: #888; margin-top: 4px; min-height: 16px; }

        .form-actions { display: flex; gap: 12px; justify-content: flex-end; margin-top: 8px; }
        .btn { padding: 10px 22px; border-radius: 4px; border: none; cursor: pointer; font-size: 14px; text-decoration: none; display: inline-block; }
        .btn-primary { background: #00A4DC; color: #fff; }
        .btn-secondary { background: #444; color: #fff; }
        #status-msg { margin-top: 16px; padding: 12px; border-radius: 6px; display: none; font-size: 14px; }
        .status-ok  { background: #1b5e20; color: #a5d6a7; }
        .status-err { background: #7f0000; color: #ef9a9a; }
        .hint { font-size: 12px; color: #666; margin-top: 4px; }
        #genre-section { display: none; }

        @media(max-width:640px) {
            /* Collapse the 2-col tuner/bitrate grid */
            div[style*="grid-template-columns:1fr 1fr"] { display: block !important; }
            /* Collapse the 3-col toggle grid */
            div[style*="grid-template-columns:1fr 1fr 1fr"] { display: flex !important; flex-wrap: wrap !important; gap: 10px !important; }
            /* Genre add row: stack selects + button */
            .genre-add-row { flex-direction: column; align-items: stretch; }
            .genre-add-row select,
            .genre-add-row button { width: 100%; }
            /* Library add row */
            .add-row { flex-wrap: wrap; }
            .add-row button { width: 100%; }
            /* Action buttons */
            .form-actions { flex-direction: column; align-items: stretch; }
            .form-actions .btn,
            .form-actions a.btn { text-align: center; width: 100%; }
        }
        #sub-list .nowrap { white-space: nowrap; }
        #sub-list .btn { padding: 6px 12px; font-size: 12px; }
    </style>
</head>
<body>
<div class="container">
    <div class="card">
        <h1><?php echo $is_edit ? 'Edit Channel' : 'Create Channel'; ?></h1>
        <p style="color:#888;margin:0 0 24px;">
            <?php echo $is_edit ? "Editing channel: <strong>{$channel['name']}</strong>" : 'Configure a new 24/7 virtual TV channel.'; ?>
        </p>

        <!-- Basic Info -->
        <h2>Basic Info</h2>
        <div class="form-group">
            <label>Channel Name *</label>
            <input type="text" id="ch-name" value="<?php echo htmlspecialchars($channel['name'] ?? ''); ?>" placeholder="e.g. Sci-Fi All Night">
        </div>
        <div class="form-group">
            <label>Description</label>
            <input type="text" id="ch-desc" value="<?php echo htmlspecialchars($channel['description'] ?? ''); ?>" placeholder="Optional description">
        </div>
        <div class="form-group">
            <label>Channel Number</label>
            <input type="text" id="ch-num" value="<?php echo htmlspecialchars($channel['channel_number'] ?? ''); ?>" placeholder="e.g. 101.1">
            <div class="hint">Leave blank to auto-assign.</div>
        </div>
        <div class="form-group toggle-row">
            <label class="switch">
                <input type="checkbox" id="ch-enabled" <?php echo (!$is_edit || ($channel['enabled'] ?? true)) ? 'checked' : ''; ?>>
                <span class="slider"></span>
            </label>
            <label for="ch-enabled">Channel enabled</label>
        </div>

        <!-- Channel Type -->
        <h2 style="margin-top:24px;">Channel Type</h2>
        <div class="form-group">
            <label>Type</label>
            <select id="ch-type" onchange="onTypeChange()">
                <option value="video" <?php echo (!$is_edit || ($channel['channel_type'] ?? 'video') === 'video') ? 'selected' : ''; ?>>
                    Video (Movies &amp; TV Shows)
                </option>
                <option value="music" disabled <?php echo ($is_edit && ($channel['channel_type'] ?? '') === 'music') ? 'selected' : ''; ?>>
                    Music (coming soon)
                </option>
            </select>
            <div class="hint">Video channels pull from Movies and TV Shows libraries.</div>
        </div>

        <!-- Schedule Type -->
        <h2 style="margin-top:24px;">Schedule Type</h2>
        <div class="form-group">
            <label>Mode</label>
            <select id="ch-schedule-type" onchange="toggleGenreSection()">
                <option value="genre_auto" <?php echo (!$is_edit || ($channel['schedule_type'] ?? '') === 'genre_auto') ? 'selected' : ''; ?>>
                    Auto (Genre-based, 24/7 continuous)
                </option>
                <option value="manual" <?php echo ($is_edit && ($channel['schedule_type'] ?? '') === 'manual') ? 'selected' : ''; ?>>
                    Manual (schedule entries via API)
                </option>
            </select>
            <div class="hint">Auto mode generates a 7-day schedule from genre-matching items and keeps it topped up daily.</div>
        </div>

        <!-- Libraries -->
        <h2 style="margin-top:24px;">Libraries</h2>
        <div class="hint" style="margin-bottom:12px;">Add one or more Jellyfin libraries to source content from.</div>
        <ul class="lib-list" id="lib-list">
            <?php foreach (($channel['libraries'] ?? []) as $lib): ?>
            <li class="lib-item"
                data-id="<?php echo htmlspecialchars($lib['library_id']); ?>"
                data-name="<?php echo htmlspecialchars($lib['library_name']); ?>"
                data-type="<?php echo htmlspecialchars($lib['collection_type']); ?>">
                <span class="lib-name"><?php echo htmlspecialchars($lib['library_name']); ?></span>
                <span class="lib-type"><?php echo htmlspecialchars($lib['collection_type']); ?></span>
                <button onclick="removeLib(this)">✕</button>
            </li>
            <?php endforeach; ?>
        </ul>
        <div class="add-row">
            <select id="lib-picker">
                <option value="">— Select a library —</option>
                <?php foreach ($jf_libraries as $jl): ?>
                <option
                    value="<?php echo htmlspecialchars($jl['Id']); ?>"
                    data-name="<?php echo htmlspecialchars($jl['Name']); ?>"
                    data-type="<?php echo htmlspecialchars(strtolower($jl['CollectionType'] ?? 'mixed')); ?>">
                    <?php echo htmlspecialchars($jl['Name']); ?>
                    (<?php echo htmlspecialchars($jl['CollectionType'] ?? 'mixed'); ?>)
                </option>
                <?php endforeach; ?>
            </select>
            <button onclick="addLib()">+ Add Library</button>
        </div>

        <!-- Collection Sources -->
        <h2 style="margin-top:24px;">Collection Sources</h2>
        <div class="hint" style="margin-bottom:12px;">
            Optionally use JellyStream Collections as content sources alongside or instead of libraries.
            Genre filters apply to collection items using their stored metadata.
        </div>
        <ul class="lib-list" id="col-src-list">
            <?php foreach (($channel['collection_sources'] ?? []) as $cs): ?>
            <li class="lib-item"
                data-id="<?php echo intval($cs['collection_id']); ?>"
                data-name="<?php echo htmlspecialchars($cs['collection_name']); ?>">
                <span class="lib-name"><?php echo htmlspecialchars($cs['collection_name']); ?></span>
                <span class="lib-type">Collection</span>
                <button onclick="removeCollectionSource(this)">✕</button>
            </li>
            <?php endforeach; ?>
        </ul>
        <div class="add-row">
            <select id="col-src-picker">
                <option value="">— Loading collections… —</option>
            </select>
            <button onclick="addCollectionSource()">+ Add Collection</button>
        </div>

        <!-- Genre Filters -->
        <div id="genre-section">
            <h2 style="margin-top:24px;">Genre Filters</h2>
            <div class="hint" style="margin-bottom:12px;">
                Restrict content to these genres. Leave empty to include all genres from the selected libraries.
            </div>
            <ul class="genre-list" id="genre-list">
                <?php foreach (($channel['genre_filters'] ?? []) as $gf):
                    $ft = htmlspecialchars($gf['filter_type'] ?? 'include');
                    $ft_label = ($gf['filter_type'] ?? 'include') === 'exclude' ? 'Exclude' : 'Include';
                    $ft_class = ($gf['filter_type'] ?? 'include') === 'exclude' ? 'ft-exclude' : 'ft-include';
                ?>
                <li class="genre-item"
                    data-genre="<?php echo htmlspecialchars($gf['genre']); ?>"
                    data-ct="<?php echo htmlspecialchars($gf['content_type']); ?>"
                    data-filter-type="<?php echo $ft; ?>">
                    <span class="genre-ft <?php echo $ft_class; ?>"><?php echo $ft_label; ?></span>
                    <span class="genre-name"><?php echo htmlspecialchars($gf['genre']); ?></span>
                    <span class="genre-ct"><?php echo htmlspecialchars($gf['content_type']); ?></span>
                    <button onclick="removeGenre(this)">✕</button>
                </li>
                <?php endforeach; ?>
            </ul>
            <div class="genre-add-row">
                <select id="genre-select">
                    <option value="">— Add a library first —</option>
                </select>
                <select id="genre-ct" class="ct-select">
                    <option value="both">Movies + Episodes</option>
                    <option value="movie">Movies only</option>
                    <option value="episode">Episodes only</option>
                </select>
                <select id="genre-filter-type" class="ft-select">
                    <option value="include">Include</option>
                    <option value="exclude">Exclude</option>
                </select>
                <button onclick="addGenre()">+ Add Genre</button>
            </div>
            <div class="genre-loading" id="genre-loading"></div>
        </div>

        <!-- Episode Order -->
        <div id="order-section">
            <?php
            $ep_order   = $channel['episode_order'] ?? 'shuffle';
            $keep_parts = $channel['keep_parts_together'] ?? true;
            ?>
            <h2 style="margin-top:24px;">Episode Order</h2>
            <div class="form-group">
                <label>Which episode of a show comes next</label>
                <select id="ch-episode-order" onchange="onEpisodeOrderChange()">
                    <option value="shuffle"  <?php echo ($ep_order === 'shuffle')  ? 'selected' : ''; ?>>Random episodes</option>
                    <option value="selected" <?php echo ($ep_order === 'selected') ? 'selected' : ''; ?>>In order for the shows I choose, random for the rest</option>
                    <option value="in_order" <?php echo ($ep_order === 'in_order') ? 'selected' : ''; ?>>In order for every show</option>
                </select>
                <div class="hint">
                    Shows and movies are still mixed together. A show playing in order moves on one
                    episode each time it comes up, and starts over after its last one. Specials play
                    after the final season.
                </div>
            </div>
            <div class="form-group" id="ordered-series-group" <?php echo ($ep_order === 'selected') ? '' : 'hidden'; ?>>
                <label>Shows to play in order</label>
                <ul class="lib-list" id="ordered-series-list">
                    <?php foreach (($channel['ordered_series'] ?? []) as $os): ?>
                    <li class="lib-item"
                        data-key="<?php echo htmlspecialchars($os['series_key']); ?>"
                        data-name="<?php echo htmlspecialchars($os['series_name']); ?>">
                        <span class="lib-name"><?php echo htmlspecialchars($os['series_name']); ?></span>
                        <button type="button" onclick="removeOrderedSeries(this)">✕</button>
                    </li>
                    <?php endforeach; ?>
                </ul>
                <?php if ($is_edit): ?>
                <div class="add-row">
                    <select id="ordered-series-picker">
                        <option value="">— Loading shows… —</option>
                    </select>
                    <button type="button" onclick="addOrderedSeries()">+ Add Show</button>
                </div>
                <div class="hint">Lists the shows from this channel's saved libraries, collections and genres.</div>
                <?php else: ?>
                <div class="hint">Save the channel first, then come back here to choose shows.</div>
                <?php endif; ?>
            </div>
            <div class="form-group">
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="ch-keep-parts" <?php echo $keep_parts ? 'checked' : ''; ?>>
                        <span class="slider"></span>
                    </label>
                    <label for="ch-keep-parts">Play multi-part episodes back to back</label>
                </div>
                <div class="hint">
                    Keeps "Part 1" and "Part 2" together, even across seasons. Also stops episodes
                    you have more than one copy of from coming up more often.
                </div>
            </div>
            <div class="hint">Changes here apply to newly generated schedule. Save, then use Regenerate Schedule to apply them right away.</div>
        </div>

        <!-- Transcode Settings -->
        <h2 style="margin-top:24px;">Transcode Settings</h2>
        <div class="hint" style="margin-bottom:12px;">
            Everything on the channel is converted to the one format chosen here, because
            players stop when the format changes between shows. Not sure what your machine can
            handle? <a href="performance.php" style="color:#00A4DC;">Run the performance test</a>.
        </div>
        <?php
        $tc_max_height = ($channel['transcode_max_height'] ?? 0) ?: 1080;
        $tc_preset     = $channel['transcode_preset'] ?? 'veryfast';
        $tc_hwaccel    = $channel['hwaccel'] ?? 'none';
        $tc_hw_device  = $channel['hwaccel_device'] ?? '';
        $tc_decoder    = $channel['decode_hwaccel'] ?? 'none';
        if ($tc_decoder !== 'none') {
            $tc_decoder .= ':' . ($channel['decode_device'] ?? '');
        }
        $tc_audio      = $channel['output_audio'] ?? 'stereo';
        $tc_range      = $channel['output_range'] ?? 'sdr';
        $tc_hdr_only   = !empty($channel['hdr_only']);
        $tc_cpu_hdr    = !empty($channel['allow_cpu_hdr']);
        $tc_aspect     = $channel['output_aspect'] ?? '16:9';
        $tc_fps        = $channel['output_fps'] ?? '24000/1001';
        $fps_options   = [
            '24000/1001' => '23.976 fps (most movies and TV)',
            '25'         => '25 fps (PAL)',
            '30000/1001' => '29.97 fps (NTSC)',
            '60000/1001' => '59.94 fps (smoothest for mixed content, most CPU)',
        ];
        $height_options = [
            2160 => '2160p (4K)',
            1080 => '1080p',
            720  => '720p',
            576  => '576p (PAL standard definition)',
            480  => '480p (NTSC standard definition)',
        ];
        $caption_languages = ['ar' => 'Arabic', 'bg' => 'Bulgarian', 'zh' => 'Chinese', 'hr' => 'Croatian', 'cs' => 'Czech', 'da' => 'Danish', 'nl' => 'Dutch', 'en' => 'English', 'et' => 'Estonian', 'fi' => 'Finnish', 'fr' => 'French', 'de' => 'German', 'el' => 'Greek', 'he' => 'Hebrew', 'hi' => 'Hindi', 'hu' => 'Hungarian', 'is' => 'Icelandic', 'id' => 'Indonesian', 'it' => 'Italian', 'ja' => 'Japanese', 'ko' => 'Korean', 'lv' => 'Latvian', 'lt' => 'Lithuanian', 'ms' => 'Malay', 'no' => 'Norwegian', 'fa' => 'Persian', 'pl' => 'Polish', 'pt' => 'Portuguese', 'ro' => 'Romanian', 'ru' => 'Russian', 'sr' => 'Serbian', 'sk' => 'Slovak', 'sl' => 'Slovenian', 'es' => 'Spanish', 'sv' => 'Swedish', 'th' => 'Thai', 'tr' => 'Turkish', 'uk' => 'Ukrainian', 'vi' => 'Vietnamese'];
        $tc_captions = $channel['captions'] ?? 'off';
        $tc_cc_lang  = $channel['caption_language'] ?? '';
        if ($tc_cc_lang !== '' && !isset($caption_languages[$tc_cc_lang])) {
            $caption_languages[$tc_cc_lang] = $tc_cc_lang;
        }
        $preset_options = ['ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium'];
        ?>
        <div class="form-group">
            <label>Channel Resolution</label>
            <select id="ch-tc-max-height">
                <?php foreach ($height_options as $val => $label): ?>
                <option value="<?php echo $val; ?>" <?php echo (intval($tc_max_height) === $val) ? 'selected' : ''; ?>>
                    <?php echo htmlspecialchars($label); ?>
                </option>
                <?php endforeach; ?>
            </select>
            <div class="hint">
                Every show is scaled to this size. 4K takes much more work than 1080p, even for
                shows that aren't 4K.
            </div>
        </div>
        <div class="form-group">
            <label>Aspect Ratio</label>
            <select id="ch-tc-aspect">
                <option value="16:9" <?php echo ($tc_aspect === '16:9') ? 'selected' : ''; ?>>16:9 (widescreen TVs)</option>
                <option value="4:3"  <?php echo ($tc_aspect === '4:3')  ? 'selected' : ''; ?>>4:3 (CRT and older displays)</option>
            </select>
            <div class="hint">Shows with a different shape get black bars. The picture is never stretched or cropped.</div>
        </div>
        <div class="form-group">
            <label>Audio</label>
            <select id="ch-tc-audio">
                <option value="stereo" <?php echo ($tc_audio === 'stereo') ? 'selected' : ''; ?>>Stereo</option>
                <option value="5.1"    <?php echo ($tc_audio === '5.1')    ? 'selected' : ''; ?>>5.1 surround</option>
            </select>
            <div class="hint">
                Stereo mixes surround sound down to two channels. 5.1 plays stereo shows from the
                front left and right speakers.
            </div>
        </div>
        <div class="form-group">
            <label for="ch-captions">Closed Captions</label>
            <select id="ch-captions" onchange="onCaptionsChange()">
                <option value="off"    <?php echo ($tc_captions === 'off')    ? 'selected' : ''; ?>>Off</option>
                <option value="burned" <?php echo ($tc_captions === 'burned') ? 'selected' : ''; ?>>Burned in (part of the picture, works in every player)</option>
                <option value="hls"    <?php echo ($tc_captions === 'hls')    ? 'selected' : ''; ?>>Selectable (HLS with WebVTT, for VLC and IPTV players)</option>
            </select>
            <div class="hint" id="ch-captions-hint"></div>
        </div>
        <div class="form-group" id="ch-cc-lang-group" hidden>
            <label for="ch-cc-lang">Caption Language</label>
            <select id="ch-cc-lang">
                <option value="">Same as the preferred audio language</option>
                <?php foreach ($caption_languages as $code => $label): ?>
                <option value="<?php echo htmlspecialchars($code); ?>" <?php echo ($tc_cc_lang === $code) ? 'selected' : ''; ?>><?php echo htmlspecialchars($label); ?></option>
                <?php endforeach; ?>
            </select>
        </div>
        <div class="form-group">
            <label>Picture</label>
            <select id="ch-tc-range" onchange="onHwaccelChange()">
                <option value="sdr" <?php echo ($tc_range === 'sdr') ? 'selected' : ''; ?>>SDR (plays everywhere)</option>
                <option value="hdr" <?php echo ($tc_range === 'hdr') ? 'selected' : ''; ?>>HDR10 (needs HDR-capable players)</option>
            </select>
            <div class="hint" id="ch-tc-range-hint"></div>
        </div>
        <div class="form-group" id="ch-tc-cpu-hdr-group" hidden>
            <div class="toggle-row">
                <label class="switch">
                    <input type="checkbox" id="ch-tc-cpu-hdr" onchange="onHwaccelChange()" <?php echo $tc_cpu_hdr ? 'checked' : ''; ?>>
                    <span class="slider"></span>
                </label>
                <label for="ch-tc-cpu-hdr">Convert HDR on the CPU</label>
            </div>
            <div class="hint">
                For fast CPUs. Playback will stutter if yours can't keep up: check the
                "4K HDR movie" result in the performance test first.
            </div>
        </div>
        <div class="form-group" id="ch-tc-hdr-only-group" hidden>
            <div class="toggle-row">
                <label class="switch">
                    <input type="checkbox" id="ch-tc-hdr-only" <?php echo $tc_hdr_only ? 'checked' : ''; ?>>
                    <span class="slider"></span>
                </label>
                <label for="ch-tc-hdr-only">Only schedule HDR titles</label>
            </div>
            <div class="hint">When off, SDR shows are mixed in and shown at normal brightness. Regenerate the schedule after changing this.</div>
        </div>
        <div class="form-group">
            <label>Output Frame Rate</label>
            <select id="ch-tc-fps">
                <?php foreach ($fps_options as $val => $label): ?>
                <option value="<?php echo htmlspecialchars($val); ?>" <?php echo ((string)$tc_fps === (string)$val) ? 'selected' : ''; ?>>
                    <?php echo htmlspecialchars($label); ?>
                </option>
                <?php endforeach; ?>
            </select>
        </div>
        <div class="form-group">
            <label>Encode Preset</label>
            <select id="ch-tc-preset">
                <?php foreach ($preset_options as $p): ?>
                <option value="<?php echo $p; ?>" <?php echo ($tc_preset === $p) ? 'selected' : ''; ?>><?php echo ucfirst($p); ?></option>
                <?php endforeach; ?>
            </select>
            <div class="hint">
                Faster presets use less CPU per stream at a small quality cost. Ignored
                when Hardware Acceleration is set to VAAPI (no equivalent concept there).
            </div>
        </div>
        <div class="form-group">
            <label>Hardware Acceleration</label>
            <select id="ch-tc-hwaccel" onchange="onHwaccelChange()">
                <option value="none"  <?php echo ($tc_hwaccel === 'none')  ? 'selected' : ''; ?>>None (software / libx264)</option>
                <option value="vaapi" <?php echo ($tc_hwaccel === 'vaapi') ? 'selected' : ''; ?>>VAAPI (Intel / AMD GPUs)</option>
                <option value="qsv"   <?php echo ($tc_hwaccel === 'qsv')   ? 'selected' : ''; ?>>Intel Quick Sync (QSV)</option>
                <option value="nvenc" <?php echo ($tc_hwaccel === 'nvenc') ? 'selected' : ''; ?>>NVIDIA NVENC</option>
            </select>
            <div class="hint">
                Offloads encoding and HDR conversion to a GPU, freeing up CPU for other streams.
                VAAPI is the recommended starting point for Intel and AMD GPUs on Linux.
                If a hardware encode fails to start, this stream automatically retries
                once in software rather than skipping the content.
            </div>
        </div>
        <div class="form-group" id="ch-tc-device-group" <?php echo ($tc_hwaccel === 'none') ? 'hidden' : ''; ?>>
            <label>Encode On</label>
            <select id="ch-tc-hw-device" data-saved="<?php echo htmlspecialchars($tc_hw_device); ?>"></select>
            <div class="hint">The GPU that encodes this channel and converts HDR.</div>
        </div>
        <div class="form-group">
            <label>Decode Video On</label>
            <select id="ch-tc-decoder" onchange="onDecoderChange()" data-saved="<?php echo htmlspecialchars($tc_decoder); ?>"></select>
            <div class="hint">
                What reads the source files. It can be a different GPU from the one that encodes. Some GPUs damage the picture without reporting an error, so
                check yours in the <a href="performance.php" style="color:#00A4DC;">performance test</a> first.
                Formats the GPU doesn't support are decoded on the CPU.
            </div>
        </div>
        <div class="form-group" id="ch-tc-decode-4k-group" hidden>
            <div class="toggle-row">
                <label class="switch">
                    <input type="checkbox" id="ch-tc-decode-4k" <?php echo ($channel['decode_4k_only'] ?? true) ? 'checked' : ''; ?>>
                    <span class="slider"></span>
                </label>
                <label for="ch-tc-decode-4k">Only for 4K and larger files</label>
            </div>
            <div class="hint">
                Smaller files are often faster on the CPU. The performance test shows which is better here.
            </div>
        </div>

        <!-- On-Screen Graphic ("bug") -->
        <h2 style="margin-top:24px;">On-Screen Graphic</h2>
        <div class="hint" style="margin-bottom:12px;">
            Overlay a logo/watermark image on this channel's stream (like a TV station bug).
            Pick a corner, how often it appears, and for how long.
        </div>
        <?php
        $bug_enabled  = !empty($channel['bug_enabled']);
        $bug_position = $channel['bug_position'] ?? 'bottom-right';
        $bug_interval = $channel['bug_interval_seconds'] ?? 0;
        $bug_duration = $channel['bug_duration_seconds'] ?? 10;
        $bug_scale    = $channel['bug_scale_percent'] ?? 12;
        $bug_max_height = $channel['bug_max_height_percent'] ?? 30;
        $bug_opacity    = $channel['bug_opacity_percent'] ?? 100;
        $has_bug_image = $is_edit && !empty($channel['bug_image_path']);
        $bug_image_url = $has_bug_image
            ? getClientApiBaseUrl() . "/channels/{$channel_id}/bug-image?t=" . time()
            : '';
        $bug_position_options = [
            'top-left'     => 'Top Left',
            'top-right'    => 'Top Right',
            'bottom-left'  => 'Bottom Left',
            'bottom-right' => 'Bottom Right',
            'center'       => 'Center',
        ];
        ?>
        <div class="toggle-row">
            <label class="switch">
                <input type="checkbox" id="ch-bug-enabled" <?php echo $bug_enabled ? 'checked' : ''; ?>>
                <span class="slider"></span>
            </label>
            <label for="ch-bug-enabled">Show on-screen graphic</label>
        </div>

        <?php if ($is_edit): ?>
        <div class="form-group">
            <label>Image</label>
            <div style="display:flex;align-items:center;gap:14px;">
                <img id="bug-image-preview"
                     src="<?php echo htmlspecialchars($bug_image_url); ?>"
                     style="<?php echo $has_bug_image ? '' : 'display:none;'; ?>max-height:60px;max-width:160px;background:#1a1a1a;border:1px solid #333;border-radius:4px;padding:4px;">
                <span id="bug-image-none" style="<?php echo $has_bug_image ? 'display:none;' : ''; ?>color:#888;font-size:13px;">No image uploaded</span>
                <input type="file" id="bug-image-file" accept=".png,.jpg,.jpeg,.gif,.webp,.bmp" style="display:none;" onchange="uploadBugImage()">
                <button class="btn btn-secondary" type="button" onclick="document.getElementById('bug-image-file').click();">Upload Image</button>
                <button class="btn" type="button" id="bug-image-remove-btn"
                        style="<?php echo $has_bug_image ? '' : 'display:none;'; ?>background:#c0392b;color:#fff;"
                        onclick="removeBugImage()">Remove</button>
            </div>
            <div class="hint">PNG, JPG, GIF, WEBP, or BMP — 5MB max. Transparent PNG recommended.</div>
            <div id="bug-image-status" style="font-size:13px;margin-top:4px;"></div>
        </div>
        <?php else: ?>
        <div class="hint" style="margin-bottom:12px;">Save the channel first, then come back here to upload an image.</div>
        <?php endif; ?>

        <div class="form-group">
            <label>Position</label>
            <select id="ch-bug-position">
                <?php foreach ($bug_position_options as $val => $label): ?>
                <option value="<?php echo $val; ?>" <?php echo ($bug_position === $val) ? 'selected' : ''; ?>><?php echo $label; ?></option>
                <?php endforeach; ?>
            </select>
        </div>
        <div class="form-group">
            <label>Size (% of video width)</label>
            <input type="number" id="ch-bug-scale" value="<?php echo intval($bug_scale); ?>" min="2" max="50">
        </div>
        <div class="form-group">
            <label>Max Height (% of video height)</label>
            <input type="number" id="ch-bug-max-height" value="<?php echo intval($bug_max_height); ?>" min="1" max="100">
            <div class="hint">
                Caps the graphic's height independently of its width — useful for a tall/narrow
                image so it can't grow unreasonably large just because its width fits. Whichever
                limit (width % or this) is more restrictive wins; the image's own proportions are
                always kept.
            </div>
        </div>
        <div class="form-group">
            <label>Opacity (%)</label>
            <input type="number" id="ch-bug-opacity" value="<?php echo intval($bug_opacity); ?>" min="1" max="100">
            <div class="hint">100 = fully opaque. Lower values make the graphic more transparent.</div>
        </div>
        <div class="form-group">
            <label>Appears Every (seconds)</label>
            <input type="number" id="ch-bug-interval" value="<?php echo intval($bug_interval); ?>" min="0" onchange="onBugIntervalChange()">
            <div class="hint">0 = always visible. Otherwise the graphic flashes on periodically.</div>
        </div>
        <div class="form-group" id="ch-bug-duration-group" <?php echo (intval($bug_interval) === 0) ? 'hidden' : ''; ?>>
            <label>Stays Visible For (seconds)</label>
            <input type="number" id="ch-bug-duration" value="<?php echo intval($bug_duration); ?>" min="1">
        </div>

        <!-- Channel Logo (guide/tuner icon — separate from the on-screen graphic above) -->
        <h2 style="margin-top:24px;">Channel Logo</h2>
        <div class="hint" style="margin-bottom:12px;">
            Shown in the Jellyfin/IPTV guide (channel icon), not on the video itself.
        </div>
        <?php
        $logo_use_bug = !empty($channel['logo_use_bug_image']);
        $has_logo_image = $is_edit && !empty($channel['logo_image_path']);
        // The resolving endpoint always serves whichever image is actually in effect
        // (the bug image when the toggle is on, the dedicated upload otherwise) — one
        // preview element, no need to branch the URL in PHP.
        $effective_logo_url = $is_edit
            ? getClientApiBaseUrl() . "/channels/{$channel_id}/logo-image?t=" . time()
            : '';
        $has_effective_logo = $is_edit && ($logo_use_bug ? $has_bug_image : $has_logo_image);
        ?>
        <div class="toggle-row">
            <label class="switch">
                <input type="checkbox" id="ch-logo-use-bug" <?php echo $logo_use_bug ? 'checked' : ''; ?> onchange="onLogoUseBugChange()">
                <span class="slider"></span>
            </label>
            <label for="ch-logo-use-bug">Use the on-screen graphic image as the channel logo too</label>
        </div>

        <?php if ($is_edit): ?>
        <div class="form-group">
            <label>Effective Logo</label>
            <div style="display:flex;align-items:center;gap:14px;">
                <img id="logo-image-preview"
                     src="<?php echo htmlspecialchars($effective_logo_url); ?>"
                     style="<?php echo $has_effective_logo ? '' : 'display:none;'; ?>max-height:60px;max-width:160px;background:#1a1a1a;border:1px solid #333;border-radius:4px;padding:4px;">
                <span id="logo-image-none" style="<?php echo $has_effective_logo ? 'display:none;' : ''; ?>color:#888;font-size:13px;">No logo set</span>
            </div>
        </div>
        <div class="form-group" id="ch-logo-upload-group">
            <label>Dedicated Logo Upload</label>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <input type="file" id="logo-image-file" accept=".png,.jpg,.jpeg,.gif,.webp,.bmp" style="display:none;" onchange="uploadLogoImage()">
                <button class="btn btn-secondary" type="button" onclick="document.getElementById('logo-image-file').click();">Upload Image</button>
                <button class="btn" type="button" id="logo-image-remove-btn"
                        style="<?php echo $has_logo_image ? '' : 'display:none;'; ?>background:#c0392b;color:#fff;"
                        onclick="removeLogoImage()">Remove</button>
            </div>
            <div class="hint" id="ch-logo-upload-hint">
                PNG, JPG, GIF, WEBP, or BMP — 5MB max.
                <span id="ch-logo-upload-disabled-note" <?php echo $logo_use_bug ? '' : 'hidden'; ?>>
                    Saved here but not shown above while "use on-screen graphic" is checked.
                </span>
            </div>
            <div id="logo-image-status" style="font-size:13px;margin-top:4px;"></div>
        </div>
        <?php else: ?>
        <div class="hint" style="margin-bottom:12px;">Save the channel first, then come back here to upload a logo.</div>
        <?php endif; ?>

        <?php if ($is_edit): ?>
        <!-- Schedule actions -->
        <div style="margin-top:24px;border-top:1px solid #333;padding-top:16px;">
            <h2>Schedule</h2>
            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
                <button class="btn btn-secondary" onclick="regenerateSchedule()" id="regen-btn">
                    ↺ Regenerate Schedule (7 days)
                </button>
                <?php if (($channel['episode_order'] ?? 'shuffle') !== 'shuffle'): ?>
                <button class="btn btn-secondary" onclick="regenerateSchedule(true)">
                    ⏮ Regenerate and restart shows from the beginning
                </button>
                <?php endif; ?>
                <span id="regen-status" style="font-size:13px;color:#888;"></span>
            </div>
            <div class="hint" style="margin-top:8px;">
                Clears and rebuilds the schedule from scratch using the current library and genre settings.
                Run this after changing libraries, genre filters or episode order. Shows playing in
                order carry on after the last episode that finished airing.
            </div>
        </div>
        <?php endif; ?>

        <!-- Actions -->
        <div class="form-actions">
            <a href="channels.php" class="btn btn-secondary">Cancel</a>
            <?php if ($is_edit): ?>
            <button class="btn" style="background:#c0392b;color:#fff;" onclick="deleteChannel()">Delete Channel</button>
            <?php endif; ?>
            <button class="btn btn-primary" onclick="saveChannel()">
                <?php echo $is_edit ? 'Save Changes' : 'Create Channel'; ?>
            </button>
        </div>
        <div id="status-msg"></div>
    </div>

<?php if ($is_edit): ?>
    <!-- Sub-channels (script: static/js/sub_channels.js) -->
    <div class="card" id="sub-channels">
        <h2>Sub-Channels</h2>
        <div class="hint" style="margin-bottom:12px;">
            Other versions of this channel, such as a low-bitrate one for phones. They play the same
            schedule. Each version being watched is encoded separately, so it counts as another stream.
        </div>
        <div class="table-scroll" id="sub-list"></div>
        <button class="btn btn-secondary" id="sub-add" type="button" onclick="editSub()" style="margin-top:12px;">+ Add Sub-Channel</button>
        <div id="sub-form" hidden style="margin-top:16px;border-top:1px solid #333;padding-top:16px;">
            <h2 id="sub-form-title"></h2>
            <div class="form-group">
                <label for="sub-name">Name</label>
                <input type="text" id="sub-name" maxlength="100">
                <div class="hint">Shown after the channel's name, like "Movies (Mobile)".</div>
            </div>
            <div class="form-group">
                <label for="sub-number">Number</label>
                <input type="text" id="sub-number" maxlength="10" placeholder="Automatic" oninput="showSubNumber()">
                <div class="hint">Leave empty to follow the channel's number: 101 gives 101.1.</div>
                <div class="hint" id="sub-number-hint" style="color:#ffd54f;" hidden>
                    This will be <span id="sub-number-auto"></span>, which some players sort oddly.
                    <a href="renumber.php" style="color:#00A4DC;">Renumber your channels</a> to whole numbers first for a tidier one.
                </div>
            </div>
            <div class="form-group">
                <div class="toggle-row">
                    <label class="switch"><input type="checkbox" id="sub-enabled"><span class="slider"></span></label>
                    <label for="sub-enabled">Enabled</label>
                </div>
                <div class="toggle-row">
                    <label class="switch"><input type="checkbox" id="sub-guide"><span class="slider"></span></label>
                    <label for="sub-guide">Show as its own channel</label>
                </div>
                <div class="hint">When off, it's left out of the playlist and guide. For setups where a media server plugin picks the version.</div>
            </div>
            <div class="form-group">
                <label for="sub-height">Resolution</label>
                <select id="sub-height"></select>
            </div>
            <div class="form-group">
                <label for="sub-bitrate">Maximum Bitrate (Mb/s)</label>
                <input type="number" id="sub-bitrate" min="0.3" max="100" step="0.1" oninput="showSubLimit()">
                <div class="hint" id="sub-bitrate-hint"></div>
            </div>
            <div class="form-group">
                <div class="toggle-row">
                    <label class="switch"><input type="checkbox" id="sub-follow" onchange="showSubLimit()"><span class="slider"></span></label>
                    <label for="sub-follow">Follow Jellyfin's remote limit</label>
                </div>
                <div class="hint">
                    Also stays under the bitrate limit for remote viewers set in Jellyfin. The quality chosen
                    inside each app isn't included, because Jellyfin doesn't share it.
                </div>
                <div class="hint" id="sub-limit-hint" style="color:#ffd54f;"></div>
            </div>
            <div class="form-group" id="sub-user-group" hidden>
                <label for="sub-user">Whose Limit</label>
                <select id="sub-user" onchange="showSubLimit()"></select>
            </div>
            <div class="form-group">
                <label for="sub-audio">Audio</label>
                <select id="sub-audio"></select>
            </div>
            <div class="form-group">
                <label for="sub-captions">Closed Captions</label>
                <select id="sub-captions" onchange="showSubCaptions()"></select>
                <div class="hint" id="sub-captions-hint"></div>
            </div>
            <div class="form-group" id="sub-cc-lang-group">
                <label for="sub-cc-lang">Caption Language</label>
                <select id="sub-cc-lang"></select>
            </div>
            <div class="form-group">
                <label for="sub-range">Picture</label>
                <select id="sub-range"></select>
                <div class="hint">SDR is the safest choice for phones and browsers.</div>
            </div>
            <div class="form-group">
                <label for="sub-encoder">Encode On</label>
                <select id="sub-encoder"></select>
            </div>
            <div class="form-group">
                <label for="sub-decoder">Decode Video On</label>
                <select id="sub-decoder"></select>
            </div>
            <div class="form-group">
                <label for="sub-preset">Encode Preset</label>
                <select id="sub-preset"></select>
                <div class="hint">Not used by VAAPI.</div>
            </div>
            <div class="form-actions">
                <button class="btn btn-secondary" type="button" onclick="closeSub()">Cancel</button>
                <button class="btn btn-primary" type="button" onclick="saveSub()">Save Sub-Channel</button>
            </div>
        </div>
        <div id="sub-status" style="font-size:13px;margin-top:10px;"></div>
    </div>

    <!-- Jellyfin Live TV Registration -->
    <div class="card" id="livetv-card">
        <h2>Jellyfin Live TV Registration</h2>

        <?php
        $registered = !empty($channel['tuner_host_id']) || !empty($channel['listing_provider_id']);
        ?>

        <div id="livetv-status" style="margin-bottom:16px;">
            <?php if ($registered): ?>
                <div style="background:#1b5e20;color:#a5d6a7;padding:10px 14px;border-radius:6px;font-size:13px;">
                    ✅ Registered with Jellyfin Live TV<br>
                    <small style="opacity:.8;">
                        Tuner ID: <?php echo htmlspecialchars($channel['tuner_host_id'] ?? '—'); ?> &nbsp;|&nbsp;
                        EPG ID: <?php echo htmlspecialchars($channel['listing_provider_id'] ?? '—'); ?>
                    </small>
                </div>
            <?php else: ?>
                <div style="background:#2a2a2a;color:#888;padding:10px 14px;border-radius:6px;font-size:13px;">
                    Not registered — fill in the form below to add this channel to Jellyfin Live TV.
                </div>
            <?php endif; ?>
        </div>

        <?php if (!$registered): ?>
        <!-- Registration form (only shown when not yet registered) -->
        <div id="reg-form">
            <?php if ($public_url_is_local): ?>
            <div style="background:#7f2700;color:#ffccbc;padding:10px 14px;border-radius:6px;font-size:13px;margin-bottom:14px;">
                ⚠️ The pre-filled URL uses <strong>localhost</strong>. Jellyfin cannot reach JellyStream via
                <code>localhost</code> — it will try to connect to its own machine. Enter the network IP of
                this JellyStream server (e.g. <code>http://10.12.1.134:8000</code>).<br>
                <small style="opacity:.8;">
                    Set <code>JELLYSTREAM_PUBLIC_URL=http://&lt;your-ip&gt;:8000</code> in your <code>.env</code>
                    to avoid seeing this warning.
                </small>
            </div>
            <?php endif; ?>
            <div class="form-group">
                <label>JellyStream Public URL <span style="color:#c0392b;">*</span></label>
                <input type="text" id="reg-public-url"
                    placeholder="http://192.168.1.100:8000"
                    value="<?php echo htmlspecialchars($public_url_default); ?>">
                <div class="hint">
                    The URL Jellyfin uses to reach JellyStream. Must be the machine's network IP,
                    not localhost. Registers a single global tuner — all channels are included automatically.
                </div>
            </div>

            <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;">
                <div class="form-group">
                    <label>Tuner Count</label>
                    <input type="number" id="reg-tuner-count" value="1" min="0" max="32">
                    <div class="hint">Max simultaneous streams. 0 = unlimited.</div>
                </div>
                <div class="form-group">
                    <label>Fallback Max Bitrate (bps)</label>
                    <input type="number" id="reg-max-bitrate" value="0" min="0">
                    <div class="hint">0 = no limit.</div>
                </div>
            </div>

            <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:16px;margin-bottom:16px;">
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="reg-hw-transcode">
                        <span class="slider"></span>
                    </label>
                    <label for="reg-hw-transcode" style="font-size:13px;">HW Transcoding</label>
                </div>
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="reg-fmp4" >
                        <span class="slider"></span>
                    </label>
                    <label for="reg-fmp4" style="font-size:13px;">fMP4 Container</label>
                </div>
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="reg-stream-loop" checked>
                        <span class="slider"></span>
                    </label>
                    <label for="reg-stream-loop" style="font-size:13px;">Stream Looping</label>
                </div>
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="reg-stream-sharing" checked>
                        <span class="slider"></span>
                    </label>
                    <label for="reg-stream-sharing" style="font-size:13px;">Stream Sharing</label>
                </div>
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="reg-ignore-dts">
                        <span class="slider"></span>
                    </label>
                    <label for="reg-ignore-dts" style="font-size:13px;">Ignore DTS</label>
                </div>
                <div class="toggle-row">
                    <label class="switch">
                        <input type="checkbox" id="reg-native-framerate">
                        <span class="slider"></span>
                    </label>
                    <label for="reg-native-framerate" style="font-size:13px;">Native Framerate</label>
                </div>
            </div>

            <button class="btn btn-primary" onclick="registerLiveTV()">Register with Jellyfin Live TV</button>
        </div>
        <?php else: ?>
        <!-- Unregister option when already registered -->
        <button class="btn btn-danger" onclick="unregisterLiveTV()" style="background:#c0392b;border:none;color:#fff;padding:10px 20px;border-radius:4px;cursor:pointer;">
            Unregister from Jellyfin Live TV
        </button>
        <?php endif; ?>

        <div id="livetv-msg" style="margin-top:14px;display:none;padding:10px 14px;border-radius:6px;font-size:13px;"></div>
    </div>
<?php endif; ?>

</div>

<script>
const IS_EDIT    = <?php echo $is_edit ? 'true' : 'false'; ?>;
const CHANNEL_ID = <?php echo $channel_id ?? 'null'; ?>;
const API_BASE   = '<?php echo getClientApiBaseUrl(); ?>';

// ── Channel type ──────────────────────────────────────────────────────────────
// CollectionTypes valid for Video channels
const VIDEO_TYPES = new Set(['movies', 'tvshows']);

function onTypeChange() {
    filterLibraryPicker();
}

// ── Episode order ───────────────────────────────────────────────────────────────
let channelSeriesLoaded = false;

function onEpisodeOrderChange() {
    const selected = document.getElementById('ch-episode-order').value === 'selected';
    document.getElementById('ordered-series-group').hidden = !selected;
    if (selected) loadChannelSeries();
}

async function loadChannelSeries() {
    const picker = document.getElementById('ordered-series-picker');
    if (!picker || channelSeriesLoaded) return;
    channelSeriesLoaded = true;
    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/series`);
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || resp.status);
        picker.innerHTML = '<option value="">— Select a show —</option>';
        data.series.forEach(s => {
            const opt = document.createElement('option');
            opt.value = s.series_key;
            opt.dataset.name = s.series_name;
            opt.textContent = `${s.series_name}${s.year ? ` (${s.year})` : ''} — ${s.episode_count} episodes`;
            picker.appendChild(opt);
        });
    } catch (e) {
        channelSeriesLoaded = false;  // allow another try
        picker.innerHTML = '<option value="">— Could not load shows —</option>';
    }
}

function addOrderedSeries() {
    const picker = document.getElementById('ordered-series-picker');
    const opt = picker.options[picker.selectedIndex];
    if (!opt || !opt.value) return;
    if (getOrderedSeries().some(s => s.series_key === opt.value)) return;

    const li = document.createElement('li');
    li.className = 'lib-item';
    li.dataset.key  = opt.value;
    li.dataset.name = opt.dataset.name;
    li.innerHTML = `<span class="lib-name">${esc(opt.dataset.name)}</span>
        <button type="button" onclick="removeOrderedSeries(this)">✕</button>`;
    document.getElementById('ordered-series-list').appendChild(li);
    picker.value = '';
}

function removeOrderedSeries(btn) {
    btn.closest('li').remove();
}

function getOrderedSeries() {
    return [...document.querySelectorAll('#ordered-series-list li')].map(li => ({
        series_key:  li.dataset.key,
        series_name: li.dataset.name,
    }));
}

// ── Transcode settings ──────────────────────────────────────────────────────────
let hardware = { encoders: [], decoders: [] };

async function loadHardware() {
    fillDeviceLists();      // saved values, in case the lookup fails
    try {
        const resp = await fetch(`${API_BASE}/system/hardware`);
        if (resp.ok) hardware = await resp.json();
    } catch (e) { /* keep the saved values */ }
    fillDeviceLists();
}

// Fill a select, keeping its saved choice even if that hardware isn't there now.
function fillSelect(el, options) {
    const saved = el.options.length ? el.value : el.dataset.saved;
    if (!options.some(o => o.value === saved)) options.push({ value: saved, label: saved + (hardware.encoders.length ? ' (not found)' : '') });
    el.replaceChildren(...options.map(o => new Option(o.label, o.value, false, o.value === saved)));
}

function fillDeviceLists() {
    const card = d => ({ value: d.device, label: `${d.label.split(' — ')[0]} (${d.device})${d.problem ? ' — not usable, see performance test' : ''}` });
    const type = document.getElementById('ch-tc-hwaccel').value;
    const enc  = document.getElementById('ch-tc-hw-device');
    const cards = hardware.encoders.filter(e => e.device && e.hwaccel === type).map(card);
    // A card belongs to one acceleration type: forget it when the type changes.
    if (enc.options.length && enc.dataset.type !== type) enc.replaceChildren(new Option('', ''));
    enc.dataset.type = type;
    fillSelect(enc, [{ value: '', label: 'Automatic (first GPU)' }, ...cards]);
    fillSelect(document.getElementById('ch-tc-decoder'), [
        { value: 'none', label: 'CPU (safest)' },
        ...hardware.decoders.filter(d => d.device).map(d => ({ ...card(d), value: d.id })),
    ]);
    onDecoderChange();
}

function onDecoderChange() {
    document.getElementById('ch-tc-decode-4k-group').hidden = document.getElementById('ch-tc-decoder').value === 'none';
}

function onHwaccelChange() {
    fillDeviceLists();
    const gpu = document.getElementById('ch-tc-hwaccel').value !== 'none';
    const hdr = document.getElementById('ch-tc-range').value === 'hdr';
    document.getElementById('ch-tc-device-group').hidden = !gpu;
    const cpuHdr = document.getElementById('ch-tc-cpu-hdr').checked;
    document.getElementById('ch-tc-hdr-only-group').hidden = !hdr;
    document.getElementById('ch-tc-cpu-hdr-group').hidden = gpu;
    document.getElementById('ch-tc-range-hint').textContent =
        hdr && !gpu && !cpuHdr ? 'Choose a GPU under Hardware Acceleration below, or turn on Convert HDR on the CPU.'
        : hdr       ? 'Streams as 10-bit HEVC. Players without HEVC support will not play this channel.'
        : gpu       ? 'HDR movies are converted to SDR on the GPU.'
        : cpuHdr    ? 'HDR movies are converted to SDR on the CPU.'
        :             'HDR movies are left out of the schedule. To include them, use a GPU or convert them on the CPU.';
}

// ── Closed captions ─────────────────────────────────────────────────────────────
function captionsHint(mode) {
    return {
        burned: 'Viewers can\'t turn these off. To offer both, burn them in on a sub-channel only.',
        hls: 'Lists the channel with an HLS address (.m3u8), so refresh the guide in Jellyfin after switching to or from this. Players that can\'t show WebVTT captions, such as Jellyfin\'s own, play it without them. Subtitles stored as images (Blu-ray, DVD) aren\'t included, and playback runs a few seconds later.',
    }[mode] || '';
}

function onCaptionsChange() {
    const mode = document.getElementById('ch-captions').value;
    document.getElementById('ch-cc-lang-group').hidden = mode === 'off';
    document.getElementById('ch-captions-hint').textContent = captionsHint(mode)
        + (mode === 'off' ? '' : ' Programs without subtitles in this language play without captions.');
}

// ── On-screen graphic ("bug") ────────────────────────────────────────────────────
function onBugIntervalChange() {
    const interval = parseInt(document.getElementById('ch-bug-interval').value, 10) || 0;
    document.getElementById('ch-bug-duration-group').hidden = (interval === 0);
}

async function uploadBugImage() {
    const input = document.getElementById('bug-image-file');
    const file  = input.files[0];
    if (!file) return;

    const statusEl = document.getElementById('bug-image-status');
    statusEl.textContent = 'Uploading…';
    statusEl.style.color = '#888';

    const formData = new FormData();
    formData.append('file', file);

    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/bug-image`, {
            method: 'POST',
            body: formData,
        });
        const data = await resp.json();
        if (resp.ok) {
            const preview = document.getElementById('bug-image-preview');
            preview.src = `${API_BASE}/channels/${CHANNEL_ID}/bug-image?t=${Date.now()}`;
            preview.style.display = '';
            document.getElementById('bug-image-none').style.display = 'none';
            document.getElementById('bug-image-remove-btn').style.display = '';
            statusEl.textContent = 'Image uploaded.';
            statusEl.style.color = '#81c784';
        } else {
            statusEl.textContent = data.detail || 'Upload failed.';
            statusEl.style.color = '#e57373';
        }
    } catch (e) {
        statusEl.textContent = 'Network error: ' + e.message;
        statusEl.style.color = '#e57373';
    }
    input.value = '';
}

async function removeBugImage() {
    if (!confirm('Remove the on-screen graphic image?')) return;
    const statusEl = document.getElementById('bug-image-status');
    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/bug-image`, { method: 'DELETE' });
        const data = await resp.json();
        if (resp.ok) {
            document.getElementById('bug-image-preview').style.display = 'none';
            document.getElementById('bug-image-none').style.display = '';
            document.getElementById('bug-image-remove-btn').style.display = 'none';
            statusEl.textContent = 'Image removed.';
            statusEl.style.color = '#81c784';
        } else {
            statusEl.textContent = data.detail || 'Remove failed.';
            statusEl.style.color = '#e57373';
        }
    } catch (e) {
        statusEl.textContent = 'Network error: ' + e.message;
        statusEl.style.color = '#e57373';
    }
}

// ── Channel logo ──────────────────────────────────────────────────────────────
function onLogoUseBugChange() {
    const useBug = document.getElementById('ch-logo-use-bug').checked;
    document.getElementById('ch-logo-upload-disabled-note').hidden = !useBug;
    // The "Effective Logo" preview above reflects what's saved in the
    // database, not this unsaved checkbox — it updates after Save Changes
    // reloads the page, same as the rest of this form.
}

async function uploadLogoImage() {
    const input = document.getElementById('logo-image-file');
    const file  = input.files[0];
    if (!file) return;

    const statusEl = document.getElementById('logo-image-status');
    statusEl.textContent = 'Uploading…';
    statusEl.style.color = '#888';

    const formData = new FormData();
    formData.append('file', file);

    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/logo-image`, {
            method: 'POST',
            body: formData,
        });
        const data = await resp.json();
        if (resp.ok) {
            document.getElementById('logo-image-remove-btn').style.display = '';
            if (!document.getElementById('ch-logo-use-bug').checked) {
                const preview = document.getElementById('logo-image-preview');
                preview.src = `${API_BASE}/channels/${CHANNEL_ID}/logo-image?t=${Date.now()}`;
                preview.style.display = '';
                document.getElementById('logo-image-none').style.display = 'none';
            }
            statusEl.textContent = 'Image uploaded.';
            statusEl.style.color = '#81c784';
        } else {
            statusEl.textContent = data.detail || 'Upload failed.';
            statusEl.style.color = '#e57373';
        }
    } catch (e) {
        statusEl.textContent = 'Network error: ' + e.message;
        statusEl.style.color = '#e57373';
    }
    input.value = '';
}

async function removeLogoImage() {
    if (!confirm('Remove the dedicated channel logo image?')) return;
    const statusEl = document.getElementById('logo-image-status');
    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/logo-image`, { method: 'DELETE' });
        const data = await resp.json();
        if (resp.ok) {
            document.getElementById('logo-image-remove-btn').style.display = 'none';
            if (!document.getElementById('ch-logo-use-bug').checked) {
                document.getElementById('logo-image-preview').style.display = 'none';
                document.getElementById('logo-image-none').style.display = '';
            }
            statusEl.textContent = 'Image removed.';
            statusEl.style.color = '#81c784';
        } else {
            statusEl.textContent = data.detail || 'Remove failed.';
            statusEl.style.color = '#e57373';
        }
    } catch (e) {
        statusEl.textContent = 'Network error: ' + e.message;
        statusEl.style.color = '#e57373';
    }
}

function filterLibraryPicker() {
    const type = document.getElementById('ch-type').value;
    const picker = document.getElementById('lib-picker');
    for (const opt of picker.options) {
        if (!opt.value) continue; // keep placeholder
        const ct = opt.dataset.type || '';
        if (type === 'video') {
            opt.hidden = !VIDEO_TYPES.has(ct);
        } else {
            opt.hidden = false;
        }
    }
    // Reset selection if current is now hidden
    const sel = picker.options[picker.selectedIndex];
    if (sel && sel.hidden) picker.selectedIndex = 0;
}

// ── Genre dropdown pool ────────────────────────────────────────────────────────
// Maps library_id → Set of genre strings fetched from the API
const genrePool = {};

async function fetchLibraryGenres(libraryId) {
    const loading = document.getElementById('genre-loading');
    loading.textContent = 'Loading genres…';
    try {
        const resp = await fetch(`${API_BASE}/jellyfin/genres/${encodeURIComponent(libraryId)}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        genrePool[libraryId] = new Set(data.genres || []);
        loading.textContent = '';
    } catch (e) {
        loading.textContent = `Could not load genres: ${e.message}`;
        genrePool[libraryId] = new Set();
    }
    refreshGenreDropdown();
}

function refreshGenreDropdown() {
    // Merge all genres from all libraries in the pool
    const all = new Set();
    for (const genres of Object.values(genrePool)) {
        for (const g of genres) all.add(g);
    }
    const sorted = [...all].sort((a, b) => a.localeCompare(b));

    // Collect already-added genres so we can mark them
    const added = new Set(
        [...document.querySelectorAll('#genre-list li')].map(li => li.dataset.genre)
    );

    const sel = document.getElementById('genre-select');
    const prev = sel.value;
    sel.innerHTML = '';

    if (sorted.length === 0) {
        const ph = document.createElement('option');
        ph.value = '';
        ph.textContent = Object.keys(genrePool).length === 0
            ? '— Add a library first —'
            : '— No genres found —';
        sel.appendChild(ph);
    } else {
        const ph = document.createElement('option');
        ph.value = '';
        ph.textContent = '— Select a genre —';
        sel.appendChild(ph);

        for (const g of sorted) {
            const opt = document.createElement('option');
            opt.value = g;
            opt.textContent = added.has(g) ? `${g} ✓` : g;
            if (added.has(g)) opt.style.color = '#888';
            sel.appendChild(opt);
        }
        // Restore previous selection if still valid
        if (prev && sorted.includes(prev)) sel.value = prev;
    }
}

function toggleGenreSection() {
    const mode = document.getElementById('ch-schedule-type').value;
    document.getElementById('genre-section').style.display = mode === 'genre_auto' ? 'block' : 'none';
    document.getElementById('order-section').style.display = mode === 'genre_auto' ? 'block' : 'none';
}
toggleGenreSection();

// ── Library helpers ───────────────────────────────────────────────────────────
async function addLib() {
    const picker = document.getElementById('lib-picker');
    const opt    = picker.options[picker.selectedIndex];
    if (!opt.value) return;

    const id   = opt.value;
    const name = opt.dataset.name;
    const type = opt.dataset.type;

    // Prevent duplicates
    const existing = document.querySelectorAll('#lib-list li');
    for (const li of existing) {
        if (li.dataset.id === id) { alert('Library already added.'); return; }
    }

    const li = document.createElement('li');
    li.className = 'lib-item';
    li.dataset.id   = id;
    li.dataset.name = name;
    li.dataset.type = type;
    li.innerHTML = `<span class="lib-name">${esc(name)}</span><span class="lib-type">${esc(type)}</span><button onclick="removeLib(this)">✕</button>`;
    document.getElementById('lib-list').appendChild(li);
    picker.selectedIndex = 0;

    // Fetch genres for this library and add to the pool
    await fetchLibraryGenres(id);
}

function removeLib(btn) {
    const li = btn.closest('li');
    const id = li.dataset.id;
    li.remove();

    // Remove this library's genres from the pool and refresh dropdown
    delete genrePool[id];
    refreshGenreDropdown();
}

function getLibraries() {
    return [...document.querySelectorAll('#lib-list li')].map(li => ({
        library_id:      li.dataset.id,
        library_name:    li.dataset.name,
        collection_type: li.dataset.type,
    }));
}

// ── Genre helpers ─────────────────────────────────────────────────────────────
function addGenre() {
    const sel = document.getElementById('genre-select');
    const ct  = document.getElementById('genre-ct');
    const ft  = document.getElementById('genre-filter-type');
    const genre = sel.value;
    if (!genre) { alert('Select a genre from the dropdown.'); return; }

    // Prevent duplicates
    const existing = document.querySelectorAll('#genre-list li');
    for (const li of existing) {
        if (li.dataset.genre === genre) { alert('Genre already added.'); return; }
    }

    const ftVal   = ft.value;
    const ftLabel = ftVal === 'exclude' ? 'Exclude' : 'Include';
    const ftClass = ftVal === 'exclude' ? 'ft-exclude' : 'ft-include';

    const li = document.createElement('li');
    li.className = 'genre-item';
    li.dataset.genre      = genre;
    li.dataset.ct         = ct.value;
    li.dataset.filterType = ftVal;
    li.innerHTML = `<span class="genre-ft ${ftClass}">${ftLabel}</span><span class="genre-name">${esc(genre)}</span><span class="genre-ct">${esc(ct.value)}</span><button onclick="removeGenre(this)">✕</button>`;
    document.getElementById('genre-list').appendChild(li);
    sel.value = '';
    ct.selectedIndex = 0;
    ft.selectedIndex = 0;

    // Refresh dropdown to show checkmark on added genre
    refreshGenreDropdown();
}

function removeGenre(btn) {
    btn.closest('li').remove();
    // Refresh to un-mark the genre in the dropdown
    refreshGenreDropdown();
}

function getGenreFilters() {
    return [...document.querySelectorAll('#genre-list li')].map(li => ({
        genre:        li.dataset.genre,
        content_type: li.dataset.ct,
        filter_type:  li.dataset.filterType || 'include',
    }));
}

// ── Collection sources ────────────────────────────────────────────────────────
async function loadCollections() {
    const picker = document.getElementById('col-src-picker');
    try {
        const resp = await fetch(`${API_BASE}/collections/`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        picker.innerHTML = '<option value="">— Select a collection —</option>';
        for (const col of (data || [])) {
            const opt = document.createElement('option');
            opt.value = col.id;
            opt.dataset.name = col.name;
            opt.textContent = col.name + (col.item_count ? ` (${col.item_count} items)` : '');
            picker.appendChild(opt);
        }
        if ((data || []).length === 0) {
            picker.innerHTML = '<option value="">— No collections yet —</option>';
        }
    } catch (e) {
        picker.innerHTML = `<option value="">— Failed to load collections —</option>`;
    }
}

function addCollectionSource() {
    const picker = document.getElementById('col-src-picker');
    const opt    = picker.options[picker.selectedIndex];
    if (!opt || !opt.value) return;

    const id   = opt.value;
    const name = opt.dataset.name || opt.textContent;

    // Prevent duplicates
    for (const li of document.querySelectorAll('#col-src-list li')) {
        if (li.dataset.id === id) { alert('Collection already added.'); return; }
    }

    const li = document.createElement('li');
    li.className = 'lib-item';
    li.dataset.id   = id;
    li.dataset.name = name;
    li.innerHTML = `<span class="lib-name">${esc(name)}</span><span class="lib-type">Collection</span><button onclick="removeCollectionSource(this)">✕</button>`;
    document.getElementById('col-src-list').appendChild(li);
    picker.selectedIndex = 0;
}

function removeCollectionSource(btn) {
    btn.closest('li').remove();
}

function getCollectionSources() {
    return [...document.querySelectorAll('#col-src-list li')].map(li => ({
        collection_id:   parseInt(li.dataset.id),
        collection_name: li.dataset.name,
    }));
}

// ── Regenerate Schedule ───────────────────────────────────────────────────────
async function regenerateSchedule(restartSeries = false) {
    if (restartSeries && !confirm('Rebuild the schedule and start every in-order show again from its first episode?')) return;
    const btn = document.getElementById('regen-btn');
    const status = document.getElementById('regen-status');
    btn.disabled = true;
    status.style.color = '#888';
    status.textContent = 'Generating…';

    try {
        const resp = await fetch(`${API_BASE}/channels/<?php echo (int)$channel_id; ?>/generate-schedule?days=7&reset=true&restart_series=${restartSeries}`, {
            method: 'POST',
        });
        const data = await resp.json();
        if (resp.ok) {
            status.style.color = '#27ae60';
            status.textContent = `✓ ${data.count ?? 0} schedule entries created.`;
        } else {
            status.style.color = '#e74c3c';
            status.textContent = `Error: ${data.detail ?? resp.status}`;
        }
    } catch (e) {
        status.style.color = '#e74c3c';
        status.textContent = 'Request failed — is the API running?';
    } finally {
        btn.disabled = false;
    }
}

// ── Save ──────────────────────────────────────────────────────────────────────
async function saveChannel() {
    const name = document.getElementById('ch-name').value.trim();
    if (!name) { showStatus('Channel name is required.', false); return; }

    const libs = getLibraries();
    const colSrcs = getCollectionSources();
    if (!libs.length && !colSrcs.length) {
        showStatus('Add at least one library or collection source.', false);
        return;
    }

    const payload = {
        name:                 name,
        description:          document.getElementById('ch-desc').value.trim() || null,
        channel_number:       document.getElementById('ch-num').value.trim() || null,
        enabled:              document.getElementById('ch-enabled').checked,
        channel_type:         document.getElementById('ch-type').value,
        schedule_type:        document.getElementById('ch-schedule-type').value,
        libraries:            libs,
        genre_filters:        getGenreFilters(),
        episode_order:        document.getElementById('ch-episode-order').value,
        keep_parts_together:  document.getElementById('ch-keep-parts').checked,
        ordered_series:       getOrderedSeries(),
        collection_sources:   colSrcs,
        transcode_max_height: parseInt(document.getElementById('ch-tc-max-height').value, 10),
        output_audio:         document.getElementById('ch-tc-audio').value,
        captions:             document.getElementById('ch-captions').value,
        caption_language:     document.getElementById('ch-cc-lang').value,
        output_range:         document.getElementById('ch-tc-range').value,
        hdr_only:             document.getElementById('ch-tc-hdr-only').checked,
        allow_cpu_hdr:        document.getElementById('ch-tc-cpu-hdr').checked,
        output_aspect:        document.getElementById('ch-tc-aspect').value,
        output_fps:           document.getElementById('ch-tc-fps').value,
        transcode_preset:     document.getElementById('ch-tc-preset').value,
        hwaccel:              document.getElementById('ch-tc-hwaccel').value,
        hwaccel_device:       document.getElementById('ch-tc-hw-device').value || null,
        decode_hwaccel:       document.getElementById('ch-tc-decoder').value.split(':')[0],
        decode_device:        document.getElementById('ch-tc-decoder').value.split(':').slice(1).join(':') || null,
        decode_4k_only:       document.getElementById('ch-tc-decode-4k').checked,
        bug_enabled:          document.getElementById('ch-bug-enabled').checked,
        bug_position:         document.getElementById('ch-bug-position').value,
        bug_interval_seconds: parseInt(document.getElementById('ch-bug-interval').value, 10) || 0,
        bug_duration_seconds: parseInt(document.getElementById('ch-bug-duration').value, 10) || 10,
        bug_scale_percent:    parseInt(document.getElementById('ch-bug-scale').value, 10) || 12,
        bug_max_height_percent: parseInt(document.getElementById('ch-bug-max-height').value, 10) || 30,
        bug_opacity_percent:    parseInt(document.getElementById('ch-bug-opacity').value, 10) || 100,
        logo_use_bug_image:     document.getElementById('ch-logo-use-bug').checked,
    };

    const url    = IS_EDIT ? `${API_BASE}/channels/${CHANNEL_ID}` : `${API_BASE}/channels/`;
    const method = IS_EDIT ? 'PUT' : 'POST';

    try {
        const resp = await fetch(url, {
            method:  method,
            headers: { 'Content-Type': 'application/json' },
            body:    JSON.stringify(payload),
        });
        const data = await resp.json();
        if (resp.ok) {
            showStatus(data.message || 'Saved!', true);
            setTimeout(() => { window.location.href = 'channels.php'; }, 1200);
        } else {
            showStatus(data.detail || JSON.stringify(data), false);
        }
    } catch (e) {
        showStatus('Network error: ' + e.message, false);
    }
}

function showStatus(msg, ok) {
    const el = document.getElementById('status-msg');
    el.textContent = msg;
    el.className   = ok ? 'status-ok' : 'status-err';
    el.style.display = 'block';
}

function esc(s) {
    return String(s)
        .replace(/&/g,'&amp;').replace(/</g,'&lt;')
        .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// ── Delete ────────────────────────────────────────────────────────────────────
async function deleteChannel() {
    const name = document.getElementById('ch-name').value.trim() || 'this channel';
    if (!confirm(`Delete "${name}"?\n\nThis will permanently remove the channel and all its schedule entries. This cannot be undone.`)) return;

    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}`, { method: 'DELETE' });
        const data = await resp.json();
        if (resp.ok) {
            window.location.href = 'channels.php';
        } else {
            showStatus(data.detail || 'Delete failed.', false);
        }
    } catch (e) {
        showStatus('Network error: ' + e.message, false);
    }
}

// ── Live TV Registration ───────────────────────────────────────────────────────
async function registerLiveTV() {
    const publicUrl = document.getElementById('reg-public-url')?.value.trim();
    if (!publicUrl) { showLiveTVMsg('Public URL is required.', false); return; }

    const payload = {
        public_url:               publicUrl,
        tuner_count:              parseInt(document.getElementById('reg-tuner-count').value) || 1,
        fallback_max_bitrate:     parseInt(document.getElementById('reg-max-bitrate').value) || 0,
        allow_hw_transcoding:     document.getElementById('reg-hw-transcode').checked,
        allow_fmp4_transcoding:   document.getElementById('reg-fmp4').checked,
        enable_stream_looping:    document.getElementById('reg-stream-loop').checked,
        allow_stream_sharing:     document.getElementById('reg-stream-sharing').checked,
        ignore_dts:               document.getElementById('reg-ignore-dts').checked,
        read_at_native_framerate: document.getElementById('reg-native-framerate').checked,
    };

    showLiveTVMsg('Registering…', true);
    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/register-livetv`, {
            method:  'POST',
            headers: { 'Content-Type': 'application/json' },
            body:    JSON.stringify(payload),
        });
        const data = await resp.json();
        if (resp.ok) {
            showLiveTVMsg(
                `Registered! Tuner ID: ${data.tuner_host_id} | EPG ID: ${data.listing_provider_id}`,
                true
            );
            setTimeout(() => location.reload(), 1800);
        } else {
            showLiveTVMsg(data.detail || JSON.stringify(data), false);
        }
    } catch (e) {
        showLiveTVMsg('Network error: ' + e.message, false);
    }
}

async function unregisterLiveTV() {
    if (!confirm('Remove this channel from Jellyfin Live TV?')) return;

    showLiveTVMsg('Unregistering…', true);
    try {
        const resp = await fetch(`${API_BASE}/channels/${CHANNEL_ID}/register-livetv`, {
            method: 'DELETE',
        });
        const data = await resp.json();
        if (resp.ok) {
            showLiveTVMsg(data.message || 'Unregistered.', true);
            setTimeout(() => location.reload(), 1200);
        } else {
            showLiveTVMsg(data.detail || JSON.stringify(data), false);
        }
    } catch (e) {
        showLiveTVMsg('Network error: ' + e.message, false);
    }
}

function showLiveTVMsg(msg, ok) {
    const el = document.getElementById('livetv-msg');
    if (!el) return;
    el.textContent   = msg;
    el.style.background = ok ? '#1b5e20' : '#7f0000';
    el.style.color      = ok ? '#a5d6a7' : '#ef9a9a';
    el.style.display    = 'block';
}

// ── Initialisation ────────────────────────────────────────────────────────────
// Filter the library picker based on current channel type
filterLibraryPicker();

// Show the picture hint and options matching the saved settings
onHwaccelChange();
onCaptionsChange();
loadHardware();

// Load the show picker if this channel already plays chosen shows in order
onEpisodeOrderChange();

// Load collections into the collection source picker
loadCollections();

// In edit mode: pre-load genres for all libraries already attached to the channel
(async () => {
    const existingLibs = document.querySelectorAll('#lib-list li');
    const fetches = [...existingLibs].map(li => fetchLibraryGenres(li.dataset.id));
    await Promise.all(fetches);
})();
</script>
<?php if ($is_edit): ?>
<script src="/static/js/sub_channels.js?v=<?php echo filemtime(__DIR__ . '/../static/js/sub_channels.js'); ?>"></script>
<?php endif; ?>
</body>
</html>
