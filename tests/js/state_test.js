// SPDX-License-Identifier: GPL-3.0-or-later
// Run with: gjs -m tests/js/state_test.js. Prints "ok N" or throws.
import {ACCENT_THEMES, DEFAULT_BUDS_MODEL, RING, SMART_STATUSES, STATUSES, STATUS_TEXT, accentTheme,
    budsBatteryAccessible, budsBatteryState, budsControlsState, budsModel, budsTargetState, clipboardSummary,
    isDarkTheme, noiseModeMeta, paginate, parseHoldOptions, parseIndexedOptions, phoneBatteryText, phoneState,
    askToSend, copiedKind, fileList, fileName, shareState, sanitizeText, smartActionVerb, smartState, smartStatusText, webLink} from '../../galaxy-buds@seuil.local/state.js';

let checks = 0;
function eq(actual, expected, what) {
    checks++;
    const a = JSON.stringify(actual), e = JSON.stringify(expected);
    if (a !== e)
        throw new Error(`${what}: expected ${e}, got ${a}`);
}

const healthy = {status: 'ready', battery: 82, charging: true, network: 'LTE', signal: 3,
    clipboardSend: true, clipboardReceive: false, clipboardPush: true, share: true,
    packet: true, messages: true, gallery: true, galleryMounted: true, canUnmount: true,
    keyboard: true, galleryBusy: false, callPause: true, ringVolume: 'mute',
    talkPause: false, talkVolume: 'lower', talkMic: true};

let g = phoneState({galaxy: healthy});
eq([g.status, g.live, g.battery, g.charging, g.network, g.signal], ['ready', true, 82, true, 'LTE', 3], 'healthy');
eq([g.clipboardSend, g.clipboardReceive, g.ringVolume, g.callPause], [true, false, 'mute', true], 'settings');
eq([g.clipboardPush, g.share, g.galleryMounted, g.canUnmount, g.talkPause, g.talkVolume, g.talkMic],
    [true, true, true, true, false, 'lower', true], 'extended phone settings');
const gOff = phoneState({galaxy: {...healthy, status: 'offline'}});
eq([gOff.clipboardPush, gOff.share, gOff.galleryMounted, gOff.canUnmount, gOff.talkPause, gOff.talkVolume, gOff.talkMic],
    [false, false, false, false, false, 'lower', true], 'extended phone offline');
const gBad = phoneState({galaxy: {...healthy, clipboardPush: 1, share: 'yes', galleryMounted: 1,
    canUnmount: 'yes', talkPause: 0, talkVolume: 'loud', talkMic: 'on'}});
eq([gBad.clipboardPush, gBad.share, gBad.galleryMounted, gBad.canUnmount, gBad.talkPause, gBad.talkVolume, gBad.talkMic],
    [false, false, false, false, null, null, null], 'extended phone strict types');
// Older helper omitting extended fields hides all new rows and sections cleanly.
const gLegacy = phoneState({galaxy: {status: 'ready', battery: 82, charging: true, network: 'LTE', signal: 3,
    clipboardSend: true, clipboardReceive: true, packet: true, messages: true, gallery: true,
    keyboard: true, galleryBusy: false, callPause: true, ringVolume: 'lower'}});
eq([gLegacy.clipboardPush, gLegacy.share, gLegacy.galleryMounted, gLegacy.canUnmount,
    gLegacy.talkPause, gLegacy.talkVolume, gLegacy.talkMic],
    [false, false, false, false, null, null, null], 'legacy helper omits extended fields');

// Missing galaxy: still checking, nothing shown, nothing configurable.
g = phoneState({});
eq([g.status, g.live, g.battery, g.network, g.signal, g.clipboardSend, g.packet],
    ['checking', false, null, '', null, null, false], 'absent galaxy');
eq(phoneState(null).status, 'checking', 'null state');
eq(phoneState({galaxy: null}).status, 'checking', 'null galaxy');
eq(phoneState({galaxy: 'ready'}).status, 'checking', 'string galaxy');

