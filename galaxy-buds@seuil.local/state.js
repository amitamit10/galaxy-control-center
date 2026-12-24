// SPDX-License-Identifier: GPL-3.0-or-later
// How the Control Center reads state.galaxy and state.smartHome from the controller.
// Pure functions with no Shell imports, so tests can run them with plain gjs.

export const DEFAULT_BUDS_MODEL = 'Galaxy Buds4 Pro';
export const BUDS_TARGET_STATUSES = ['ready', 'unpaired', 'ambiguous', 'unavailable'];
export const STATUSES = ['ready', 'offline', 'unpaired', 'unavailable', 'ambiguous'];
export const RING = [['lower', 'Lower', 'Lower to 15%'], ['mute', 'Mute', 'Mute audio'],
    ['nothing', 'Unchanged', 'Leave unchanged'], ['restore', 'Restore', 'Restore immediately']];
export const SMART_STATUSES = ['missing', 'signedOut', 'idle', 'loading', 'ready', 'error'];
export const SMART_ACTIONS = ['on', 'off', 'run'];
export const ACCENT_THEMES = ['blue', 'brown', 'green', 'grey', 'orange', 'purple', 'red', 'yellow'];

const ZORIN_THEME = /^zorin(blue|brown|green|grey|orange|purple|red|yellow)(?:-(?:dark|light))?$/i;
const GNOME_ACCENTS = {
    blue: 'blue',
    teal: 'green',
    green: 'green',
    yellow: 'yellow',
    orange: 'orange',
    red: 'red',
    pink: 'red',
    purple: 'purple',
    slate: 'grey',
};

// Map the active Zorin user-theme name or GNOME accent-color key to one of the
// stylesheet's accent theme names, or '' when no known accent applies.
export function accentTheme(userTheme, interfaceAccent) {
    if (typeof userTheme === 'string') {
        const match = ZORIN_THEME.exec(userTheme.trim());
        if (match)
            return match[1].toLowerCase();
    }
    if (typeof interfaceAccent === 'string') {
        const mapped = GNOME_ACCENTS[interfaceAccent.trim().toLowerCase()];
        if (mapped)
            return mapped;
    }
    return '';
}

// Resolve dark/light appearance from user-theme suffix and color-scheme without
// sampling a self-styled actor (used by the floating connection pop-up).
export function isDarkTheme(userTheme, colorScheme) {
    if (typeof userTheme === 'string') {
        const theme = userTheme.trim();
        if (/-light$/i.test(theme))
            return false;
        if (/-dark$/i.test(theme))
            return true;
    }
    if (typeof colorScheme === 'string') {
        const scheme = colorScheme.trim().toLowerCase();
        if (scheme === 'prefer-light')
            return false;
        if (scheme === 'prefer-dark')
            return true;
    }
    return true;
}

const SAFE_NETWORK = /^[A-Za-z0-9][A-Za-z0-9+. -]{0,9}$/;
const HOLD_ID = /^[A-Za-z0-9_-]{1,24}$/;
const SMART_KEY = /^[A-Za-z0-9_-]{16,32}$/;
const SMART_NONCE = /^[A-Za-z0-9_-]{22,64}$/;
// eslint-disable-next-line no-control-regex
const UNSAFE_CHARS = /[\u0000-\u001f\u007f-\u009f\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]/g;

const bool = value => typeof value === 'boolean' ? value : null;
const pct = value => Number.isInteger(value) && value >= 0 && value <= 100 ? value : null;

