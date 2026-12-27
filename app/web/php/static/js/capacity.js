// Works out which mixes of channels fit on this machine, from a performance test report.
//
// Each test result gives the total speed a setup reached, so one stream at normal
// speed uses 1/speed of whatever held it back. The CPU's share is known from how busy
// it was; every GPU involved is charged the full 1/speed, which is on the safe side.
// A mix fits if no processor goes over its budget, there is enough memory, and every
// stream is fast enough by itself to put up with sharing (see _slack).

const CAPACITY_RESERVE = 0.8;       // same 20% reserve as the server's estimates
const CPU_BUDGET = 0.7;             // lower: many different streams use a CPU less efficiently (seen in real mixes)
const REALTIME = 1.05;              // speed a stream needs to play smoothly
const MEMORY_SHARE = 0.7;           // same share of free memory as the server uses
const PRESETS_FAST_TO_SLOW = ['ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium'];
const MAX_STATES = 80;              // partial solutions kept while searching
const MAX_CHANNELS = 60;

const deviceOf = id => id === 'none' ? null : id.split(':').slice(1).join(':');

class CapacityPlanner {
    /** freeMemoryMb may be null if unknown. */
    constructor(report, freeMemoryMb) {
        this.gpus = [...new Set(report.results.flatMap(r => [deviceOf(r.encoder), deviceOf(r.decoder)]).filter(Boolean))];
        this.limits = [CPU_BUDGET, freeMemoryMb ? freeMemoryMb * MEMORY_SHARE : Infinity,
                       ...this.gpus.map(() => CAPACITY_RESERVE)];
        this.options = {};
        for (const r of report.results) {
            if (r.status !== 'ok' || !r.channels) continue;
            const speed = Math.max(0.1, Math.round(r.total_speed * 10) / 10);
            const share = 1 / speed;
            const cpu = r.limited_by === 'cpu' ? share : share * r.cpu_percent / 100;
            // A GPU that refuses more streams is full at that count, however fast it is.
            const gpu = r.limited_by === 'encoder' ? Math.max(share, CAPACITY_RESERVE / r.channels) : share;
            const uses = this.gpus.filter(g => g === deviceOf(r.encoder) || g === deviceOf(r.decoder));
            // "Only just keeps up": there is no reserve to hold back.
            const cap = (v, budget) => r.tight ? Math.min(v, budget) : v;
            const cost = [cap(cpu, CPU_BUDGET), r.stream_memory_mb,
                          ...this.gpus.map(g => uses.includes(g) ? cap(gpu, CAPACITY_RESERVE) : 0)];
            (this.options[CapacityPlanner.key(r.output, r.source)] ??= []).push({
                result: r, uses, cost, most: this._slack(r, cost),
            });
        }
    }

    static key(output, source) { return output + '|' + source; }

    /**
     * How full each processor may get before this stream itself falls behind. Waiting for
     * others that take a share u slows it from its own speed to about speed / (1 + u).
     */
    _slack(r, cost) {
        const others = Math.max(0, r.single_speed / REALTIME - 1);
        return cost.map((c, i) => i === 1 || !c ? this.limits[i] : Math.min(this.limits[i], c + others));
    }

    _fits(use, most) { return use.every((v, i) => v <= most[i] + 1e-9); }

    /** Options for one kind of channel on the allowed GPUs, without any that are worse in every way. */
    _choices(key, gpus) {
        const all = (this.options[key] || []).filter(o => o.uses.every(g => gpus.includes(g)));
        return all.filter((a, i) => !all.some((b, j) => j !== i
            && b.cost.every((v, n) => v <= a.cost[n]) && b.most.every((v, n) => v >= a.most[n])
            && (j < i || b.cost.some((v, n) => v < a.cost[n]) || b.most.some((v, n) => v > a.most[n]))));
    }

