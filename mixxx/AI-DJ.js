// AI-DJ bridge for stock Mixxx 2.5 — receives SysEx commands over a loopMIDI port,
// runs transitions inside Mixxx (beat-accurate, no LLM latency) and streams deck status back.
//
// Wire format: F0 7D <dir> <ascii payload> F7   dir: 'C'(0x43) command in, 'F'(0x46) feedback out
//   S|group|key|value          engine.setValue
//   P|group|key|value          engine.setParameter (0..1)
//   T|group|key                trigger: set 1 then 0 (buttons like hotcue_1_gotoandplay)
//   R|group|key|target|ms      smooth ramp from current value to target
//   G|id|group|key             get -> F "V|id|value"
//   X|{json}                   arm transition job (see AIDJ.arm)
//   A                          abort job
//   H                          hello -> F "E|ready"
// Feedback: "D|deck|play|pos|dur|bpm|loaded|h1|h2|sr|vol|rate|sync" every 200 ms, "E|..." events.

var AIDJ = {};
AIDJ.ramps = {};
AIDJ.job = null;
AIDJ.lastBeat = {1: 0, 2: 0};
AIDJ.decks = [1, 2];

AIDJ.ch = function (d) { return "[Channel" + d + "]"; };
AIDJ.eq = function (d) { return "[EqualizerRack1_[Channel" + d + "]_Effect1]"; };
AIDJ.qfx = function (d) { return "[QuickEffectRack1_[Channel" + d + "]]"; };
AIDJ.fx = "[EffectRack1_EffectUnit1]";

AIDJ.init = function (id, debugging) {
    AIDJ.decks.forEach(function (d) {
        engine.makeConnection(AIDJ.ch(d), "beat_active", function (v) { AIDJ.onBeat(d, v); });
        engine.setValue(AIDJ.ch(d), "quantize", 1);
        engine.setValue(AIDJ.ch(d), "keylock", 1);
    });
    AIDJ.statusTimer = engine.beginTimer(200, AIDJ.sendStatus);
    AIDJ.tickTimer = engine.beginTimer(20, AIDJ.tick);
    AIDJ.send("E|ready");
};

AIDJ.shutdown = function () {
    AIDJ.send("E|bye");
};

AIDJ.send = function (s) {
    var b = [0xF0, 0x7D, 0x46];
    for (var i = 0; i < s.length; i++) { b.push(s.charCodeAt(i) & 0x7F); }
    b.push(0xF7);
    midi.sendSysexMsg(b, b.length);
};

AIDJ.r = function (x, n) { var m = Math.pow(10, n || 3); return Math.round(x * m) / m; };

AIDJ.sendStatus = function () {
    AIDJ.decks.forEach(function (d) {
        var g = AIDJ.ch(d), gv = function (k) { return engine.getValue(g, k); };
        AIDJ.send(["D", d, gv("play"), AIDJ.r(gv("playposition"), 5), AIDJ.r(gv("duration"), 2),
            AIDJ.r(gv("bpm"), 2), gv("track_loaded"), gv("hotcue_1_position"), gv("hotcue_2_position"),
            gv("track_samplerate"), AIDJ.r(gv("volume")), AIDJ.r(gv("rate"), 4), gv("sync_enabled")].join("|"));
    });
    if (AIDJ.job) { AIDJ.send("E|job|" + AIDJ.job.type + "|" + (AIDJ.job.started ? AIDJ.job.step : "armed")); }
};

AIDJ.incomingData = function (data, length) {
    var bytes = (data instanceof ArrayBuffer) ? new Uint8Array(data) : data;
    if (bytes[0] !== 0xF0 || bytes[1] !== 0x7D || bytes[2] !== 0x43) { return; } // ignore our own feedback echo
    var s = "";
    for (var i = 3; i < length; i++) {
        if (bytes[i] === 0xF7) { break; }
        s += String.fromCharCode(bytes[i]);
    }
    try {
        AIDJ.handle(s);
    } catch (e) {
        AIDJ.send("E|err|" + String(e).substring(0, 80));
    }
};

AIDJ.handle = function (s) {
    var op = s.charAt(0), p = s.split("|");
    if (op === "S") { AIDJ.stopRamp(p[1], p[2]); engine.setValue(p[1], p[2], parseFloat(p[3])); }
    else if (op === "P") { engine.setParameter(p[1], p[2], parseFloat(p[3])); }
    else if (op === "T") { engine.setValue(p[1], p[2], 1); engine.setValue(p[1], p[2], 0); }
    else if (op === "R") { AIDJ.ramp(p[1], p[2], parseFloat(p[3]), parseFloat(p[4])); }
    else if (op === "G") { AIDJ.send("V|" + p[1] + "|" + engine.getValue(p[2], p[3])); }
    else if (op === "X") { AIDJ.arm(JSON.parse(s.substring(2))); }
    else if (op === "A") { AIDJ.job = null; AIDJ.send("E|aborted"); }
    else if (op === "H") { AIDJ.send("E|ready"); }
};