// Read Buds battery fields defensively.
// Regular state requires connected === true; event='connected' popup payloads
// omit connected and are hidden only when connected === false.
// Per-ear readings take precedence over budsBattery; case is preserved
// independently; charging never applies to budsBattery.
export function budsBatteryState(state, {requireConnected = true} = {}) {
    const empty = {
        connected: false,
        mode: 'none',
        left: null,
        right: null,
        case: null,
        single: null,
        leftCharging: false,
        rightCharging: false,
        caseCharging: false,
    };
    const raw = state && typeof state === 'object' && !Array.isArray(state) ? state : null;
    if (!raw)
        return empty;
    if (raw.powered === false || raw.paired === false ||
        (typeof raw.targetStatus === 'string' && raw.targetStatus !== 'ready'))
        return empty;
    const connected = requireConnected ? raw.connected === true : raw.connected !== false;
    if (!connected)
        return empty;
    const left = pct(raw.left);
    const right = pct(raw.right);
    const caseLevel = pct(raw.case);
    const singleRaw = pct(raw.budsBattery);
    const charging = Number.isInteger(raw.charging) && raw.charging >= 0 ? raw.charging : 0;
    const leftCharging = left !== null && Boolean(charging & 16);
    const rightCharging = right !== null && Boolean(charging & 4);
    const caseCharging = caseLevel !== null && Boolean(charging & 1);
    let mode = 'none';
    let single = null;
    if (left !== null || right !== null)
        mode = 'ears';
    else if (singleRaw !== null) {
        mode = 'single';
        single = singleRaw;
    } else if (caseLevel !== null)
        mode = 'case';
    return {
        connected: true,
        mode,
        left,
        right,
        case: caseLevel,
        single,
        leftCharging,
        rightCharging,
        caseCharging,
    };
}

export function budsBatteryAccessible(b, {
    leftLabel = 'left',
    rightLabel = 'right',
    caseLabel = 'case',
    budsLabel = 'Buds',
} = {}) {
    if (!b || !b.connected || b.mode === 'none')
        return '';
    const part = (name, value, charging) =>
        `${name} ${value} percent${charging ? ', charging' : ''}`;
    const parts = [];
    if (b.mode === 'ears') {
        parts.push(b.left === null ? `${leftLabel} unknown` : part(leftLabel, b.left, b.leftCharging));
        parts.push(b.right === null ? `${rightLabel} unknown` : part(rightLabel, b.right, b.rightCharging));
        if (b.case !== null)
            parts.push(part(caseLabel, b.case, b.caseCharging));
    } else if (b.mode === 'single') {
        parts.push(`${budsLabel} ${b.single} percent`);
        if (b.case !== null)
            parts.push(part(caseLabel, b.case, b.caseCharging));
    } else if (b.mode === 'case') {
        parts.push(part(caseLabel, b.case, b.caseCharging));
    }
    return parts.join(', ');
}

export function sanitizeText(value, fallback, limit = 48) {
    if (typeof value !== 'string')
        return fallback;
    const cleaned = value.slice(0, limit * 4).replace(UNSAFE_CHARS, ' ').replace(/\s+/g, ' ').trim();
    if (!cleaned)
        return fallback;
    if (cleaned.length <= limit)
        return cleaned;
    return `${cleaned.slice(0, limit - 1).trimEnd()}…`;
}

// Read state.galaxy defensively. Anything missing, out of range or of the wrong
// type becomes "unknown", and nothing about the phone is shown unless it is
// reachable now, so the top bar never repeats an old reading.
export function phoneState(state) {
    const raw = state && typeof state.galaxy === 'object' && state.galaxy ? state.galaxy : null;
    const g = raw ?? {};
    const status = raw ? STATUSES.includes(g.status) ? g.status : 'unavailable' : 'checking';
    const live = status === 'ready';
    const int = (value, max) => Number.isInteger(value) && value >= 0 && value <= max ? value : null;
    const network = live && typeof g.network === 'string' ? g.network.trim() : '';
    return {
        status,
        live,
        battery: live ? int(g.battery, 100) : null,
        charging: live && g.charging === true,
        batteryTime: live && g.batteryTime > 0 ? int(g.batteryTime, 14 * 24 * 3600) : null,
        reconnecting: !live && g.reconnecting === true,
        network: SAFE_NETWORK.test(network) ? network : '',
        signal: live ? int(g.signal, 4) : null,
        clipboardSend: bool(g.clipboardSend),
        clipboardReceive: bool(g.clipboardReceive),
        clipboardPush: live && g.clipboardPush === true,
        share: live && g.share === true,
        packet: g.packet === true,
        messages: g.messages === true,
        gallery: g.gallery === true,
        galleryMounted: live && g.galleryMounted === true,
        canUnmount: live && g.canUnmount === true,
        keyboard: g.keyboard === true,
        galleryBusy: g.galleryBusy === true,
        ring: live && g.ring === true,
        callPause: bool(g.callPause),
        ringVolume: RING.some(([id]) => id === g.ringVolume) ? g.ringVolume : null,
        talkPause: bool(g.talkPause),
        talkVolume: RING.some(([id]) => id === g.talkVolume) ? g.talkVolume : null,
        talkMic: bool(g.talkMic),
        batteryFull: bool(g.batteryFull),
        batteryLow: bool(g.batteryLow),
        laptopAlerts: bool(g.laptopAlerts),
        link: live && g.link === true,
        sent: typeof g.sent === 'string' && /^(clipboard|link):\d+$/.test(g.sent) ? g.sent : '',
        media: live ? phoneMedia(g.media) : null,
    };
}

