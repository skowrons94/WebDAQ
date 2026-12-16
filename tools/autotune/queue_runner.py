"""Sequential, cancellable tuning queue. Owns the acquisition lock across targets."""
import argparse
import datetime
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from measure import Client
from target_schema import validate_target


def load(path, default=None):
    try: return json.loads(path.read_text())
    except (OSError, ValueError): return default


def save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2, allow_nan=False))
    temp.replace(path)


def command(root, target, config_file):
    o = target['options']
    kind = o['kind']
    if kind not in ('adaptive', 'joint'): raise ValueError('Invalid mode')
    board, channel = validate_target(target['board'], target['channel'])
    script = 'adaptive_agent.py' if kind == 'adaptive' else 'joint_tune.py'
    args = [sys.executable, '-u', str(root / script), '--board', board, '--channel', str(channel), '--peak', str(o['peak']), '--roi', *map(str, o['roi'])]
    if kind == 'adaptive':
        if o.get('shape_enabled'):args += ['--shape']
        if o.get('resume_checkpoint'):args += ['--resume-from',str(root/'checkpoints'/o['resume_checkpoint']/'session')]
        if o.get('auto_roi'):args += ['--auto-roi','--auto-roi-max-width',str(o.get('auto_roi_max_width',800))]
        args += ['--extended', '--trials', str(o['trials']), '--search-config', str(config_file), '--max-roi-width', str(o['roi'][1] - o['roi'][0]), '--center-tolerance', str(min(150, (o['roi'][1] - o['roi'][0]) / 3))]
        for name in ('reference_seconds', 'trial_seconds', 'validation_seconds', 'reference_net', 'trial_net', 'validation_net'):
            args += ['--' + name.replace('_', '-'), str(o[name])]
    else:
        args += ['--profiles', '--net', str(o['reference_net']), '--energy-seconds', str(o['reference_seconds'])]
    return args


def selected_fit(summary):
    if 'validation_energy' in summary:
        row = summary.get('validation_energy') if summary.get('retained') else summary.get('reference_energy')
    else:
        row = summary.get('selected') or summary.get('reference')
    return (row or {}).get('fit') or {}


def learn_target(root, target, summary):
    fit = selected_fit(summary)
    if fit.get('warning') or fit.get('net', 0) < 400 or not fit.get('roi'):
        return
    peak = dict(center=fit['centroid'], roi=fit['roi'], tolerance=min(150, (fit['roi'][1] - fit['roi'][0]) / 3), reason='Same line tracked in a verified target-specific session')
    path = root / 'peak-targets.json'
    targets = load(path, {})
    targets[f"{target['board']}/{target['channel']}"] = peak
    save(path, targets)
    if str(target['board']) == '0' and target['channel'] == 1:
        save(root / 'peak-target.json', peak)
    target['options'].update(peak=peak['center'], roi=peak['roi'])


def write_report(folder, state):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    import html
    rows = state['entries']
    with PdfPages(folder / 'report.pdf') as pdf:
        for start in range(0, max(1, len(rows)), 25):
            fig, ax = plt.subplots(figsize=(11.69, 8.27)); ax.axis('off')
            fig.suptitle('Tuner queue · results by board and channel')
            cells = []
            for row in rows[start:start + 25]:
                fit = row.get('fit') or {}
                ref = row.get('reference_fit') or {}
                cells.append([str(row['cycle']), f"B{row['board']} / Ch{row['channel']}", row['status'],
                              f"{ref['resolution_pct']:.3f}" if 'resolution_pct' in ref else '—',
                              f"{fit['resolution_pct']:.3f}" if 'resolution_pct' in fit else '—', row.get('session') or '—'])
            table = ax.table(cellText=cells or [['—'] * 6], colLabels=['Cycle', 'Target', 'Outcome', 'Initial R [%]', 'Final R [%]', 'Session'], loc='center', colWidths=[.07,.15,.13,.12,.12,.41])
            table.auto_set_font_size(False);table.set_fontsize(7);table.scale(1,1.8)
            fig.text(.05,.06,'Each target is validated separately; resolutions from different detectors are not directly comparable.\nStop preserves validated results for completed targets. Details are in each session report.', fontsize=9)
            pdf.savefig(fig);plt.close(fig)
    body = '<html lang="en"><meta charset="utf-8"><h1>Tuner queue</h1><p>Status: '+html.escape(state['status'])+'</p><a href="report.pdf">Summary PDF</a><ul>'
    for r in rows:
        body += '<li>'+html.escape(f"Cycle {r['cycle']} · B{r['board']} / Ch{r['channel']} · {r['status']}")
        if r.get('session'):body += ' · <a href="../'+html.escape(r['session'])+'/'+html.escape(r.get('report')or'report.pdf')+'">Session '+html.escape(r['session'])+'</a>'
        body += '</li>'
    (folder / 'index.html').write_text(body+'</ul></html>')


