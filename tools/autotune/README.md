# Adaptive x724 tuner

The adaptive tuner extends WebDAQ's manual tuner at `/tuner/agent`. It supports
CAEN x724 DPP-PHA boards, one selected channel at a time, and sequential queues
of board/channel targets. The engine is a bounded statistical optimizer using a
Gaussian process and expected improvement. It does not use Codex, an LLM,
external model services or an AI supervisor.

## Installation

Use the normal WebDAQ backend and frontend from this branch. Install
`server/requirements.txt`, including NumPy, SciPy and Matplotlib, and have Node.js
on the backend's PATH: the engine uses the bundled JavaScript peak fitter and
waveform metrics. Process management requires Linux or WSL (`fcntl` and `/proc`).
The backend launches workers with its own Python interpreter.

By default, the engine and its local output live in `tools/autotune`. The backend
calls itself at `http://127.0.0.1:5001`. Set `AUTOTUNE_API_URL` in the server's
environment or Flask configuration if its listening address differs.
`AUTOTUNE_ROOT` may point to a separate writable copy of this engine, including
`shared-js`, to keep measurements outside the checkout. Use a separate root for
each experiment. The server process needs write access to that directory.

The GUI passes the logged-in operator's bearer token to workers in their process
environment. Tokens are not written into plans, checkpoints or reports. A token
must remain valid for the duration of a scan; normal WebDAQ role restrictions
apply. No account or password is changed by installing the tuner.

For direct CLI use, set `LUNADAQ_API_URL`, `LUNADAQ_PROFILE_DIR` (the experiment
working directory) and `LUNADAQ_API_TOKEN`. A legacy, local-only
`local_credentials.json` in that profile is also supported. Never commit tokens
or credential files.

## Operation

1. Configure and connect an x724 DPP-PHA board in WebDAQ. Enable the target
   channel and check polarity, offset and waveform length in the manual tuner.
2. Open **Adaptive tuner**. Choose a board/channel and a photopeak with a bounded
   ROI, or enable the initial one-minute automatic ROI measurement.
3. Select search parameters and their bounds. All available parameters are
   selected initially. Fine gain stays fixed; rescaling follows shaping changes.
4. Set acquisition durations and required net peak counts, then start a single
   target or a queue. The page shows live fits, residuals, parameter evolution,
   trial results and within-session sensitivity estimates.

The spectrum tracker follows the same line across gain changes. Unreliable fits,
insufficient statistics, clipping, losses and ambiguous tracking reject a
measurement. The score balances resolution with pile-up, low-SNR waveforms and
zero-bin events. Low-energy continuum alone is not penalized as noise. Optional
shape checks use a separate acquisition of actual FPGA trapezoid probes.
Nominal waveform timing overlays do not establish digital Trigger/Peaking timing.

The lowest valid score is independently checked before applying the final
configuration; statistical significance is reported separately. Stop waits for
cleanup and report generation. The browser retains ROI, peak and acquisition
controls. Freeze saves a single adaptive target without repeated queue cycles;
resume checks the saved configuration and a fresh reference before reusing
historical observations. It is not supported for guided scans or multi-target
queues.

Connection refresh uses WebDAQ's board manager. Attaching USB devices to WSL or
installing a CAEN kernel driver remains an operating-system task.

Each session produces JSON/CSV observations, spectra, sampled waveforms, plots,
and HTML/PDF reports. Queues add an overall report. Runtime artifacts are ignored
by Git. Existing historical reports and checkpoints are not shipped.

## Validation

When updating WebDAQ's peak detection or waveform analysis, rebuild the bundled
functions from the same frontend sources (after `npm ci` in `frontend`):

```bash
python tools/autotune/sync_shared_js.py
```

This keeps automatic ROI detection and input diagnostics aligned with the manual
tuner, while leaving the session-specific tracking and acceptance checks intact.

From the repository root, with the backend environment active:

```bash
python server/tests/run_tests.py autotune
cd frontend
npm run build
```