// Read state.quickShare defensively.
export function shareState(state) {
    const s = state && typeof state.quickShare === 'object' && state.quickShare ? state.quickShare : {};
    return {
        packet: s.packet === true,
        phone: s.phone === true,
        receive: s.receive === true,
        ready: s.ready === true,
        name: sanitizeText(s.name, '', 24),
        // Kept exactly for the request; shown through fileName().
        screenshot: typeof s.screenshot === 'string' ? s.screenshot : '',
        download: typeof s.download === 'string' ? s.download : '',
        sent: typeof s.sent === 'string' && /^(choose|screenshot|download|copied):\d+$/.test(s.sent) ? s.sent : '',
    };
}

// A file name to show: no control characters, the ending kept because it says what it is.
export function fileName(name, limit = 38) {
    const clean = sanitizeText(name, '', 255);
    if (clean.length <= limit)
        return clean;
    const end = clean.slice(-12);
    return `${clean.slice(0, limit - 13).trimEnd()}…${end}`;
}

// The question before copied files are sent: every name, and the folder each is really in.
export function askToSend(paths, home) {
    const folder = path => {
        const at = path.slice(0, path.lastIndexOf('/')) || '/';
        const tidy = at === home || at.startsWith(`${home}/`) ? `~${at.slice(home.length)}` : at;
        const short = sanitizeText(tidy, '/', 400);
        return short.length > 36 ? `…${short.slice(-35)}` : short;
    };
    const names = paths.map(path => `• ${fileName(path.slice(path.lastIndexOf('/') + 1)) || '?'}`);
    const folders = paths.map(folder);
    const same = folders.every(f => f === folders[0]);
    return `Send ${paths.length === 1 ? 'this file' : `these ${paths.length} files`}` +
        `${same ? ` from ${folders[0]}` : ''}?\n${names.map((n, i) => same ? n : `${n} in ${folders[i]}`).join('\n')}`;
}

// What the clipboard holds, from its types alone: 'files', 'image' or ''.
export function copiedKind(types) {
    const has = type => Array.isArray(types) && types.includes(type);
    return has('text/uri-list') ? 'files' : has('image/png') ? 'image' : '';
}

// The addresses in a text/uri-list.
export function fileList(text) {
    return typeof text === 'string'
        ? text.split(/\r?\n/).map(line => line.trim()).filter(line => line && !line.startsWith('#')).slice(0, 101) : [];
}

export const STATUS_TEXT = {
    checking: ['Checking…', 'Looking for your phone.'],
    ready: ['Connected', ''],
    offline: ['Not reachable', 'Unlock the phone and keep it on the same Wi-Fi as this laptop.'],
    unpaired: ['Not paired', 'Pair the S26 Ultra in Zorin Connect to see it here.'],
    unavailable: ['Unavailable', 'Zorin Connect is not running on this laptop.'],
    ambiguous: ['Choose your phone', 'More than one phone is paired. Pick the S26 Ultra in phone settings.'],
};

// What the phone plays, or null.
function phoneMedia(m) {
    const title = sanitizeText(m?.title, '', 60);
    return title ? {title, artist: sanitizeText(m.artist, '', 60), playing: m.playing === true,
        toggle: m.toggle === true, next: m.next === true, previous: m.previous === true} : null;
}