def main():
    parser = argparse.ArgumentParser(description=__doc__);parser.add_argument('--plan', type=Path, required=True);parser.add_argument('--state', type=Path, required=True);a = parser.parse_args()
    root = Path(__file__).parent
    plan = load(a.plan)
    if not isinstance(plan, dict) or not plan.get('targets'):raise ValueError('Empty queue')
    lock = (root / 'agent.lock').open('a+')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    folder = root / ('batch-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'));folder.mkdir()
    marker = Path(os.environ.get('LUNADAQ_TUNER_SESSION_FILE', str(folder / 'current-session.txt')))
    state = dict(status='running', batch_session=folder.name, targets=[dict(board=t['board'],channel=t['channel'],kind=t['options']['kind']) for t in plan['targets']], repeat=plan.get('repeat',1), entries=[], total=len(plan['targets'])*plan.get('repeat',1), current=0, started_at=time.time())
    child = None;cancelled = False
    def cancel(*_):
        nonlocal cancelled
        cancelled = True
        if child is not None and child.poll() is None:child.send_signal(signal.SIGINT)
    signal.signal(signal.SIGINT, cancel);signal.signal(signal.SIGTERM, cancel)
    def publish():
        save(a.state, state);save(folder / 'batch-status.json', state)
    try:
        for cycle in range(1, plan.get('repeat',1)+1):
            for target in plan['targets']:
                if cancelled:break
                entry = dict(board=target['board'], channel=target['channel'], cycle=cycle, status='running', kind=target['options']['kind'])
                state['entries'].append(entry);state['current'] += 1;publish()
                if Client().get('/experiment/get_run_status'):
                    entry.update(status='failed', reason='Another run is active; no acquisition was interrupted');state['status']='failed';publish();return
                config_file = folder / f"search-{state['current']}.json";save(config_file,target['search'])
                marker.unlink(missing_ok=True)
                env = dict(os.environ, LUNADAQ_TUNER_LOCK_FD=str(lock.fileno()), LUNADAQ_TUNER_SESSION_FILE=str(marker))
                if cancelled:entry['status']='stopped';publish();break
                child = subprocess.Popen(command(root,target,config_file), env=env, pass_fds=(lock.fileno(),))
                if cancelled:child.send_signal(signal.SIGINT)
                while child.poll() is None:
                    try:
                        session = Path(marker.read_text().strip()).name
                        if session != entry.get('session'):entry['session']=session;publish()
                    except OSError:pass
                    time.sleep(.3)
                try:entry['session']=Path(marker.read_text().strip()).name
                except OSError:pass
                session_folder = root / entry.get('session','__missing__')
                summary = load(session_folder / 'summary.json', {})
                failure = load(session_folder / 'failure.json', {})
                success = child.returncode == 0 and bool(summary.get('complete', bool(summary.get('applied'))))
                entry['status'] = 'stopped' if cancelled else 'completed' if success else 'failed'
                entry['reason'] = failure.get('message',failure.get('error'))
                entry['fit'] = {k:v for k,v in selected_fit(summary).items() if k != 'tracking'}
                ref = summary.get('reference_energy') or summary.get('reference') or {}
                entry['reference_fit'] = {k:v for k,v in (ref.get('fit') or {}).items() if k != 'tracking'}
                entry['report'] = next((name for name in ['report/report.pdf','report.pdf'] if (session_folder/name).exists()),None)
                entry['retained'] = summary.get('retained',summary.get('improvement_confirmed'))
                if success:learn_target(root,target,summary)
                publish()
                if not success and not plan.get('continue_on_error',False) and not cancelled:state['status']='failed';return
            if cancelled:break
        state['status'] = 'stopped' if cancelled else 'completed'
    except BaseException as e:
        if state['entries'] and state['entries'][-1]['status']=='running':state['entries'][-1].update(status='failed',reason=str(e))
        state.update(status='failed', error=str(e));raise
    finally:
        if child is not None and child.poll() is None:
            child.send_signal(signal.SIGINT);child.wait()  # wait for channel restore; never force-kill
        if cancelled:state['status']='stopped'
        state['ended_at']=time.time();publish()
        save(folder / 'summary.json',dict(complete=state['status']=='completed',status=state['status'],entries=state['entries']))
        write_report(folder,state)
        state['report']='report.pdf';publish()
        print('BATCH_RESULT',json.dumps(dict(session=folder.name,status=state['status'])),flush=True)
        lock.close()

if __name__ == '__main__':main()