// ---------------------------------------------------------------- ramps
// shape: undefined = linear, "in" = sin (equal-power fade-in), "out" = 1-cos (equal-power fade-out)
AIDJ.ramp = function (g, k, target, ms, shape) {
    var from = engine.getValue(g, k);
    if (!(ms > 0)) { engine.setValue(g, k, target); return; }
    AIDJ.ramps[g + "|" + k] = {g: g, k: k, from: from, to: target, t0: Date.now(), ms: ms, shape: shape};
};
AIDJ.ease = function (f, shape) {
    if (shape === "in") { return Math.sin(f * Math.PI / 2); }
    if (shape === "out") { return 1 - Math.cos(f * Math.PI / 2); }
    return f;
};
AIDJ.stopRamp = function (g, k) { delete AIDJ.ramps[g + "|" + k]; };

AIDJ.tick = function () {
    var now = Date.now();
    for (var id in AIDJ.ramps) {
        var r = AIDJ.ramps[id], f = Math.min(1, (now - r.t0) / r.ms);
        engine.setValue(r.g, r.k, r.from + (r.to - r.from) * AIDJ.ease(f, r.shape));
        if (f >= 1) { delete AIDJ.ramps[id]; }
    }
    var j = AIDJ.job;
    if (!j) { return; }
    if (!j.started) {
        // fallback when Mixxx has no beatgrid yet: synthesize beats from bpm
        var fromG = AIDJ.ch(j.from);
        if (engine.getValue(fromG, "play") > 0 && now - AIDJ.lastBeat[j.from] > 2 * j.beatMs) {
            AIDJ.lastBeat[j.from] = now - j.beatMs;
            AIDJ.tryStart(now);
        }
        return;
    }
    // timed steps after a beat-aligned start (loop rolls stop beat events, so we use time)
    var beat = (now - j.t0) / j.beatMs;
    while (j.next < j.steps.length && beat >= j.steps[j.next][0]) {
        j.step = j.steps[j.next][0];
        j.steps[j.next][1]();
        j.next++;
    }
    if (j.next >= j.steps.length) {
        AIDJ.send("E|done|" + j.type + "|" + j.from + "|" + j.to);
        AIDJ.job = null;
    }
};

AIDJ.onBeat = function (d, v) {
    if (v <= 0) { return; }
    AIDJ.lastBeat[d] = Date.now();
    if (AIDJ.job && !AIDJ.job.started && AIDJ.job.from === d) { AIDJ.tryStart(Date.now()); }
};

AIDJ.tryStart = function (now) {
    var j = AIDJ.job, g = AIDJ.ch(j.from);
    var pos = engine.getValue(g, "playposition") * engine.getValue(g, "duration");
    if (pos < j.at - 0.5 * j.beatMs / 1000) { return; }
    var bpm = engine.getValue(g, "bpm");
    if (bpm > 40) { j.beatMs = 60000 / bpm; }
    j.started = true;
    j.t0 = now;
    j.next = 0;
    j.steps = AIDJ.buildSteps(j);
    AIDJ.send("E|start|" + j.type + "|" + AIDJ.r(pos, 2));
};

// ---------------------------------------------------------------- transitions
// job: {type:"fade"|"echo"|"loop", from:1, to:2, at:<sec in from-deck>, beats:8, bpm:<from bpm>}
AIDJ.arm = function (job) {
    job.started = false;
    job.step = -1;
    job.beatMs = 60000 / (job.bpm || engine.getValue(AIDJ.ch(job.from), "bpm") || 120);
    AIDJ.job = job;
    AIDJ.send("E|armed|" + job.type + "|" + job.at);
};

// Start the incoming deck at its drop. Hotcue 1 is the drop, but a hotcue set before Mixxx finished
// the beatgrid is garbage (huge negative position -> deck plays silence), so check it and fall back
// to seeking to the drop time the job carries.
AIDJ.playFromDrop = function (T, j) {
    var hp = engine.getValue(T, "hotcue_1_position");
    var total = engine.getValue(T, "track_samples");
    if (hp >= 0 && (!(total > 0) || hp < total)) {
        engine.setValue(T, "hotcue_1_gotoandplay", 1);
        engine.setValue(T, "hotcue_1_gotoandplay", 0);
    } else {
        var dur = engine.getValue(T, "duration");
        if (dur > 0 && j.drop >= 0) { engine.setValue(T, "playposition", Math.min(0.99, j.drop / dur)); }
        engine.setValue(T, "play", 1);
        AIDJ.send("E|warn|bad hotcue 1 on " + T + ", seeked to drop");
    }
};