function duration(seconds) {
    const minutes = Math.max(5, Math.round(seconds / 300) * 5);
    if (minutes < 60)
        return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    if (hours >= 48)
        return `${Math.round(hours / 24)} days`;
    const rest = Math.floor(minutes % 60 / 10) * 10;
    return hours < 10 && rest ? `${hours} h ${rest} min` : `${hours} h`;
}

// How long the phone's battery lasts, or takes to fill. Zorin Connect's own estimate.
export function phoneBatteryText(g) {
    if (g.battery === null)
        return '';
    if (g.charging) {
        return g.battery === 100 ? 'Fully charged'
            : g.batteryTime ? `Full in about ${duration(g.batteryTime)}` : 'Charging';
    }
    return g.batteryTime ? `About ${duration(g.batteryTime)} left` : g.battery <= 15 ? 'Low battery' : 'On battery';
}

// The one web address in copied text, or null.
export function webLink(text) {
    const link = typeof text === 'string' && text.length <= 4096 ? text.trim() : '';
    return link.length <= 2048 && /^https?:\/\/[^\s\/]+\S*$/i.test(link) ? link : null;
}

export function clipboardSummary(g) {
    const {clipboardSend: out, clipboardReceive: back} = g;
    if (out === null && back === null)
        return 'Unavailable';
    if (out && back)
        return 'On both ways · includes sensitive text';
    if (out)
        return 'Laptop → phone only · includes sensitive text';
    if (back)
        return 'Phone → laptop only';
    return 'Off';
}

// Read state.smartHome defensively. Keys, nonces and actions are validated against
// the smartthings.py contract, and stale pending confirmations are dropped unless
// status === 'ready'.
export function smartState(state) {
    const raw = state && typeof state.smartHome === 'object' && state.smartHome &&
        !Array.isArray(state.smartHome) ? state.smartHome : null;
    if (!raw)
        return {status: 'checking', devices: [], scenes: [], pending: null, message: '', pinned: []};
    const status = SMART_STATUSES.includes(raw.status) ? raw.status : 'error';
    const devices = [];
    const seenDevices = new Set();
    if (Array.isArray(raw.devices)) {
        for (const item of raw.devices) {
            if (!item || typeof item !== 'object' || Array.isArray(item))
                continue;
            if (typeof item.key !== 'string' || !SMART_KEY.test(item.key) || seenDevices.has(item.key))
                continue;
            seenDevices.add(item.key);
            devices.push({
                key: item.key,
                label: sanitizeText(item.label, 'Unnamed device', 48),
                switchable: item.switchable === true,
            });
            if (devices.length >= 300)
                break;
        }
    }
    const scenes = [];
    const seenScenes = new Set();
    if (Array.isArray(raw.scenes)) {
        for (const item of raw.scenes) {
            if (!item || typeof item !== 'object' || Array.isArray(item))
                continue;
            if (typeof item.key !== 'string' || !SMART_KEY.test(item.key) || seenScenes.has(item.key))
                continue;
            seenScenes.add(item.key);
            scenes.push({
                key: item.key,
                label: sanitizeText(item.label, 'Unnamed scene', 48),
            });
            if (scenes.length >= 150)
                break;
        }
    }
    let pending = null;
    if (status === 'ready' && raw.pending && typeof raw.pending === 'object' &&
        !Array.isArray(raw.pending) && typeof raw.pending.nonce === 'string' &&
        SMART_NONCE.test(raw.pending.nonce) && SMART_ACTIONS.includes(raw.pending.action)) {
        pending = {
            nonce: raw.pending.nonce,
            label: sanitizeText(raw.pending.label, 'Selected item', 48),
            action: raw.pending.action,
        };
    }
    const pinned = [];
    const seenPins = new Set();
    if (Array.isArray(raw.pinned)) {
        for (const entry of raw.pinned) {
            if (typeof entry !== 'string')
                continue;
            const label = sanitizeText(entry, '', 48);
            if (!label || seenPins.has(label))
                continue;
            seenPins.add(label);
            pinned.push(label);
            if (pinned.length >= 100)
                break;
        }
    }
    return {
        status,
        devices,
        scenes,
        pending,
        message: sanitizeText(raw.message, '', 160),
        pinned,
    };
}