// Offline or any other status never repeats an old reading.
for (const status of STATUSES.filter(s => s !== 'ready')) {
    g = phoneState({galaxy: {...healthy, status}});
    eq([g.live, g.battery, g.charging, g.network, g.signal], [false, null, false, '', null], `stale ${status}`);
    eq(STATUS_TEXT[status].length, 2, `text for ${status}`);
}
eq(phoneState({galaxy: {...healthy, status: 'weird'}}).status, 'unavailable', 'unknown status');

// Battery only: no network, no signal.
g = phoneState({galaxy: {...healthy, network: '', signal: null}});
eq([g.battery, g.network, g.signal], [82, '', null], 'battery only');

// Out-of-range and wrong types are dropped, never clamped or guessed.
for (const [battery, signal] of [[101, 5], [-1, -1], [50.5, 2.5], ['80', '3'], [null, null], [true, true]]) {
    g = phoneState({galaxy: {...healthy, battery, signal}});
    eq([g.battery, g.signal], [null, null], `range ${battery}/${signal}`);
}
eq(phoneState({galaxy: {...healthy, battery: 0, signal: 0}}).signal, 0, 'zero signal is real');
eq(phoneState({galaxy: {...healthy, battery: 100}}).battery, 100, 'full battery');
eq(phoneState({galaxy: {...healthy, charging: 'yes'}}).charging, false, 'charging must be true');

// Network text is a short safe label or nothing: no markup, paths or long strings.
for (const network of ['<b>LTE</b>', '../icons/x', 'LTE\nx', 'A very long network name', 'icon-name-symbolic', 5, {}])
    eq(phoneState({galaxy: {...healthy, network}}).network, '', `unsafe network ${JSON.stringify(network)}`);
for (const network of ['LTE', '5G', 'LTE+', '5G UC', 'HSPA+', 'EDGE', ' 4G '])
    eq(phoneState({galaxy: {...healthy, network}}).network, network.trim(), `network ${network}`);

// Settings keep null when unknown, and only accept the documented values.
g = phoneState({galaxy: {...healthy, clipboardSend: 1, clipboardReceive: 'on', callPause: 0, ringVolume: 'loud'}});
eq([g.clipboardSend, g.clipboardReceive, g.callPause, g.ringVolume], [null, null, null, null], 'strict settings');
for (const [id] of RING)
    eq(phoneState({galaxy: {...healthy, ringVolume: id}}).ringVolume, id, `ring ${id}`);
eq(phoneState({galaxy: {...healthy, status: 'offline'}}).clipboardSend, true,
    'clipboard settings stay visible offline so they can be turned off');

// Clipboard summary names the scope, including sensitive text.
const clip = (s, r) => clipboardSummary({clipboardSend: s, clipboardReceive: r});
eq(clip(null, null), 'Unavailable', 'clip unknown');
eq(clip(true, true), 'On both ways · includes sensitive text', 'clip both');
eq(clip(true, false), 'Laptop → phone only · includes sensitive text', 'clip send');
eq(clip(false, true), 'Phone → laptop only', 'clip receive');
eq(clip(false, false), 'Off', 'clip off');
eq(clip(false, null), 'Off', 'clip partly unknown');

// Ring capability requires both ready status and strict ring === true.
eq(phoneState({galaxy: {...healthy, ring: true}}).ring, true, 'ring ready');
eq(phoneState({galaxy: {...healthy, status: 'offline', ring: true}}).ring, false, 'ring offline');
for (const badRing of [false, null, undefined, 1, 'true'])
    eq(phoneState({galaxy: {...healthy, ring: badRing}}).ring, false, `ring ${JSON.stringify(badRing)}`);

