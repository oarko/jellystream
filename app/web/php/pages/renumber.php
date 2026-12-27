<?php
require_once '../config/config.php';
?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Renumber Channels - <?php echo APP_NAME; ?></title>
    <link rel="stylesheet" href="/static/css/style.css">
    <style>
        #rows input { width: 110px; margin: 0; }
        #rows td { vertical-align: middle; }
        .sub td { color: #999; font-size: 13px; border-top: none; }
        .sub td:first-child { padding-left: 32px; }
        .tools { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin: 16px 0; }
        .tools input { width: 100px; margin: 0; }
        #problems { color: #ff8a65; margin: 12px 0; }
    </style>
</head>
<body>
<div class="container">
    <div class="card">
        <h2>Renumber Channels</h2>
        <div class="hint">
            Whole numbers for channels leave the decimals for their sub-channels: 101, then 101.1 and 101.2.
            Nothing changes until you save, and you can type any numbers you like.
        </div>
        <div class="tools">
            <button class="btn btn-secondary" onclick="suggest(false)">Suggest whole numbers</button>
            <span>or count up from</span>
            <input type="number" id="start" min="1" max="99999" value="100" aria-label="First number">
            <button class="btn btn-secondary" onclick="suggest(true)">Apply</button>
        </div>
        <table>
            <thead><tr><th>Channel</th><th>Now</th><th>New number</th></tr></thead>
            <tbody id="rows"></tbody>
        </table>
        <div id="problems"></div>
        <div class="form-actions">
            <a href="channels.php" class="btn btn-secondary">Cancel</a>
            <button class="btn btn-primary" id="save" onclick="save()" disabled>Save Numbers</button>
        </div>
        <div id="message" class="hint"></div>
    </div>
</div>
<script>
const API = '<?php echo getClientApiBaseUrl(); ?>/channels/numbering';
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let timer = null, latest = 0;

async function request(url, options) {
    const resp = await fetch(url, options);
    const data = await resp.json();
    if (!resp.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Please check the numbers.');
    return data;
}

const put = dryRun => request(API, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dry_run: dryRun, numbers: [...document.querySelectorAll('#rows input')].map(i =>
        ({ channel_id: Number(i.dataset.id), number: i.value })) }),
});

function show(data) {
    $('rows').innerHTML = data.channels.map(c =>
        `<tr><td>${esc(c.name)}</td><td>${esc(c.current)}</td>
            <td><input type="text" data-id="${c.channel_id}" value="${esc(c.number)}" oninput="changed()" aria-label="New number for ${esc(c.name)}"></td></tr>`
        + c.sub_channels.map(s => `<tr class="sub"><td>${esc(s.name)}</td><td></td>
            <td><span data-sub="${s.id}">${esc(s.number)}</span>${s.automatic ? '' : ' (fixed, change it in the channel editor)'}</td></tr>`).join('')).join('');
    check(data.problems);
}

function check(problems) {
    $('message').textContent = '';
    $('problems').innerHTML = problems.map(p => `<div>${esc(p)}</div>`).join('');
    $('save').disabled = problems.length > 0 || !document.querySelector('#rows input');
}

async function suggest(count) {
    try { show(await request(API + (count ? '?start=' + encodeURIComponent($('start').value) : ''))); }
    catch (e) { check([e.message]); }
}

// Let the server work out the sub-channels' numbers and any clashes.
function changed() {
    $('save').disabled = true;
    clearTimeout(timer);
    timer = setTimeout(async () => {
        const mine = ++latest;
        let data;
        try { data = await put(true); }
        catch (e) { if (mine === latest) check([e.message]); return; }
        if (mine !== latest) return;
        data.channels.forEach(c => c.sub_channels.forEach(s => { document.querySelector(`[data-sub="${s.id}"]`).textContent = s.number; }));
        check(data.problems);
    }, 300);
}

async function save() {
    try {
        show(await put(false));
        $('message').textContent = 'Saved. In Jellyfin, run Dashboard → Scheduled Tasks → Refresh Guide to see the new numbers.';
    } catch (e) { check([e.message]); }
}

suggest(false);
</script>
</body>
</html>