export function smartActionVerb(action) {
    if (action === 'on')
        return 'Turn on';
    if (action === 'off')
        return 'Turn off';
    if (action === 'run')
        return 'Run';
    return 'Confirm';
}

export function smartStatusText(sh) {
    if (sh.status === 'checking')
        return 'Checking…';
    if (sh.status === 'missing')
        return 'CLI not installed';
    if (sh.status === 'signedOut')
        return 'Not connected';
    if (sh.status === 'idle')
        return 'Signed in · tap Refresh';
    if (sh.status === 'loading')
        return /browser/i.test(sh.message) ? 'Sign in in browser…' : 'Working…';
    if (sh.status === 'error')
        return 'Unavailable';
    const d = sh.devices.length;
    const s = sh.scenes.length;
    return `${d} ${d === 1 ? 'device' : 'devices'} · ${s} ${s === 1 ? 'scene' : 'scenes'}`;
}

export function paginate(items, page, pageSize) {
    const size = Math.max(1, Number.isInteger(pageSize) ? pageSize : 1);
    const total = Array.isArray(items) ? items.length : 0;
    const totalPages = Math.max(1, Math.ceil(total / size));
    const current = Math.min(Math.max(0, Number.isInteger(page) ? page : 0), totalPages - 1);
    const start = current * size;
    const end = Math.min(total, start + size);
    return {
        items: total ? items.slice(start, end) : [],
        page: current,
        totalPages,
        start,
        end,
        total,
    };
}

export function budsModel(state) {
    const raw = state && typeof state === 'object' && !Array.isArray(state) ? state : {};
    const full = sanitizeText(raw.model, DEFAULT_BUDS_MODEL, 32);
    const short = full.startsWith('Galaxy ') && full.length > 7 ? full.slice(7) : full;
    return {full, short};
}

// Parse an indexed option array (noiseOptions, eqOptions, ambientOptions) where null
// entries mark unsupported wire values and must keep subsequent indices aligned.
export function parseIndexedOptions(rawArray, maxLen = 16) {
    if (!Array.isArray(rawArray))
        return {slots: [], valid: []};
    const slots = [];
    const valid = [];
    const count = Math.min(rawArray.length, maxLen);
    for (let i = 0; i < count; i++) {
        const item = rawArray[i];
        if (typeof item === 'string') {
            const label = sanitizeText(item, '', 32);
            if (label) {
                const entry = {index: i, label};
                slots.push(entry);
                valid.push(entry);
                continue;
            }
        }
        slots.push(null);
    }
    return {slots, valid};
}

export function parseHoldOptions(rawArray) {
    if (!Array.isArray(rawArray))
        return [];
    const out = [];
    const seen = new Set();
    for (const item of rawArray) {
        if (!Array.isArray(item) || item.length !== 2)
            continue;
        const [id, rawLabel] = item;
        if (typeof id !== 'string' || !HOLD_ID.test(id) || id === 'other' || seen.has(id))
            continue;
        if (typeof rawLabel !== 'string')
            continue;
        const label = sanitizeText(rawLabel, '', 36);
        if (!label)
            continue;
        seen.add(id);
        out.push([id, label]);
        if (out.length >= 12)
            break;
    }
    return out;
}

export function noiseModeMeta(entry) {
    const label = entry?.label || '';
    const index = entry?.index;
    if (index === 0 || /\boff\b/i.test(label))
        return {index, label, shortLabel: 'Off', glyph: 'quiet'};
    if (index === 1 || /cancel|\banc\b/i.test(label))
        return {index, label, shortLabel: 'ANC', glyph: 'anc'};
    if (index === 2 || /\bambient\b/i.test(label))
        return {index, label, shortLabel: 'Ambient', glyph: 'ambient'};
    if (index === 3 || /\badaptive\b/i.test(label))
        return {index, label, shortLabel: 'Adaptive', glyph: 'adaptive'};
    return {index, label, shortLabel: sanitizeText(label, 'Mode', 12), glyph: 'tune'};
}