// SmartThings state contract and sanitization.
eq(smartState({}), {status: 'checking', devices: [], scenes: [], pending: null, message: '', pinned: []}, 'missing smartHome');
eq(smartState({smartHome: []}), {status: 'checking', devices: [], scenes: [], pending: null, message: '', pinned: []}, 'array smartHome');
eq(smartState({smartHome: {status: 'weird'}}).status, 'error', 'unknown smartHome status');
for (const s of SMART_STATUSES)
    eq(smartState({smartHome: {status: s}}).status, s, `smart status ${s}`);

const k1 = 'AbCdEfGhIjKlMnOp12';
const k2 = 'AbCdEfGhIjKlMnOp34';
const k3 = 'AbCdEfGhIjKlMnOp56';
const nonce = 'n'.repeat(24);
const sh = smartState({
    smartHome: {
        status: 'ready',
        devices: [
            {key: k1, label: 'Hall\nLight\u202e', switchable: true},
            {key: k2, label: 'Hall Light', switchable: false}, // duplicate label, distinct key
            {key: k1, label: 'Duplicate key dropped', switchable: true},
            {key: 'bad', label: 'Bad key dropped', switchable: true},
            {key: k3, label: 'A'.repeat(60), switchable: 'yes'},
        ],
        scenes: [
            {key: k1, label: '  Good\tNight  '},
            {key: 'short', label: 'Bad scene'},
        ],
        pending: {nonce, label: 'Hall\nLight\u200f', action: 'on'},
        message: 'Done.\u0007',
    },
});
eq(sh.devices.length, 3, 'valid deduped devices');
eq(sh.devices[0], {key: k1, label: 'Hall Light', switchable: true}, 'sanitized device 1');
eq(sh.devices[1], {key: k2, label: 'Hall Light', switchable: false}, 'duplicate label device 2');
eq(sh.devices[2].label.length, 48, 'long label capped at 48');
eq(sh.devices[2].label.endsWith('…'), true, 'long label ellipsis');
eq(sh.devices[2].switchable, false, 'switchable strict bool');
eq(sh.scenes, [{key: k1, label: 'Good Night'}], 'valid scene');
eq(sh.pending, {nonce, label: 'Hall Light', action: 'on'}, 'valid pending');
eq(sh.message, 'Done.', 'sanitized message');
eq(smartState({smartHome: {status: 'ready', pinned: ['Hall\nLight\u202e', 'Hall Light', '', 42, 'Desk Plug']}}).pinned,
    ['Hall Light', 'Desk Plug'], 'sanitized deduped pinned');

// Stale pending is dropped whenever status !== 'ready' or nonce/action invalid.
for (const s of SMART_STATUSES.filter(x => x !== 'ready')) {
    const stale = smartState({smartHome: {status: s, pending: {nonce, label: 'Hall Light', action: 'on'}}});
    eq(stale.pending, null, `stale pending dropped in ${s}`);
}
eq(smartState({smartHome: {status: 'ready', pending: {nonce: 'short', label: 'X', action: 'on'}}}).pending, null, 'bad nonce');
eq(smartState({smartHome: {status: 'ready', pending: {nonce, label: 'X', action: 'delete'}}}).pending, null, 'bad action');

// Helpers: sanitizeText, smartActionVerb, smartStatusText, paginate.
eq(sanitizeText('', 'Fallback', 48), 'Fallback', 'empty fallback');
eq(smartActionVerb('on'), 'Turn on', 'verb on');
eq(smartActionVerb('off'), 'Turn off', 'verb off');
eq(smartActionVerb('run'), 'Run', 'verb run');
eq(smartStatusText(sh), '3 devices · 1 scene', 'status summary');
eq(smartStatusText(smartState({smartHome: {status: 'loading', message: 'Sign in to SmartThings in your browser…'}})),
    'Sign in in browser…', 'browser loading text');
eq(paginate([], 3, 5), {items: [], page: 0, totalPages: 1, start: 0, end: 0, total: 0}, 'paginate empty');
eq(paginate([1, 2, 3, 4, 5, 6, 7], 5, 5), {items: [6, 7], page: 1, totalPages: 2, start: 5, end: 7, total: 7},
    'paginate clamp');

