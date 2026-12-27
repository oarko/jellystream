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
        .hw-row { display: flex; justify-content: space-between; gap: 16px; padding: 8px 0; border-bottom: 1px solid #2a2a2a; font-size: 14px; }
        .hw-row:last-child { border-bottom: none; }
        .hw-row > span:first-child { color: #888; flex-shrink: 0; }
        .hw-row > span:last-child { text-align: right; overflow-wrap: anywhere; }
        .btn[hidden] { display: none; }
        .btn:disabled { opacity: .5; cursor: default; }
        .problem { color: #ffab91; font-size: 13px; white-space: pre-line; }
        .detail { color: #999; font-size: 13px; }
        .scroll { overflow-x: auto; }
        td { vertical-align: top; }
        .count { font-size: 18px; font-weight: bold; color: #81c784; }
        .count.tight { color: #ffd54f; }
        .count.none { color: #ff8a65; }
        .need { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; font-size: 14px; }
        .need input { width: 80px; }
        details { background: #2a2a2a; border-radius: 6px; padding: 12px 14px; margin-top: 10px; }
        summary { cursor: pointer; font-size: 14px; }
        details table { margin-top: 10px; font-size: 13px; }
        #progress { margin-top: 14px; font-size: 14px; color: #90caf9; }
        #bar { height: 6px; background: #333; border-radius: 3px; margin-top: 8px; overflow: hidden; }
        #bar div { height: 100%; width: 0; background: #00A4DC; }
        #message { margin-top: 14px; font-size: 14px; color: #ffab91; }
    </style>
</head>
<body>
<div class="container">
    <div class="header">
        <div class="header-left">
            <h1>Performance Test</h1>
            <p>Find the best way to run your channels on this machine</p>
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
            Tries every encode preset and every mix of CPU and GPU encoding and decoding, for each kind of
            channel. It uses the whole machine and can take from 10 minutes to over half an hour, longer with
            several GPUs. It pauses while someone is watching a channel. You can leave this page.
        </div>
        <button class="btn btn-primary" id="run-btn" onclick="runTest()">Run Test</button>
        <button class="btn btn-secondary" id="stop-btn" onclick="stopTest()" hidden>Stop</button>
        <div id="progress" hidden><span id="step"></span><div id="bar"><div></div></div></div>
        <div id="message"></div>
    </div>

    <div id="report" hidden>
        <div class="card">
            <h2>Most Channels at Once</h2>
            <div class="hint" id="report-info" style="margin-bottom:12px;"></div>
            <div class="scroll" id="best"></div>
            <div class="hint" style="margin-top:12px;">
                If 1080p shows do best decoding on the CPU but 4K movies on a GPU, choose that GPU under Decode
                Video On and leave "Only for 4K and larger files" on: you get the better one for each file.
            </div>
        </div>

        <div class="card">
            <h2>What Do I Need?</h2>
            <div class="need">
                <label for="need" style="margin:0;">Channels being watched at the same time</label>
                <input type="number" id="need" min="1" max="99" value="4" oninput="showReport()">
            </div>
            <div class="hint" style="margin-bottom:12px;">
                The simplest setup that manages this: the CPU alone if it can, with the slowest preset that keeps
                up (slower presets look better), otherwise as few GPUs as possible.
            </div>
            <div class="scroll" id="enough"></div>
        </div>

        <div class="card">
            <h2>All Results</h2>
            <div class="hint">
                Estimates with 20% in reserve, at 23.976 fps, 16:9 and stereo. Higher frame rates need more
                power: at 59.94 fps, expect well under half as many channels. Several people watching the same
                channel share one stream, and a channel nobody watches uses nothing.
            </div>
            <div id="all"></div>
        </div>
    </div>
</div>

<script>
const API = '<?php echo getClientApiBaseUrl(); ?>/system';
const $ = id => document.getElementById(id);
let timer = null, report = null, running = false;

function esc(s) {
    return String(s ?? '')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

async function api(method, path) {
    const resp = await fetch(API + path, { method });
    const data = await resp.json();
    if (!resp.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    return data;
}

// ── Hardware ────────────────────────────────────────────────────────────────
function deviceRow(name, d) {
    const status = d.problem ? `<div class="problem">${esc(d.problem)}</div>`
        : d.skipped ? `<div class="detail">${esc(d.skipped)}</div>`
        : d.check ? `<div class="detail">✓ Picture matches the CPU's in ${d.check.checked} files, including any found in your schedules</div>` : '';
    return `<div class="hw-row"><span>${name}</span><span>${esc(d.label)}${d.device ? ` <span class="detail">${esc(d.device)}</span>` : ''}${status}</span></div>`;
}

function showHardware(hw) {
    const row = (name, value) => `<div class="hw-row"><span>${name}</span><span>${esc(value)}</span></div>`;
    const gpus = hw.encoders.filter(e => e.device), decoders = hw.decoders.filter(d => d.device);
    $('hardware').innerHTML =
        row('Processor', `${hw.cpu} (${hw.cpu_threads} threads available)`) +
        (hw.free_memory_mb ? row('Free memory', `${(hw.free_memory_mb / 1024).toFixed(1)} GB`) : '') +
        row('ffmpeg', hw.ffmpeg_version || 'Not found') +
        gpus.map(e => deviceRow('GPU encoding', e)).join('') +
        decoders.map(d => deviceRow('GPU decoding', d)).join('') +
        (gpus.length ? '' : row('GPU', 'None found. In a container or VM, the GPU has to be passed through to it.'));
}

async function loadHardware() {
    try {
        const hw = await api('GET', '/hardware');
        if (!report) showHardware(hw);      // a report's own list also says what worked
    } catch (e) {
        $('hardware').textContent = 'Could not read the hardware: ' + e.message;
    }
}

// ── Running ─────────────────────────────────────────────────────────────────
async function runTest() {
    $('message').textContent = '';
    try { await api('POST', '/benchmark'); } catch (e) { $('message').textContent = e.message; }
    poll();
}

async function stopTest() {
    try { await api('DELETE', '/benchmark'); } catch (e) { $('message').textContent = e.message; }
    poll();
}

async function poll() {
    clearTimeout(timer);
    try {
        const s = await api('GET', '/benchmark');
        running = s.running;
        $('run-btn').disabled = running;
        $('stop-btn').hidden = $('progress').hidden = !s.running;
        if (s.running) {
            const left = s.seconds_left == null ? '' : ` — about ${Math.max(1, Math.round(s.seconds_left / 60))} min left`;
            $('step').textContent = (s.step || 'Starting…') + left;
            $('bar').firstElementChild.style.width = (s.total ? 100 * s.done / s.total : 0) + '%';
            timer = setTimeout(poll, 2000);
        }
        report = s.report;
        if (report?.error) $('message').textContent = 'The test stopped: ' + report.error;
        showReport();
    } catch (e) {
        $('step').textContent = 'Lost contact with JellyStream, retrying…';
        timer = setTimeout(poll, 3000);
    }
}

// ── Results ─────────────────────────────────────────────────────────────────
const presetRank = p => ['ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium'].indexOf(p);
const gpusUsed   = r => new Set([r.encoder, r.decoder].filter(id => id !== 'none').map(id => id.split(':').slice(1).join(':'))).size;

// Fewer GPUs first, then the better-looking preset.
const simpler = (a, b) => gpusUsed(a) - gpusUsed(b) || presetRank(b.preset) - presetRank(a.preset);

const find = (list, id) => list.find(x => x.id === id) || { label: id };

function setup(r, withDevice = false) {
    const name = (list, id) => {
        if (id === 'none') return 'CPU';
        const d = find(list, id);
        return d.label + (withDevice ? ` (${d.device})` : '');
    };
    const enc = name(report.encoders, r.encoder) + (r.preset ? `, preset ${r.preset}` : '');
    return { enc, dec: name(report.decoders, r.decoder) };
}

function setupHtml(r) {
    const s = setup(r);
    return r.encoder === 'none' && r.decoder === 'none'
        ? `CPU only, preset ${esc(r.preset)}`
        : `Encode: ${esc(s.enc)}<br>Decode: ${esc(s.dec)}`;
}

const channelText = n => `${n} channel${n === 1 ? '' : 's'}`;

function grid(cell) {
    const tested = report.outputs.filter(o => report.results.some(r => r.output === o.id));
    return `<table><thead><tr><th>Channel</th>${report.sources.map(s => `<th>Playing a ${esc(s.label)}</th>`).join('')}</tr></thead><tbody>` +
        tested.map(o => `<tr><td><strong>${esc(o.label)}</strong></td>` + report.sources.map(s => {
            const rows = report.results.filter(r => r.output === o.id && r.source === s.id);
            return `<td>${rows.length ? cell(rows) : '<span class="detail">Not tested yet</span>'}</td>`;
        }).join('') + '</tr>').join('') + '</tbody></table>';
}

const mostOf = rows => [...rows].sort((a, b) => b.channels - a.channels || simpler(a, b))[0];

function bestCell(rows) {
    const usable = rows.filter(r => r.channels > 0);
    if (!usable.length) return '<div class="count none">Not possible</div><div class="detail">Nothing here keeps up</div>';
    const r = mostOf(usable);
    return `<div class="count ${r.tight ? 'tight' : ''}">${channelText(r.channels)}</div>
        <div class="detail">${setupHtml(r)}${r.tight ? '<br>Only just keeps up' : ''}</div>`;
}

function enoughCell(rows) {
    const need = parseInt($('need').value, 10) || 1;
    const ok = rows.filter(r => r.channels >= need).sort((a, b) => simpler(a, b) || b.channels - a.channels);
    if (!ok.length) {
        const most = Math.max(0, ...rows.map(r => r.channels || 0));
        return `<div class="count none">Not possible</div><div class="detail">The most is ${channelText(most)}</div>`;
    }
    return `${setupHtml(ok[0])}<div class="detail">Manages ${channelText(ok[0].channels)}</div>`;
}

const LIMITS = { cpu: 'the CPU', gpu: 'the GPU', memory: 'free memory', encoder: 'the GPU\'s stream limit' };

function allCell(r) {
    if (!r) return '—';
    if (r.status === 'failed') return `<span class="problem" title="${esc(r.error)}">Doesn't work</span>`;
    if (r.status === 'skipped') return '<span class="detail">Skipped: an easier test failed or was too slow</span>';
    return `<strong>${r.channels || (r.limited_by === 'memory' ? 'Not enough memory' : 'Too slow')}</strong>${r.tight ? ' (only just)' : ''}
        <div class="detail">${r.total_speed}× real time, CPU ${r.cpu_percent}% busy, ${r.stream_memory_mb} MB each, limited by ${LIMITS[r.limited_by]}</div>`;
}

function allHtml() {
    return report.outputs.map(o => {
        const rows = report.results.filter(r => r.output === o.id);
        if (!rows.length) return '';
        const groups = new Map();
        rows.forEach(r => {
            const key = [r.encoder, r.preset, r.decoder].join('|');
            groups.set(key, { ...(groups.get(key) || {}), [r.source]: r });
        });
        return `<details data-id="${esc(o.id)}"><summary>${esc(o.label)} channel</summary><div class="scroll"><table>
            <thead><tr><th>Encode on</th><th>Decode on</th>${report.sources.map(s => `<th>${esc(s.label)}</th>`).join('')}</tr></thead>
            <tbody>${[...groups.values()].map(g => {
                const s = setup(Object.values(g)[0], true);
                return `<tr><td>${esc(s.enc)}</td><td>${esc(s.dec)}</td>${report.sources.map(x => `<td>${allCell(g[x.id])}</td>`).join('')}</tr>`;
            }).join('')}</tbody></table></div></details>`;
    }).join('');
}

function showReport() {
    if (report?.encoders) showHardware(report);
    $('report').hidden = !report?.results.length;
    if (!report?.results.length) return;
    $('report-info').textContent = new Date(report.started_at).toLocaleString()
        + (report.complete ? '' : running ? ' — still testing, so these can change' : ' — stopped early, so some combinations are missing')
        + '. Set these under Transcode Settings in the channel editor.';
    $('best').innerHTML = grid(bestCell);
    $('enough').innerHTML = grid(enoughCell);
    const open = new Set([...document.querySelectorAll('#all details[open]')].map(d => d.dataset.id));
    $('all').innerHTML = allHtml();
    document.querySelectorAll('#all details').forEach(d => { d.open = open.has(d.dataset.id); });
}

poll().then(loadHardware);
</script>
</body>
</html>