// Samsung's order, from doing nothing to blocking the most. Unknown modes go last.
const NOISE_ORDER = ['quiet', 'ambient', 'adaptive', 'anc'];
export function orderedNoise(options) {
    const rank = option => (NOISE_ORDER.indexOf(noiseModeMeta(option).glyph) + 1) || NOISE_ORDER.length + 1;
    return [...options].sort((a, b) => rank(a) - rank(b));
}

// Resolve targetStatus ('ready', 'unpaired', 'ambiguous', 'unavailable') together
// with legacy powered/paired/connected/ready/busy fields.
export function budsTargetState(state) {
    const raw = state && typeof state === 'object' && !Array.isArray(state) ? state : {};
    const model = budsModel(raw);
    const hasTargetStatus = typeof raw.targetStatus === 'string';
    const targetStatus = hasTargetStatus
        ? (BUDS_TARGET_STATUSES.includes(raw.targetStatus) ? raw.targetStatus : 'unavailable')
        : null;
    const powered = typeof raw.powered === 'boolean' ? raw.powered : null;
    const paired = typeof raw.paired === 'boolean' ? raw.paired
        : targetStatus === 'ready' ? true
            : targetStatus === 'unpaired' ? false
                : null;
    const busy = raw.busy === 'connect' || raw.busy === 'disconnect'
        ? raw.busy
        : (typeof raw.busy === 'string' && raw.busy ? 'busy' : '');
    const known = powered !== null || targetStatus !== null;

    if (!known) {
        return {
            model,
            targetStatus: null,
            known: false,
            powered: null,
            paired: null,
            connected: false,
            ready: false,
            busy,
            phase: 'checking',
            status: 'Checking Bluetooth…',
            overviewStatus: 'checking…',
            cardStatus: 'Checking…',
            needsBluetooth: false,
            canConnect: false,
        };
    }
    if (powered === false) {
        return {
            model,
            targetStatus: targetStatus ?? 'unavailable',
            known: true,
            powered: false,
            paired,
            connected: false,
            ready: false,
            busy,
            phase: 'off',
            status: 'Bluetooth is off',
            overviewStatus: 'Bluetooth off',
            cardStatus: 'Bluetooth off',
            needsBluetooth: true,
            canConnect: false,
        };
    }
    if (targetStatus === 'unavailable') {
        return {
            model,
            targetStatus,
            known: true,
            powered,
            paired,
            connected: false,
            ready: false,
            busy,
            phase: 'unavailable',
            status: 'Unavailable',
            overviewStatus: 'unavailable',
            cardStatus: 'Unavailable',
            needsBluetooth: true,
            canConnect: false,
        };
    }
    if (targetStatus === 'ambiguous') {
        return {
            model,
            targetStatus,
            known: true,
            powered,
            paired,
            connected: false,
            ready: false,
            busy,
            phase: 'ambiguous',
            status: 'Multiple Buds paired',
            overviewStatus: 'choose in Bluetooth',
            cardStatus: 'Multiple paired',
            needsBluetooth: true,
            canConnect: false,
        };
    }
    if (targetStatus === 'unpaired' || paired === false) {
        return {
            model,
            targetStatus: targetStatus ?? 'unpaired',
            known: true,
            powered,
            paired: false,
            connected: false,
            ready: false,
            busy,
            phase: 'unpaired',
            status: `Pair ${model.full}`,
            overviewStatus: 'not paired',
            cardStatus: 'Pair in Bluetooth',
            needsBluetooth: true,
            canConnect: false,
        };
    }

    const connected = raw.connected === true;
    const ready = connected && raw.ready === true;
    const phase = busy === 'connect' ? 'connecting'
        : busy === 'disconnect' ? 'disconnecting'
            : connected ? 'connected' : 'disconnected';
    const status = busy === 'connect' ? 'Connecting…'
        : busy === 'disconnect' ? 'Disconnecting…'
            : connected ? 'Connected' : 'Not connected';
    return {
        model,
        targetStatus: targetStatus ?? 'ready',
        known: true,
        powered,
        paired: true,
        connected,
        ready,
        busy,
        phase,
        status,
        overviewStatus: status.toLowerCase(),
        cardStatus: status,
        needsBluetooth: false,
        canConnect: true,
    };
}