// Buds battery state and fallback single reading (budsBattery).
const bEars = budsBatteryState({connected: true, left: 88, right: 93, case: 62, charging: 1, budsBattery: 86});
eq(bEars, {
    connected: true, mode: 'ears', left: 88, right: 93, case: 62, single: null,
    leftCharging: false, rightCharging: false, caseCharging: true,
}, 'ears preferred over budsBattery');
eq(budsBatteryAccessible(bEars), 'left 88 percent, right 93 percent, case 62 percent, charging', 'ears accessible');

const bSingle = budsBatteryState({connected: true, left: null, right: null, case: null, charging: 21, budsBattery: 86});
eq(bSingle, {
    connected: true, mode: 'single', left: null, right: null, case: null, single: 86,
    leftCharging: false, rightCharging: false, caseCharging: false,
}, 'single reading ignores charging bitmask');
eq(budsBatteryAccessible(bSingle), 'Buds 86 percent', 'single accessible');

const bSingleCase = budsBatteryState({connected: true, left: null, right: null, case: 40, charging: 1, budsBattery: 0});
eq(bSingleCase, {
    connected: true, mode: 'single', left: null, right: null, case: 40, single: 0,
    leftCharging: false, rightCharging: false, caseCharging: true,
}, 'zero budsBattery with independent charging case');
eq(budsBatteryAccessible(bSingleCase), 'Buds 0 percent, case 40 percent, charging', 'single 0% + case accessible');

const bZeroEars = budsBatteryState({connected: true, left: 0, right: null, case: 0, charging: 16});
eq([bZeroEars.mode, bZeroEars.left, bZeroEars.right, bZeroEars.case, bZeroEars.leftCharging],
    ['ears', 0, null, 0, true], 'zero left/case preserved');
eq(budsBatteryAccessible(bZeroEars), 'left 0 percent, charging, right unknown, case 0 percent', 'zero ears accessible');

const bCaseOnly = budsBatteryState({connected: true, left: null, right: null, case: 55, charging: 0, budsBattery: null});
eq(bCaseOnly.mode, 'case', 'case only mode');
eq(budsBatteryAccessible(bCaseOnly), 'case 55 percent', 'case only accessible');

const bNone = budsBatteryState({connected: true, left: null, right: null, case: null, budsBattery: null});
eq(bNone.mode, 'none', 'connected no battery');
eq(budsBatteryAccessible(bNone), '', 'no battery accessible');

// Disconnected hides stale readings.
const bDisc = budsBatteryState({connected: false, left: 88, right: 93, case: 62, charging: 1, budsBattery: 86});
eq([bDisc.connected, bDisc.mode, bDisc.left, bDisc.right, bDisc.case, bDisc.single],
    [false, 'none', null, null, null, null], 'disconnected hides stale');

// Popup payload omits connected; hidden only when connected === false.
eq(budsBatteryState({budsBattery: 75}, {requireConnected: false}).mode, 'single', 'popup single');
eq(budsBatteryState({connected: false, budsBattery: 75}, {requireConnected: false}).connected, false, 'popup disconnected');

// Bad types and out-of-range values are rejected.
for (const bad of [-1, 101, 86.5, '86', true, false, null, undefined, NaN]) {
    const res = budsBatteryState({connected: true, left: bad, right: bad, case: bad, budsBattery: bad, charging: bad});
    eq([res.mode, res.left, res.right, res.case, res.single, res.caseCharging],
        ['none', null, null, null, null, false], `bad buds battery ${String(bad)}`);
}

// S26 battery stays independent of Buds fallback battery.
const s26AndBuds = {galaxy: healthy, connected: true, left: null, right: null, budsBattery: 86};
eq(phoneState(s26AndBuds).battery, 82, 'S26 battery independent');
eq(budsBatteryState({galaxy: {...healthy, status: 'offline'}, connected: true, budsBattery: 86}).single, 86,
    'Buds fallback independent of offline S26');

