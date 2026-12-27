// The Sub-Channels card in the channel editor. Uses API_BASE, CHANNEL_ID,
// hardware, captionsHint() and esc() from channel_edit.php.

const subs = { list: [], main: null, limits: null, editing: null };
const sub$ = id => document.getElementById('sub-' + id);
const mbps = kbps => (kbps / 1000).toFixed(1).replace(/\.0$/, '') + ' Mb/s';
const subUrl = (id = '') => `${API_BASE}/channels/${CHANNEL_ID}/sub-channels${id ? '/' + id : ''}`;

async function subRequest(method, url, body) {
    const resp = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
    const data = await resp.json();
    if (!resp.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Please check the values.');
    return data;
}

function subStatus(message, ok) {
    sub$('status').textContent = message;
    sub$('status').style.color = ok ? '#a5d6a7' : '#ef9a9a';
}

async function loadSubs() {
    try {
        const data = await subRequest('GET', subUrl());
        subs.list = data.sub_channels;
        subs.main = data.main;
        showSubs();
    } catch (e) { subStatus('Could not load the sub-channels: ' + e.message, false); }
}

function showSubs() {
    const format = v => `${v.height}p ${v.range.toUpperCase()}, ${v.audio === '5.1' ? '5.1' : 'stereo'}`;
    const row = (v, notes, buttons) => `<tr><td>${esc(v.number)}</td><td>${esc(v.name)}${notes.map(n => `<div class="hint">${esc(n)}</div>`).join('')}</td>
        <td>${format(v)}</td><td class="nowrap">${mbps(v.bitrate_kbps)}</td><td class="nowrap">${buttons}</td></tr>`;
    sub$('list').innerHTML = '<table><thead><tr><th>Number</th><th>Name</th><th>Format</th><th>Max Bitrate</th><th></th></tr></thead><tbody>'
        + row(subs.main, ['Main channel'], '')
        + subs.list.map(s => row(s.version, [
            !s.enabled && 'Turned off',
            s.enabled && !s.show_in_guide && 'Not listed as its own channel',
            s.follow_remote_limit && (s.last_limit_kbps === null ? "Follows the remote limit, which couldn't be read yet"
                : s.last_limit_kbps ? `Follows the remote limit of ${mbps(s.last_limit_kbps)}` : 'Follows the remote limit (none is set)'),
            { burned: 'Captions burned in', hls: 'Selectable captions (HLS)' }[s.version.captions],
            s.number_clash && 'Another channel has the same number',
        ].filter(Boolean), `<button class="btn btn-secondary" type="button" onclick="editSub(${s.id})">Edit</button>
            <button class="btn btn-danger" type="button" onclick="deleteSub(${s.id})">Delete</button>`)).join('')
        + '</tbody></table>';
}

function subOptions(id, options, value) {
    if (!options.some(o => o[0] === value)) options.push([value, `${value} (not found)`]);
    sub$(id).replaceChildren(...options.map(([v, label]) => new Option(label, v, false, v === value)));
}

async function editSub(id) {
    // "New" starts from what suits a phone, as that's the usual reason for one.
    const s = subs.list.find(x => x.id === id) || {
        name: 'Mobile', enabled: true, show_in_guide: true, transcode_max_height: 720,
        output_range: 'sdr', output_audio: 'stereo', max_bitrate_kbps: 3000,
    };
    subs.editing = id || null;
    const same = ['', 'Same as the channel'];
    const card = d => `${d.label.split(' — ')[0]} (${d.device})`;
    const value = (type, device) => type ? type + (device ? ':' + device : '') : '';
    sub$('form-title').textContent = id ? 'Edit Sub-Channel' : 'New Sub-Channel';
    sub$('name').value = s.name;
    sub$('number').value = s.channel_number || '';
    sub$('enabled').checked = s.enabled;
    sub$('guide').checked = s.show_in_guide;
    subOptions('height', [same, ['2160', '2160p (4K)'], ['1080', '1080p'], ['720', '720p'], ['576', '576p'], ['480', '480p'], ['360', '360p']],
        String(s.transcode_max_height || ''));
    subOptions('range', [same, ['sdr', 'SDR (plays everywhere)'], ['hdr', 'HDR10']], s.output_range || '');
    subOptions('audio', [same, ['stereo', 'Stereo'], ['5.1', '5.1 surround']], s.output_audio || '');
    subOptions('captions', [same, ['off', 'Off'], ['burned', 'Burned in (part of the picture)'], ['hls', 'Selectable (HLS with WebVTT)']], s.captions || '');
    subOptions('cc-lang', [same, ...[...document.querySelectorAll('#ch-cc-lang option')].filter(o => o.value).map(o => [o.value, o.text])], s.caption_language || '');
    showSubCaptions();
    subOptions('preset', [same, ...['ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium'].map(p => [p, p])], s.transcode_preset || '');
    subOptions('encoder', [same, ['none', 'CPU'], ...hardware.encoders.filter(e => e.device).map(e =>
        [value(e.hwaccel, e.device), `${card(e)} — ${e.hwaccel.toUpperCase()}`])], value(s.hwaccel, s.hwaccel_device));
    subOptions('decoder', [same, ['none', 'CPU'], ...hardware.decoders.filter(d => d.device).map(d => [d.id, card(d)])],
        value(s.decode_hwaccel, s.decode_device));
    sub$('bitrate').value = s.max_bitrate_kbps ? s.max_bitrate_kbps / 1000 : '';
    sub$('follow').checked = !!s.follow_remote_limit;
    sub$('user').replaceChildren(new Option('Whoever has the lowest limit', ''));
    if (s.follow_user_id) sub$('user').add(new Option(s.follow_user_name || s.follow_user_id, s.follow_user_id, false, true));
    sub$('form').hidden = false;
    sub$('add').hidden = true;
    subStatus('', true);
    showSubNumber();
    showSubLimit();
    sub$('name').focus();

    if (!subs.limits) {
        try { subs.limits = await subRequest('GET', `${API_BASE}/system/remote-limits`); }
        catch (e) { subs.limits = { available: false, users: [] }; }
    }
    const chosen = sub$('user').value, saved = sub$('user').selectedOptions[0];
    const users = subs.limits.users.map(u => new Option(`${u.name} (${u.limit_kbps ? mbps(u.limit_kbps) : 'no limit'})`, u.id, false, u.id === chosen));
    if (chosen && !subs.limits.users.some(u => u.id === chosen)) users.push(saved);
    sub$('user').replaceChildren(new Option('Whoever has the lowest limit', ''), ...users);
    showSubLimit();
}

// The automatic number of a channel that already has a decimal, like 101.7, is
// valid but awkward (101.71). Same rule as sub_number() in sub_channels.py.
function showSubNumber() {
    const [whole, decimals = ''] = subs.main.number.split('.');
    const digits = decimals.replace(/0+$/, '');
    const used = subs.list.map(s => s.position);
    const position = subs.list.find(s => s.id === subs.editing)?.position
        ?? [1, 2, 3, 4, 5, 6, 7, 8, 9].find(p => !used.includes(p));
    sub$('number-auto').textContent = `${whole}.${digits}${position}`;
    sub$('number-hint').hidden = !digits || !position || sub$('number').value.trim() !== '';
}

function showSubCaptions() {
    const mode = sub$('captions').value;
    sub$('captions-hint').textContent = captionsHint(mode);
    sub$('cc-lang-group').hidden = (mode || subs.main.captions) === 'off';
}

function subLimit() {
    if (!subs.limits?.available) return null;
    const user = subs.limits.users.find(u => u.id === sub$('user').value);
    return user ? user.limit_kbps : subs.limits.lowest_kbps;
}

function showSubLimit() {
    const follow = sub$('follow').checked, limit = subLimit(), own = Math.round(parseFloat(sub$('bitrate').value) * 1000) || 0;
    sub$('user-group').hidden = !follow;
    let text = '';
    if (subs.limits && !subs.limits.available) {
        text = "Jellyfin's limits can't be read right now." + (follow ? ' The last known limit is used, or else the maximum above.' : '');
    } else if (subs.limits && follow) {
        text = limit ? `The limit is ${mbps(limit)} now. The picture gets smaller too if that's not enough for the chosen resolution.`
                     : 'No limit is set in Jellyfin now, so the maximum above is used.';
    } else if (limit && (!own || own > limit)) {
        text = `Someone's remote limit in Jellyfin is ${mbps(limit)}, which is lower than this can use. Jellyfin would convert the video again for them.`;
    }
    sub$('limit-hint').textContent = text;
    sub$('bitrate-hint').textContent = own
        ? `Set the internet quality in the Jellyfin app to ${mbps(own)} or higher, otherwise Jellyfin converts the video again.`
        : 'Empty means the usual bitrate for the resolution.';
}

function closeSub() {
    sub$('form').hidden = true;
    sub$('add').hidden = false;
}

async function saveSub() {
    const split = id => { const [type, ...device] = sub$(id).value.split(':'); return [type || null, device.join(':') || null]; };
    const [hwaccel, hwaccel_device] = split('encoder'), [decode_hwaccel, decode_device] = split('decoder');
    const user = sub$('user').value;
    const body = {
        name: sub$('name').value.trim(), channel_number: sub$('number').value.trim() || null,
        enabled: sub$('enabled').checked, show_in_guide: sub$('guide').checked,
        transcode_max_height: parseInt(sub$('height').value, 10) || null,
        output_range: sub$('range').value || null, output_audio: sub$('audio').value || null,
        captions: sub$('captions').value || null, caption_language: sub$('cc-lang').value || null,
        transcode_preset: sub$('preset').value || null,
        hwaccel, hwaccel_device, decode_hwaccel, decode_device,
        max_bitrate_kbps: Math.round(parseFloat(sub$('bitrate').value) * 1000) || null,
        follow_remote_limit: sub$('follow').checked, follow_user_id: user || null,
        follow_user_name: subs.limits?.users.find(u => u.id === user)?.name || (user && sub$('user').selectedOptions[0].text) || null,
    };
    try {
        await subRequest(subs.editing ? 'PUT' : 'POST', subUrl(subs.editing || ''), body);
        closeSub();
        await loadSubs();
        subStatus('Saved. New or renamed channels show up in Jellyfin after its next guide refresh.', true);
    } catch (e) { subStatus(e.message, false); }
}

async function deleteSub(id) {
    const s = subs.list.find(x => x.id === id);
    if (!confirm(`Delete the sub-channel "${s.name}"? The main channel and its schedule stay as they are.`)) return;
    try {
        await subRequest('DELETE', subUrl(id));
        closeSub();
        await loadSubs();
        subStatus('Deleted.', true);
    } catch (e) { subStatus(e.message, false); }
}

loadSubs();
