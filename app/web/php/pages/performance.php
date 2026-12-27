<?php
require_once '../config/config.php';
?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Performance Test - <?php echo APP_NAME; ?></title>
    <link rel="stylesheet" href="/static/css/style.css">
    <style>
        .btn[hidden] { display: none; }
        .btn:disabled { opacity: .5; cursor: default; }
        .hw-row { display: flex; justify-content: space-between; gap: 16px; padding: 8px 0; border-bottom: 1px solid #2a2a2a; font-size: 14px; }
        .hw-row:last-child { border-bottom: none; }
        .hw-row span:first-child { color: #888; }
        .settings-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 16px; }
        .enc-row { display: flex; align-items: flex-start; gap: 10px; padding: 8px 0; font-size: 14px; }
        .enc-row input { margin-top: 2px; }
        .enc-row label { margin: 0; color: #fff; cursor: pointer; }
        .problem { color: #ffab91; font-size: 13px; margin-top: 4px; }
        .result { background: #2a2a2a; border-radius: 6px; padding: 14px; margin-top: 12px; }
        .result h3 { margin: 0 0 10px; font-size: 15px; }
        .result-cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; }
        .count { font-size: 26px; font-weight: bold; margin: 2px 0; }
        .count.good { color: #81c784; } .count.tight { color: #ffd54f; } .count.bad { color: #ff8a65; }
        .detail { color: #999; font-size: 13px; }
        .detail pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }
        #progress { margin-top: 14px; font-size: 14px; color: #90caf9; }
        #message { margin-top: 14px; font-size: 14px; color: #ffab91; }
    </style>
</head>
<body>
<div class="container">
    <div class="header">
        <div class="header-left">
            <h1>Performance Test</h1>
            <p>Check that your hardware works, and how many channels it can stream at once</p>
        </div>
        <div class="header-right">
            <a href="../index.php" class="btn btn-secondary">← Dashboard</a>
        </div>
    </div>

    <div class="card">
        <h2>This Machine</h2>
        <div id="hardware"><span class="detail">Looking for hardware…</span></div>
    </div>

    <div class="card">
        <h2>Test</h2>
        <div class="hint" style="margin-bottom:14px;">
            Use the same settings as your channels. The test runs flat out for up to half a minute per
            encoder (longer the first time), so run it when nobody is watching.
        </div>
        <div class="settings-grid">
            <div><label for="t-height">Channel Resolution</label>
                <select id="t-height">
                    <option value="2160">2160p (4K)</option><option value="1080" selected>1080p</option>
                    <option value="720">720p</option><option value="576">576p</option><option value="480">480p</option>
                </select></div>
            <div><label for="t-aspect">Aspect Ratio</label>
                <select id="t-aspect"><option>16:9</option><option>4:3</option></select></div>
            <div><label for="t-range">Picture</label>
                <select id="t-range"><option value="sdr">SDR</option><option value="hdr">HDR10</option></select></div>
            <div><label for="t-audio">Audio</label>
                <select id="t-audio"><option value="stereo">Stereo</option><option value="5.1">5.1 surround</option></select></div>
            <div><label for="t-fps">Output Frame Rate</label>
                <select id="t-fps">
                    <option value="24000/1001">23.976 fps</option><option value="25">25 fps</option>
                    <option value="30000/1001">29.97 fps</option><option value="60000/1001">59.94 fps</option>
                </select></div>
            <div><label for="t-preset">Encode Preset</label>
                <select id="t-preset">
                    <?php foreach (['ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium'] as $p): ?>
                    <option value="<?php echo $p; ?>" <?php echo $p === 'veryfast' ? 'selected' : ''; ?>><?php echo ucfirst($p); ?></option>
                    <?php endforeach; ?>
                </select></div>
        </div>
        <div id="encoders"></div>
        <div style="margin-top:14px;display:flex;gap:10px;">
            <button class="btn btn-primary" id="run-btn" onclick="runTest()" disabled>Run Test</button>
            <button class="btn btn-secondary" id="stop-btn" onclick="stopTest()" hidden>Stop</button>
        </div>
        <div id="progress"></div>
        <div id="message"></div>
    </div>

    <div class="card" id="report-card" hidden>
        <h2>Results</h2>
        <div class="hint" id="report-info"></div>
        <div id="report"></div>
        <div class="hint" style="margin-top:14px;">
            Channel counts are estimates that leave 20% in reserve. They count channels being watched:
            several people on one channel share a single stream, and a channel nobody watches uses
            nothing. "1080p show" and "4K HDR movie" describe the files being played, not the channel.
        </div>
    </div>
</div>

<script>
const API = '<?php echo getClientApiBaseUrl(); ?>/system';
const $ = id => document.getElementById(id);
let timer = null;

function esc(s) {
    return String(s ?? '')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

async function api(method, path, body) {
    const resp = await fetch(API + path, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : {},
        body: body ? JSON.stringify(body) : undefined,
    });
    const data = await resp.json();
    if (!resp.ok) {
        const err = new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
        err.status = resp.status;
        throw err;
    }
    return data;
}

async function loadHardware() {
    try {
        const hw = await api('GET', '/hardware');
        const row = (name, value) => `<div class="hw-row"><span>${name}</span><span>${esc(value)}</span></div>`;
        const hdr = [hw.hdr_gpu_filter && 'GPU', hw.hdr_cpu_filter && 'CPU'].filter(Boolean).join(' and ');
        $('hardware').innerHTML =
            row('Processor', `${hw.cpu} (${hw.cpu_threads} threads available)`) +
            (hw.free_memory_mb ? row('Free memory', `${(hw.free_memory_mb / 1024).toFixed(1)} GB`) : '') +
            row('ffmpeg', hw.ffmpeg_version || 'Not found') +
            row('HDR conversion supported by ffmpeg', hdr || 'No');
        $('encoders').innerHTML = hw.encoders.map((e, i) => `
            <div class="enc-row">
                <input type="checkbox" id="enc-${i}" value="${esc(e.id)}" ${e.suggested && !e.problem ? 'checked' : ''} ${e.problem ? 'disabled' : ''}>
                <div><label for="enc-${i}">${esc(e.label)}</label>
                ${e.device ? `<span class="detail">${esc(e.device)}</span>` : ''}
                ${e.problem ? `<div class="problem">${esc(e.problem)}</div>` : ''}</div>
            </div>`).join('') +
            (hw.encoders.length === 1 ? '<div class="detail">No GPU found. In a container or VM, the GPU has to be passed through to it.</div>' : '');
        $('run-btn').disabled = false;
    } catch (e) {
        $('hardware').textContent = 'Could not read the hardware: ' + e.message;
    }
}

async function runTest(force = false) {
    $('message').textContent = '';
    try {
        await api('POST', '/benchmark', {
            encoders: [...document.querySelectorAll('#encoders input:checked')].map(i => i.value),
            max_height: parseInt($('t-height').value, 10),
            output_aspect: $('t-aspect').value,
            output_range: $('t-range').value,
            output_audio: $('t-audio').value,
            output_fps: $('t-fps').value,
            preset: $('t-preset').value,
            force,
        });
        poll();
    } catch (e) {
        if (e.status === 409 && confirm(e.message + '\n\nRun it anyway?')) return runTest(true);
        if (e.status !== 409) $('message').textContent = e.message;
    }
}

async function stopTest() {
    try { await api('DELETE', '/benchmark'); } catch (e) { $('message').textContent = e.message; }
    poll();
}

async function poll() {
    clearTimeout(timer);
    try {
        const s = await api('GET', '/benchmark');
        $('run-btn').disabled = s.running;
        $('stop-btn').hidden = !s.running;
        $('progress').textContent = s.running
            ? `Testing ${s.step || '…'} (${Math.min(s.done + 1, s.total || 1)} of ${s.total || '?'})` : '';
        showReport(s.report, s.running);
        if (s.running) timer = setTimeout(poll, 1500);
    } catch (e) {
        $('progress').textContent = 'Lost contact with JellyStream, retrying…';
        timer = setTimeout(poll, 3000);
    }
}

function resultHtml(r) {
    const title = `<div class="detail">Playing a ${esc(r.source_label)}</div>`;
    if (r.status !== 'ok') {
        return `<div>${title}<div class="count bad">Doesn't work</div><div class="detail"><pre>${esc(r.error)}</pre></div></div>`;
    }
    const n = r.channels;
    const count = n ? `${n} channel${n === 1 ? '' : 's'}` : (r.limited_by === 'memory' ? 'Not enough memory' : 'Too slow');
    const cls = n === 0 ? 'bad' : r.tight ? 'tight' : 'good';
    const why = r.tight ? 'Only just keeps up, so expect stutter if anything else is running. '
        : n && r.limited_by === 'memory'  ? 'Limited by free memory. '
        : n && r.limited_by === 'encoder' ? 'Limited by how many streams the GPU accepts at once. ' : '';
    return `<div>${title}<div class="count ${cls}">${count}</div>
        <div class="detail">${why}One stream runs at ${r.single_speed}× real time, ${r.total_speed}× in total.
        About ${r.stream_memory_mb} MB of memory each.</div></div>`;
}

function showReport(report, running) {
    if (!report || !report.results.length) { $('report-card').hidden = true; return; }
    const s = report.settings;
    $('report-card').hidden = false;
    $('report-info').textContent =
        `${s.max_height}p ${s.output_aspect}, ${s.output_range === 'hdr' ? 'HDR10' : 'SDR'}, ${s.output_audio}, preset ${s.preset}` +
        ` — ${new Date(report.started_at).toLocaleString()}${!report.complete && !running ? ' (stopped early)' : ''}`;
    const groups = {};
    report.results.forEach(r => (groups[r.encoder] ??= []).push(r));
    $('report').innerHTML = Object.values(groups).map(rows => {
        const r = rows[0];
        const setup = r.hwaccel === 'none' ? 'None (software / libx264)'
            : `${r.hwaccel.toUpperCase()}, device ${r.device}`;
        return `<div class="result"><h3>${esc(r.encoder_label)}</h3>
            <div class="result-cols">${rows.map(resultHtml).join('')}</div>
            <div class="detail" style="margin-top:10px;">To use it, set Hardware Acceleration to: ${esc(setup)}</div></div>`;
    }).join('');
}

loadHardware();
poll();
</script>
</body>
</html>