    /** Extend every partial solution by one channel; keep only those not beaten by another. */
    _add(states, choices) {
        const next = [];
        for (const s of states) {
            for (const c of choices) {
                const use = s.use.map((v, i) => v + c.cost[i]);
                const most = s.most.map((v, i) => Math.min(v, c.most[i]));
                if (this._fits(use, most)) next.push({ use, most, from: s, choice: c });
            }
        }
        const load = s => Math.max(...s.use.map((v, i) => v / this.limits[i]));
        next.forEach(s => { s.load = load(s); });
        next.sort((a, b) => a.load - b.load);
        const kept = [];
        for (const s of next) {
            if (kept.length >= MAX_STATES) break;
            if (!kept.some(k => k.use.every((v, i) => v <= s.use[i] + 1e-6 && k.most[i] >= s.most[i] - 1e-6))) kept.push(s);
        }
        return kept;
    }

    _solve(wanted, gpus) {
        let states = [{ use: this.limits.map(() => 0), most: this.limits, from: null }];
        // Hardest first, while there is most freedom.
        const cheapest = key => Math.min(...this._choices(key, gpus).map(c => Math.max(...c.cost.map((v, i) => v / this.limits[i]))));
        const entries = Object.entries(wanted).filter(([, n]) => n > 0).sort((a, b) => cheapest(b[0]) - cheapest(a[0]));
        for (const [key, count] of entries) {
            const choices = this._choices(key, gpus);
            for (let i = 0; i < count && states.length; i++) states = this._add(states, choices);
        }
        return states;
    }

    /**
     * wanted: { "output|source": count }. gpus: devices allowed.
     * Returns null if it doesn't fit, else { channels: [{key, result, count}], use: {cpu, memory, <gpu>: 0..1} }
     * using as few GPUs as possible and the best-looking CPU presets that still fit.
     */
    plan(wanted, gpus = this.gpus) {
        const subsets = [[]];
        for (const g of gpus) subsets.push(...subsets.map(s => [...s, g]));
        subsets.sort((a, b) => a.length - b.length);
        for (const subset of subsets) {
            const state = this._solve(wanted, subset)[0];
            if (state) return this._describe(state);
        }
        return null;
    }

    _describe(state) {
        const groups = new Map();
        for (let s = state; s.from; s = s.from) {
            const g = groups.get(s.choice) || { choice: s.choice, count: 0 };
            g.count++;
            groups.set(s.choice, g);
        }
        const list = [...groups.values()];
        const total = () => this.limits.map((_, i) => list.reduce((sum, g) => sum + g.count * g.choice.cost[i], 0));
        const most = () => this.limits.map((_, i) => Math.min(...list.map(g => g.choice.most[i])));
        for (const g of list) {     // slower presets look better, so use the slowest there is room for
            const r = g.choice.result;
            if (!r.preset) continue;
            const slower = this.options[CapacityPlanner.key(r.output, r.source)]
                .filter(o => o.result.encoder === r.encoder && o.result.decoder === r.decoder)
                .sort((a, b) => PRESETS_FAST_TO_SLOW.indexOf(b.result.preset) - PRESETS_FAST_TO_SLOW.indexOf(a.result.preset));
            const before = g.choice;
            g.choice = slower.find(o => { g.choice = o; return this._fits(total(), most()); }) || before;
        }
        const use = total();
        return {
            channels: list.map(g => ({ key: CapacityPlanner.key(g.choice.result.output, g.choice.result.source),
                                       result: g.choice.result, count: g.count })),
            use: { cpu: use[0], memory: use[1] / this.limits[1] * MEMORY_SHARE,
                   ...Object.fromEntries(this.gpus.map((g, i) => [g, use[i + 2]])) },
        };
    }

    /** How many more of one kind would fit on top of what's wanted. */
    room(wanted, key, gpus = this.gpus) {
        const choices = this._choices(key, gpus);
        let states = this._solve(wanted, gpus), extra = 0;
        while (states.length && extra < MAX_CHANNELS) {
            states = this._add(states, choices);
            if (states.length) extra++;
        }
        return extra;
    }
}

if (typeof module !== 'undefined') module.exports = { CapacityPlanner };