// Phantom battery readings are suppressed when targetStatus != ready, unpaired, or BT off.
for (const badTarget of ['unpaired', 'ambiguous', 'unavailable', 'weird']) {
    const blocked = budsBatteryState({targetStatus: badTarget, powered: true, paired: true, connected: true, left: 88, budsBattery: 80});
    eq([blocked.connected, blocked.mode], [false, 'none'], `battery suppressed for targetStatus=${badTarget}`);
}
eq(budsBatteryState({powered: false, paired: true, connected: true, left: 88}).mode, 'none', 'battery suppressed when powered=false');
eq(budsBatteryState({powered: true, paired: false, connected: true, left: 88}).mode, 'none', 'battery suppressed when paired=false');

// Buds4 Pro model and targetStatus contract.
eq(budsModel({}), {full: DEFAULT_BUDS_MODEL, short: 'Buds4 Pro'}, 'default model');
eq(budsModel({model: 'Galaxy Buds4 Pro\n\u202e'}), {full: 'Galaxy Buds4 Pro', short: 'Buds4 Pro'}, 'sanitized model');

eq(budsTargetState({}).phase, 'checking', 'initial checking target');
eq(budsTargetState({powered: false, targetStatus: 'ready'}).phase, 'off', 'powered=false wins');
const tUnpaired = budsTargetState({powered: true, paired: false, targetStatus: 'unpaired'});
eq([tUnpaired.phase, tUnpaired.status, tUnpaired.overviewStatus, tUnpaired.cardStatus, tUnpaired.needsBluetooth, tUnpaired.canConnect],
    ['unpaired', 'Pair Galaxy Buds4 Pro', 'not paired', 'Pair in Bluetooth', true, false], 'unpaired target');
const tAmbig = budsTargetState({powered: true, targetStatus: 'ambiguous'});
eq([tAmbig.phase, tAmbig.needsBluetooth, tAmbig.canConnect], ['ambiguous', true, false], 'ambiguous target');
const tUnavail = budsTargetState({powered: true, targetStatus: 'unavailable'});
eq([tUnavail.phase, tUnavail.needsBluetooth, tUnavail.canConnect], ['unavailable', true, false], 'unavailable target');
eq(budsTargetState({powered: true, targetStatus: 'weird'}).phase, 'unavailable', 'unknown targetStatus fails closed');
const tReadyDisc = budsTargetState({powered: true, targetStatus: 'ready', connected: false});
eq([tReadyDisc.phase, tReadyDisc.canConnect, tReadyDisc.needsBluetooth, tReadyDisc.paired],
    ['disconnected', true, false, true], 'ready disconnected');
const tReadyConn = budsTargetState({powered: true, paired: true, targetStatus: 'ready', connected: true, ready: true});
eq([tReadyConn.phase, tReadyConn.ready, tReadyConn.canConnect], ['connected', true, true], 'ready connected');

// Adaptive indexed option arrays (noiseOptions, eqOptions, ambientOptions) with null slots.
const sparse = parseIndexedOptions([null, 'Noise cancelling', null, 'Adaptive']);
eq(sparse.slots.length, 4, 'sparse length preserved');
eq(sparse.slots[0], null, 'sparse null kept');
eq(sparse.valid, [{index: 1, label: 'Noise cancelling'}, {index: 3, label: 'Adaptive'}], 'sparse valid wire indices');
eq(noiseModeMeta({index: 3, label: 'Adaptive'}),
    {index: 3, label: 'Adaptive', shortLabel: 'Adaptive', glyph: 'adaptive'}, 'adaptive noise meta');