// Read Buds4 Pro control values and offered option arrays defensively.
// Any field that is null, missing, out of bounds, or points to a null option slot
// is hidden and never written; old edge double-tap volume is never offered.
export function budsControlsState(state) {
    const raw = state && typeof state === 'object' && !Array.isArray(state) ? state : {};
    const target = budsTargetState(raw);
    const ready = target.ready;
    const installed = raw.installed === true;
    const auto = installed && raw.auto === true;
    const canRetry = installed && raw.canRetry === true;

    const noiseParsed = parseIndexedOptions(raw.noiseOptions);
    const noise = ready && Number.isInteger(raw.noise) && raw.noise >= 0 &&
        raw.noise < noiseParsed.slots.length && noiseParsed.slots[raw.noise] !== null
        ? raw.noise : null;
    const noiseOptions = ready && noise !== null ? noiseParsed.valid : [];
    const noiseLabel = noise !== null ? noiseParsed.slots[noise].label : null;
    const noiseIsAmbient = noise !== null && (noise === 2 || /\bambient\b/i.test(noiseLabel));

    const ambientParsed = parseIndexedOptions(raw.ambientOptions);
    const ambient = ready && noiseIsAmbient && Number.isInteger(raw.ambient) && raw.ambient >= 0 &&
        raw.ambient < ambientParsed.slots.length && ambientParsed.slots[raw.ambient] !== null
        ? raw.ambient : null;
    const ambientOptions = ambient !== null ? ambientParsed.valid : [];

    const eqParsed = parseIndexedOptions(raw.eqOptions);
    const eq = ready && Number.isInteger(raw.eq) && raw.eq >= 0 &&
        raw.eq < eqParsed.slots.length && eqParsed.slots[raw.eq] !== null
        ? raw.eq : null;
    const eqOptions = eq !== null ? eqParsed.valid : [];
    const eqLabel = eq !== null ? eqParsed.slots[eq].label : null;

    const touch = !ready ? null
        : raw.touch === 1 || raw.touch === true ? 1
            : raw.touch === 0 || raw.touch === false ? 0
                : null;

    const holdOptions = ready ? parseHoldOptions(raw.holdOptions) : [];
    const holdMap = new Map(holdOptions);
    const readHold = v => ready && holdOptions.length > 0 && typeof v === 'string' &&
        (holdMap.has(v) || v === 'other') ? v : null;
    const holdL = readHold(raw.holdL);
    const holdR = readHold(raw.holdR);
    const holdGesture = ready && typeof raw.holdGesture === 'boolean' ? raw.holdGesture : null;
    const swipeVolume = ready && typeof raw.swipeVolume === 'boolean' ? raw.swipeVolume : null;
    const holdGestureReadOnly = ready && typeof raw.holdGestureReadOnly === 'boolean' ? raw.holdGestureReadOnly : null;
    const swipeVolumeReadOnly = ready && typeof raw.swipeVolumeReadOnly === 'boolean' ? raw.swipeVolumeReadOnly : null;

    return {
        target,
        installed,
        auto,
        canRetry,
        noise,
        noiseOptions,
        noiseLabel,
        noiseIsAmbient,
        noiseAvailable: noise !== null && noiseOptions.length > 0,
        ambient,
        ambientOptions,
        ambientAvailable: ambient !== null && ambientOptions.length > 0,
        eq,
        eqOptions,
        eqLabel,
        eqAvailable: eq !== null && eqOptions.length > 0,
        touch,
        touchAvailable: touch !== null,
        holdOptions,
        holdL,
        holdR,
        holdGesture,
        swipeVolume,
        holdGestureReadOnly,
        swipeVolumeReadOnly,
    };
}
