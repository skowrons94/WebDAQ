"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.steps = void 0;
const unknown = (text) => ({ v: 'unknown', text });
const polarity = {
    id: 'dc', title: 'Polarity and DC offset', target: 'tuner-dc', trace: { code: 0, name: 'Input' },
    what: 'With trace 1 on Input, set "Negative input" to the pulse direction and move the DC offset so the baseline leaves room for the largest pulses and nothing clips.',
    check: (s) => {
        if (!s.showsInput || s.headroomPct === null)
            return unknown('Needs the Input trace with waveforms on.');
        if ((s.clippedTraces ?? 0) > 0)
            return { v: 'warn', text: 'Some traces clip: more headroom.' };
        if ((s.saturatedPct ?? 0) > 1)
            return { v: 'warn', text: `${s.saturatedPct.toFixed(1)} % of pulses saturate: more headroom.` };
        if (s.headroomPct < 15)
            return { v: 'warn', text: `Headroom ${s.headroomPct.toFixed(0)} %: move the DC offset.` };
        return { v: 'ok', text: `Headroom ${s.headroomPct.toFixed(0)} %, no clipping.` };
    },
};
const threshold = {
    id: 'thr', title: 'Threshold', target: 'tuner-thr',
    what: 'Lower the threshold until the rate starts to climb steeply (noise triggers), then raise it again by about a third. Watch rate, pile-up and losses in the strip above.',
    confirm: 'This threshold is right',
    check: (s) => {
        if (!s.running || s.pileupPct === null)
            return unknown('Needs a run.');
        if ((s.lostPerS ?? 0) > 0)
            return { v: 'warn', text: 'Events are being lost: raise the threshold.' };
        if (s.expectedPileupPct !== null && s.pileupPct > 1 && s.pileupPct > 2 * s.expectedPileupPct) {
            return { v: 'warn', text: `Pile-up ${s.pileupPct.toFixed(1)} % against ${s.expectedPileupPct.toFixed(1)} % expected: noise triggers?` };
        }
        if (!s.thresholdSet)
            return unknown('No excess pile-up, nothing lost. Change the threshold, or confirm it, to tick this step.');
        return { v: 'ok', text: 'Threshold set; no excess pile-up, nothing lost.' };
    },
};
const PHA = [
    polarity,
    threshold,
    {
        id: 'pz', title: 'Decay / pole-zero', target: 'tuner-decay', trace: { code: 3, name: 'Trapezoid' },
        what: 'With trace 1 on Trapezoid, set the decay time to the preamplifier\'s: after the trapezoid the trace must come back to the baseline (pole-zero residual near 0 %), with a flat top. Judge it at the rise time you will use: with short rise times the residual is small for any decay time.',
        check: (s) => {
            if (!s.showsTrapezoid || s.pzResidualPct === null)
                return unknown('Needs the Trapezoid trace, with its tail in the record.');
            if (s.flatTopOk === false)
                return { v: 'warn', text: 'No flat top on the trapezoid: lengthen the flat top first.' };
            const r = Math.abs(s.pzResidualPct);
            return r <= 1 ? { v: 'ok', text: `Residual ${s.pzResidualPct.toFixed(1)} %.` } : { v: 'warn', text: `Residual ${s.pzResidualPct.toFixed(1)} %: adjust the decay time.` };
        },
    },
    {
        id: 'rise', title: 'Rise and flat top', target: 'tuner-rise',
        what: 'Pick a peak on the spectrum and try a few rise times, comparing the FWHM "since last change" for each. The flat top must cover the slowest pulses: a longer flat top must not move the peak.',
        check: (s) => {
            if (s.trapezoidFits === false)
                return { v: 'warn', text: 'The trapezoid does not fit the record.' };
            if (s.flatTopOk === false)
                return { v: 'warn', text: 'The trapezoid has no flat top: lengthen it, or check the pole-zero.' };
            if (!s.fitReliable)
                return unknown('Pick a peak on the spectrum.');
            // Earned: a near-Gaussian peak (no long tail) with the pole-zero right.
            const pzOk = s.pzResidualPct !== null && Math.abs(s.pzResidualPct) <= 1 && s.flatTopOk === true;
            if (s.fwtmRatio !== null && s.fwtmRatio > 2.5)
                return { v: 'warn', text: `${s.fitText ?? ''} FWTM/FWHM ${s.fwtmRatio.toFixed(2)}: a tail (pole-zero, ballistic deficit or charge trapping).` };
            return pzOk ? { v: 'ok', text: s.fitText ?? 'Peak fitted.' } : unknown(`${s.fitText ?? 'Peak fitted.'} Check the pole-zero on the trapezoid trace to tick this step.`);
        },
    },
    {
        id: 'peaking', title: 'Sampling delay and peak mean', target: 'tuner-peaking',
        what: 'The energy is sampled inside the flat top: the sampling delay must be shorter than the flat top; peak mean averages a few samples there.',
        check: (s) => (s.samplingInFlatTop === null ? unknown('—') : s.samplingInFlatTop ? { v: 'ok', text: 'Sampled inside the flat top.' } : { v: 'warn', text: 'Sampling delay beyond the flat top.' }),
    },
    {
        id: 'gain', title: 'Gain / range', target: 'tuner-finegain',
        what: 'Fine gain and rescaling place the energy range on the spectrum; the highest line of interest must stay on scale and nothing saturates.',
        check: (s) => (s.saturatedPct === null ? unknown('Needs a run.') : s.saturatedPct > 1 ? { v: 'warn', text: `${s.saturatedPct.toFixed(1)} % saturated.` } : { v: 'ok', text: 'No saturation.' }),
    },
];
const PSD = [
    polarity,
    threshold,
    {
        id: 'goff', title: 'Gate offset', target: 'tuner-goff',
        what: 'The gates open "gate offset" before the trigger: the whole pulse rise must be inside. Check on the Input trace (the Long gate digital probe shows the gate where the board provides it).',
        check: () => unknown('Judged on the trace.'),
    },
    {
        id: 'lgate', title: 'Long gate', target: 'tuner-lgate',
        what: 'Long enough to collect the slow component (best Q-long resolution on the fitted peak), short enough to keep pile-up low.',
        check: (s) => (s.shortBelowLong === false ? { v: 'warn', text: 'Short gate ≥ long gate.' } : s.fitReliable ? unknown(`${s.fitText ?? 'Peak fitted.'} Compare it for a few long gates.`) : unknown('Pick a peak on the spectrum.')),
    },
    {
        id: 'sgate', title: 'Short gate', target: 'tuner-sgate',
        what: 'With a neutron source, change the short gate in small steps and compare the neutron/gamma separation on the PSD plot (Histograms).',
        check: (s) => (s.shortBelowLong === null ? unknown('—') : s.shortBelowLong ? unknown('Judged on the PSD plot.') : { v: 'warn', text: 'Short gate ≥ long gate.' }),
    },
    {
        id: 'csens', title: 'Charge sensitivity', target: 'tuner-csens',
        what: 'Choose the charge sensitivity so the largest pulses of interest stay on scale without saturating.',
        check: (s) => (s.saturatedPct === null ? unknown('Needs a run.') : s.saturatedPct > 1 ? { v: 'warn', text: `${s.saturatedPct.toFixed(1)} % saturated.` } : { v: 'ok', text: 'No saturation.' }),
    },
];
const SAVE = {
    id: 'save', title: 'Save preset', target: 'tuner-history',
    what: 'Save all changes, then keep the result as a preset so it can be loaded again.',
    check: (s) => (s.presetSaved ? { v: 'ok', text: 'Preset saved.' } : unknown('Save a preset.')),
};
exports.steps = [...PHA, SAVE];