// Buds4 Pro production contract: 4 noise modes (Adaptive), 5 ambient levels, 6 EQ,
// 3 holdOptions (noise/assistant/spotify) with writable holdL/holdR, touch=null,
// read-only bool swipeVolumeReadOnly and holdGestureReadOnly, no edgeVolume.
const buds4Prod = {
    model: 'Galaxy Buds4 Pro',
    targetStatus: 'ready',
    powered: true,
    paired: true,
    connected: true,
    ready: true,
    installed: true,
    auto: false,
    canRetry: false,
    noise: 3,
    noiseOptions: ['Off', 'Noise cancelling', 'Ambient sound', 'Adaptive'],
    ambient: 2,
    ambientOptions: ['Level 1', 'Level 2', 'Level 3', 'Level 4', 'Level 5'],
    eq: 3,
    eqOptions: ['Normal', 'Bass boost', 'Soft', 'Dynamic', 'Clear', 'Treble boost', null],
    touch: null,
    holdL: 'noise',
    holdR: 'spotify',
    holdOptions: [['noise', 'Switch noise controls'], ['assistant', 'Voice assistant'], ['spotify', 'Spotify']],
    holdGesture: null,
    swipeVolume: null,
    holdGestureReadOnly: false,
    swipeVolumeReadOnly: true,
    edgeVolume: true,
};
const cProd = budsControlsState(buds4Prod);
eq([cProd.noise, cProd.noiseAvailable, cProd.noiseOptions.length, cProd.noiseIsAmbient, cProd.ambientAvailable],
    [3, true, 4, false, false], 'adaptive noise active, ambient hidden');
eq([cProd.eq, cProd.eqAvailable, cProd.eqLabel, cProd.eqOptions.length],
    [3, true, 'Dynamic', 6], 'eq offered without custom');
eq([cProd.touch, cProd.touchAvailable, cProd.holdL, cProd.holdR, cProd.holdOptions.length],
    [null, false, 'noise', 'spotify', 3], 'touch absent, real holdL/holdR assignments');
eq([cProd.holdGesture, cProd.swipeVolume, cProd.holdGestureReadOnly, cProd.swipeVolumeReadOnly],
    [null, null, false, true], 'read-only gesture booleans preserved');
eq('edgeVolume' in cProd, false, 'edgeVolume never offered for Buds4 Pro');
eq([budsControlsState({...buds4Prod, swipeVolumeReadOnly: 1, holdGestureReadOnly: 'yes'}).swipeVolumeReadOnly,
    budsControlsState({...buds4Prod, connected: false}).holdGestureReadOnly],
[null, null], 'non-bool or disconnected read-only gesture flags rejected');

const buds4Full = buds4Prod;

// Ambient options visible only when noise mode is Ambient sound and ambient is valid.
const cAmbient = budsControlsState({...buds4Full, noise: 2, ambient: 4});
eq([cAmbient.noiseIsAmbient, cAmbient.ambientAvailable, cAmbient.ambient, cAmbient.ambientOptions.length],
    [true, true, 4, 5], 'ambient level 5 available when noise=2');
eq(budsControlsState({...buds4Full, noise: 2, ambient: null}).ambientAvailable, false, 'null ambient hidden');

// Custom/null EQ slot is blocked and hidden when unoffered.
eq(budsControlsState({...buds4Full, eq: 6}).eqAvailable, false, 'null EQ slot blocked');
eq(budsControlsState({...buds4Full, eq: 9}).eqAvailable, false, 'out-of-range EQ blocked');
eq(budsControlsState({...buds4Full, eqOptions: null}).eqAvailable, false, 'missing eqOptions blocked');
eq(budsControlsState({...buds4Full, noise: null}).noiseAvailable, false, 'null noise hidden');
eq(budsControlsState({...buds4Full, noise: 0, noiseOptions: [null, 'Noise cancelling']}).noiseAvailable,
    false, 'null noise slot blocked');

// Touch and swipeVolume type safety.
eq([budsControlsState({...buds4Full, touch: 1}).touch, budsControlsState({...buds4Full, touch: 0}).touch],
    [1, 0], 'touch 0/1 supported when provided');
eq(budsControlsState({...buds4Full, touch: 2}).touchAvailable, false, 'invalid touch hidden');
eq(budsControlsState({...buds4Full, swipeVolume: 1}).swipeVolume, null, 'non-bool swipeVolume rejected');