AIDJ.buildSteps = function (j) {
    var F = AIDJ.ch(j.from), T = AIDJ.ch(j.to), bm = j.beatMs;
    var cut = function () { AIDJ.send("E|cut|" + j.from + "|" + j.to); };
    if (j.type === "fade") {
        var B = j.beats || 8, h = B / 2;
        return [
            [0, function () {
                engine.setValue(AIDJ.eq(j.to), "parameter1", 0);
                engine.setValue(T, "volume", 0);
                engine.setValue(T, "play", 1);
                AIDJ.ramp(T, "volume", 1, h * bm);
            }],
            [h, function () {
                AIDJ.ramp(AIDJ.eq(j.from), "parameter1", 0, bm);   // bass swap
                AIDJ.ramp(AIDJ.eq(j.to), "parameter1", 1, bm);
                AIDJ.ramp(F, "volume", 0, h * bm);
                cut();
            }],
            [B, function () {
                engine.setValue(F, "play", 0);
                engine.setValue(AIDJ.eq(j.from), "parameter1", 1);
            }]
        ];
    }
    if (j.type === "blend") {
        // Automix-style phrase blend (recipe from open-source auto-DJs: valu-03/auto-dj-mix, ai-remixmate):
        // starts at A's chorus end; B (tempo-synced, from its intro) rises on an equal-power curve over
        // 60%; A's mids duck from 25% (less vocal clash); the bass is HANDED OVER on the centre bar line
        // (never two basslines); A falls on an equal-power curve from 40% to 100%.
        var N = j.beats || 32, c = N / 2, eqF = AIDJ.eq(j.from), eqT = AIDJ.eq(j.to);
        return [
            [0, function () {
                engine.setValue(eqT, "parameter1", 0);
                engine.setValue(eqT, "parameter2", 1);
                engine.setValue(T, "volume", 0);
                engine.setValue(T, "beatsync", 1);
                engine.setValue(T, "beatsync", 0);
                engine.setValue(T, "play", 1);
                AIDJ.ramp(T, "volume", 1, 0.6 * N * bm, "in");
            }],
            [0.25 * N, function () { AIDJ.ramp(eqF, "parameter2", 0.35, 0.3 * N * bm); }],
            [0.4 * N, function () { AIDJ.ramp(F, "volume", 0, 0.6 * N * bm, "out"); }],
            [c - 0.5, function () { AIDJ.ramp(eqF, "parameter1", 0, 0.5 * bm); }],
            [c, function () {
                AIDJ.ramp(eqT, "parameter1", 1, 0.5 * bm);
                cut();
            }],
            [N, function () {
                engine.setValue(F, "play", 0);
                engine.setValue(eqF, "parameter1", 1);
                engine.setValue(eqF, "parameter2", 1);
            }]
        ];
    }
    if (j.type === "cut") {
        // soft cut: half a bar of echo + bass out on the outgoing song, incoming lands on the beat at
        // its drop while the outgoing tail fades behind it for 2 beats (no tempo sync, short overlap)
        var fxc = AIDJ.fx;
        return [
            [0, function () {
                engine.setValue(fxc, "group_" + F + "_enable", 1);
                engine.setValue(fxc, "enabled", 1);
                engine.setValue("[EffectRack1_EffectUnit1_Effect1]", "enabled", 1);
                engine.setValue(fxc, "mix", 0);
                AIDJ.ramp(fxc, "mix", 0.45, 2 * bm);
                AIDJ.ramp(AIDJ.eq(j.from), "parameter1", 0, 2 * bm);
                engine.setValue(T, "volume", 1);
            }],
            [2, function () {
                AIDJ.playFromDrop(T, j);
                AIDJ.ramp(F, "volume", 0, 2 * bm);
                cut();
            }],
            [6, function () { AIDJ.ramp(fxc, "mix", 0, 2 * bm); }],
            [8, function () {
                engine.setValue(F, "play", 0);
                engine.setValue(fxc, "group_" + F + "_enable", 0);
                engine.setValue(AIDJ.eq(j.from), "parameter1", 1);
            }]
        ];
    }
    if (j.type === "echo") {
        var fx = AIDJ.fx;
        return [
            [0, function () {
                engine.setValue(fx, "group_" + F + "_enable", 1);
                engine.setValue(fx, "enabled", 1);
                engine.setValue("[EffectRack1_EffectUnit1_Effect1]", "enabled", 1);
                engine.setValue(fx, "mix", 0);
                AIDJ.ramp(fx, "mix", 0.6, 2 * bm);
                engine.setValue(T, "volume", 1);
            }],
            [4, function () {
                AIDJ.ramp(F, "pregain", 0, 40);       // dry signal gone, echo tail keeps ringing
                AIDJ.playFromDrop(T, j);
                cut();
            }],
            [10, function () { AIDJ.ramp(fx, "mix", 0, 2 * bm); }],
            [12, function () {
                engine.setValue(F, "play", 0);
                engine.setValue(fx, "group_" + F + "_enable", 0);
                engine.setValue(F, "pregain", 1);
            }]
        ];
    }
    // "loop": quantized 1/4-beat roll + high-pass sweep for 4 beats, hard cut on the downbeat
    return [
        [0, function () {
            engine.setValue(F, "beatlooproll_0.25_activate", 1);
            AIDJ.ramp(AIDJ.qfx(j.from), "super1", 0.85, 4 * bm);
            engine.setValue(T, "volume", 1);
        }],
        [4, function () {
            AIDJ.playFromDrop(T, j);
            engine.setValue(F, "beatlooproll_0.25_activate", 0);
            engine.setValue(F, "play", 0);
            cut();
        }],
        [5, function () { engine.setValue(AIDJ.qfx(j.from), "super1", 0.5); }]
    ];
};