// holdOptions sanitization and holdL/holdR validation.
eq(parseHoldOptions([['other', 'Other'], ['noise', 'Switch noise\n'], ['bad id', 'X'], ['spotify', 'Spotify'], ['noise', 'Dup']]),
    [['noise', 'Switch noise'], ['spotify', 'Spotify']], 'holdOptions strips other/bad/dup');
const cHold = budsControlsState({
    ...buds4Full,
    holdGesture: true,
    holdOptions: [['noise', 'Switch noise controls'], ['assistant', 'Voice assistant']],
    holdL: 'other',
    holdR: 'bogus',
});
eq([cHold.holdGesture, cHold.holdL, cHold.holdR], [true, 'other', null], 'holdL other kept when options exist, bogus dropped');

// installed=false suppresses auto & canRetry.
const cNoAuto = budsControlsState({...buds4Full, installed: false, auto: true, canRetry: true});
eq([cNoAuto.installed, cNoAuto.auto, cNoAuto.canRetry], [false, false, false], 'auto suppressed when installed=false');

// Battery time, link sharing, confirmations and the phone's music.
const more = {...healthy, batteryTime: 5400, link: true, sent: 'link:4', reconnecting: true, batteryFull: true,
    batteryLow: 0, laptopAlerts: false, media: {title: ' Song\n', artist: 7, playing: true, next: 1, toggle: true}};
g = phoneState({galaxy: more});
eq([g.batteryTime, g.link, g.sent, g.reconnecting, g.batteryFull, g.batteryLow, g.laptopAlerts],
    [5400, true, 'link:4', false, true, null, false], 'more phone fields');
eq(g.media, {title: 'Song', artist: '', playing: true, toggle: true, next: false, previous: false}, 'media');
g = phoneState({galaxy: {...more, status: 'offline'}});
eq([g.batteryTime, g.link, g.reconnecting, g.media, g.batteryFull], [null, false, true, null, true], 'offline extras');
for (const media of [null, 'x', {}, {title: 5}, {title: '  '}])
    eq(phoneState({galaxy: {...more, media}}).media, null, `no media ${JSON.stringify(media)}`);
for (const sent of ['photo:1', 'link:', 5, null, 'link:1x'])
    eq(phoneState({galaxy: {...more, sent}}).sent, '', `odd confirmation ${sent}`);
for (const batteryTime of [0, -5, 1.5, '60', 1e9])
    eq(phoneState({galaxy: {...more, batteryTime}}).batteryTime, null, `odd time ${batteryTime}`);
for (const [battery, charging, batteryTime, text] of [
    [82, false, 46740, 'About 13 h left'], [60, false, 34500, 'About 9 h 30 min left'], [40, false, 9000, 'About 2 h 30 min left'],
    [20, false, 1500, 'About 25 min left'], [9, false, null, 'Low battery'], [50, false, null, 'On battery'],
    [90, false, 200000, 'About 2 days left'], [99, false, 3590, 'About 1 h left'],
    [82, true, 2400, 'Full in about 40 min'], [82, true, null, 'Charging'], [100, true, null, 'Fully charged'],
    [null, false, 600, '']])
    eq(phoneBatteryText({battery, charging, batteryTime}), text, text || 'no battery');
eq(webLink('  https://example.com/a?b=c \n'), 'https://example.com/a?b=c', 'copied link');
eq(webLink('HTTP://example.com'), 'HTTP://example.com', 'link in capitals');
for (const text of [null, '', 'example.com', 'see https://example.com', 'https://a.b https://c.d', 'file:///etc/passwd',
    'https:///x', `https://a.b/${'x'.repeat(2048)}`])
    eq(webLink(text), null, `not a link ${String(text).slice(0, 30)}`);

// Theme detection for Zorin and GNOME accent colors (light and dark).
eq(ACCENT_THEMES, ['blue', 'brown', 'green', 'grey', 'orange', 'purple', 'red', 'yellow'], 'accent theme list');
for (const name of ACCENT_THEMES) {
    const cap = name[0].toUpperCase() + name.slice(1);
    eq(accentTheme(`Zorin${cap}-Dark`, ''), name, `Zorin ${cap} dark`);
    eq(accentTheme(`Zorin${cap}-Light`, ''), name, `Zorin ${cap} light`);
    eq(accentTheme(`zorin${name}`, ''), name, `Zorin ${name} bare lowercase`);
}
eq(accentTheme('ZorinGreen-Light', 'red'), 'green', 'user-theme wins over GNOME accent');
eq(accentTheme('', 'teal'), 'green', 'GNOME teal maps to green');
eq(accentTheme('', 'slate'), 'grey', 'GNOME slate maps to grey');
eq(accentTheme('', 'pink'), 'red', 'GNOME pink maps to red');
eq(accentTheme('Adwaita', 'purple'), 'purple', 'non-Zorin theme falls back to GNOME accent');
eq(accentTheme('Adwaita', 'unknown'), '', 'unknown theme and accent return empty');
eq(accentTheme(null, undefined), '', 'missing theme values return empty');
eq(isDarkTheme('ZorinBlue-Light', 'prefer-dark'), false, 'Zorin light suffix wins');
eq(isDarkTheme('ZorinBlue-Dark', 'prefer-light'), true, 'Zorin dark suffix wins');
eq(isDarkTheme('', 'prefer-light'), false, 'GNOME prefer-light');
eq(isDarkTheme('', 'prefer-dark'), true, 'GNOME prefer-dark');
eq(isDarkTheme('Adwaita', 'default'), true, 'GNOME 46 shell default is dark');

// Quick Share.
eq(shareState(null), {packet: false, phone: false, receive: false, ready: false, name: '', screenshot: '', download: '',
    sent: ''}, 'no quick share yet');
let q = shareState({quickShare: {packet: 1, phone: true, receive: true, ready: 'yes', name: 'a\u202eb\n', screenshot: 5,
    download: 'x\ny.pdf', sent: 'download:3'}});
eq([q.packet, q.phone, q.receive, q.ready, q.name, q.screenshot, q.download, q.sent],
    [false, true, true, false, 'a b', '', 'x\ny.pdf', 'download:3'], 'quick share strict types');
eq(shareState({quickShare: {sent: 'passwords:1'}}).sent, '', 'odd confirmation');
eq(fileName('x\ny\u202e.pdf'), 'x y .pdf', 'file name without tricks');
eq(fileName(`${'long '.repeat(20)}name.pdf`), 'long long long long long…ong name.pdf', 'the ending stays');
eq([copiedKind(['text/plain', 'text/uri-list']), copiedKind(['image/png', 'text/html']), copiedKind(['text/plain']),
    copiedKind(null)], ['files', 'image', '', ''], 'copied kinds');
eq(fileList('# comment\r\nfile:///a%20b\r\n\r\nfile:///c\n'), ['file:///a%20b', 'file:///c'], 'uri list');
eq(fileList('file:///a\n'.repeat(500)).length, 101, 'long lists end where the helper refuses them');
eq(askToSend(['/home/me/Documents/a.pdf'], '/home/me'), 'Send this file from ~/Documents?\n• a.pdf', 'one file');
eq(askToSend(['/home/me/a', '/home/me/b\u202egnp.exe'], '/home/me'), 'Send these 2 files from ~?\n• a\n• b gnp.exe',
    'one folder, no tricks');
eq(askToSend(['/home/me/x/a', '/home/meow/b', '/c'], '/home/me'),
    'Send these 3 files?\n• a in ~/x\n• b in /home/meow\n• c in /', 'every folder');
eq(askToSend([`/home/me/${'deep/'.repeat(20)}keys/photo.jpg`], '/home/me').includes('deep/keys?'), true,
    'the end of a long folder');

print(`ok ${checks}`);
