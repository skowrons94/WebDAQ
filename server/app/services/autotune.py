"""Local tuner process control and read-only scientific history. No shell inputs."""
try:
    import fcntl
except ImportError:
    fcntl = None
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from app.utils import processes

SESSION_RE = re.compile(r'^(agent|joint|pole-zero|guided|batch)-\d{8}-\d{6}$')


def read_json(path, default=None):
    try:
        if path.stat().st_size > 32_000_000:
            return default
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def atomic(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2, allow_nan=False))
    temp.replace(path)


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TunerManager:
    def __init__(self, root, profile, api_url):
        if fcntl is None or not sys.platform.startswith('linux'):
            raise ValueError('Adaptive tuning requires a Linux or WSL backend')
        self.root = Path(root).resolve()
        self.profile = Path(profile).resolve()
        self.api_url = api_url
        self.runtime = self.root / 'dashboard-runtime'
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.guard = threading.RLock()
        self.children = {}
        self.api_token = None
        self.defs = module(self.root / 'ui_parameters.py', 'tuner_ui_definitions')
        self.schema = module(self.root / 'target_schema.py', 'tuner_target_schema')
        self.space_type = module(self.root / 'parameter_space.py', 'tuner_parameter_space').ParameterSpace

    def session(self, name):
        if not SESSION_RE.fullmatch(name):
            raise ValueError('Invalid session')
        path = self.root / name
        if path.resolve().parent != self.root or not path.is_dir():
            raise ValueError('Session not found')
        return path

    def file(self, session, relative):
        folder = self.session(session)
        path = (folder / relative).resolve()
        if folder not in path.parents or path.suffix not in {'.pdf', '.png', '.json', '.csv', '.npz'} or not path.is_file():
            raise ValueError('File unavailable')
        return path

    def external_busy(self):
        with (self.root / 'agent.lock').open('a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                return True

    @staticmethod
    def identity(pid):
        try:
            raw = Path(f'/proc/{int(pid)}/stat').read_text().rsplit(')', 1)[1].split()
            return None if raw[0] == 'Z' else raw[19]
        except (OSError, ValueError, IndexError):
            return None

    def job(self):
        job = read_json(self.runtime / 'job.json', {})
        if not job:
            return None
        child = self.children.get(job['id'])
        if child:
            child.poll()  # reap completed children
        alive = self.identity(job['pid']) == job.get('identity') and job.get('identity') is not None
        session_file = self.runtime / (job['id'] + '.session')
        try:
            name = Path(session_file.read_text().strip()).name
            if SESSION_RE.fullmatch(name):
                job['session'] = name
        except OSError:
            pass
        queue = read_json(self.runtime / (job['id'] + '.queue.json'), {})
        if queue:job['queue'] = queue
        if not alive and job.get('status') in ('running', 'stopping'):
            folder = self.root / job.get('session', '__missing__')
            done = read_json(folder / 'summary.json', {})
            job['status'] = queue.get('status') if queue else ('completed' if done.get('complete') or done.get('applied') else ('stopped' if job['status'] == 'stopping' else 'failed'))
            job['ended_at'] = time.time()
            atomic(self.runtime / 'job.json', job)
        job['active'] = alive
        try:
            job['log'] = (self.runtime / (job['id'] + '.log')).read_text()[-14000:]
        except OSError:
            job['log'] = ''
        return job

    def catalog(self, initial):
        space = self.space_type(initial, True)
        result = []
        for p in self.defs.PARAMETERS:
            i = space.names.index(p['id'])
            item = dict(p)
            item.update(current=self.defs.display(p, space.origin[i]),
                        low=self.defs.display(p, space.lo[i]), high=self.defs.display(p, space.hi[i]))
            result.append(item)
        return result

    def validate(self, body, initial):
        if not isinstance(body, dict):
            raise ValueError('JSON configuration required')
        resume_checkpoint=body.get('resume_checkpoint')
        if resume_checkpoint is not None:
            if not isinstance(resume_checkpoint,str)or not re.fullmatch(r'freeze-\d{8}-\d{6}(?:-[a-f0-9]{6})?',resume_checkpoint):raise ValueError('Invalid checkpoint')
            checkpoint=self.root/'checkpoints'/resume_checkpoint
            if not(checkpoint/'checkpoint.json').is_file():raise ValueError('Checkpoint not found')
            frozen_meta=read_json(checkpoint/'checkpoint.json',{})
            if str(frozen_meta.get('board'))!=str(body.get('board','0'))or frozen_meta.get('channel')!=body.get('channel',1):raise ValueError('Checkpoint belongs to another target')
        auto_roi=body.get('auto_roi',False)
        if not isinstance(auto_roi,bool):raise ValueError('auto_roi must be boolean')
        shape_enabled=body.get('shape_enabled',False)
        if not isinstance(shape_enabled,bool):raise ValueError('shape_enabled must be boolean')
        kind = body.get('kind', 'adaptive')
        if kind not in ('adaptive', 'joint'):
            raise ValueError('Mode unsupported')
        def number(key, low, high, default, integer=False):
            value = body.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high or (integer and int(value) != value):
                raise ValueError(f'{key}: value must be between {low} and {high}')
            return int(value) if integer else float(value)
        auto_roi_max_width=number('auto_roi_max_width',20,4096,800,True)
        peak = number('peak', 1, 32766, 1320)
        roi = body.get('roi')
        if not isinstance(roi, list) or len(roi) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in roi):
            raise ValueError('ROI: specify minimum and maximum')
        if not 0 < roi[0] < peak < roi[1] < 32768 or roi[1] - roi[0] < 20:
            raise ValueError('ROI must contain the peak and at least 20 channels')
        trials = number('trials', 0 if resume_checkpoint else 1, 200, 25, True)
        reference_seconds = number('reference_seconds', 30, 7200, 1200, True)
        trial_seconds = number('trial_seconds', 30, 7200, 600, True)
        validation_seconds = number('validation_seconds', 30, 14400, 2400, True)
        reference_net = number('reference_net', 400, 200000, 4000, True)
        trial_net = number('trial_net', 400, 200000, 2000, True)
        validation_net = number('validation_net', 400, 200000, 8000, True)
        selected = body.get('parameters', [])
        config = {'enabled': [], 'bounds': {}}
        catalog = {p['id']: p for p in self.defs.PARAMETERS}
        if kind == 'adaptive':
            if not isinstance(selected, list) or not selected:
                raise ValueError('Select at least one parameter')
            for choice in selected:
                if not isinstance(choice, dict) or choice.get('id') not in catalog or choice['id'] in config['enabled']:
                    raise ValueError('Invalid or duplicate parameter')
                p = catalog[choice['id']]
                low, high = self.defs.raw(p, choice.get('low')), self.defs.raw(p, choice.get('high'))
                if not p['limits'][0] <= low < high <= p['limits'][1]:
                    raise ValueError(p['name'] + ': invalid bounds')
                config['enabled'].append(p['id'])
                config['bounds'][p['id']] = [low, high]
            space = self.space_type(initial, True)
            space.configure(config)
            if shape_enabled and 2*space.origin[0]+space.origin[1]+2*initial['reg_1138']['value_dec']+180>2*initial['reg_8020']['value_dec']:
                raise ValueError('Record too short to measure the trapezoid tail; increase record length before shape tuning')
            if not space.legal(space.origin):
                raise ValueError('Initial filter settings do not fit the timing windows or record length')
        if kind == 'joint':
            space=self.space_type(initial,True)
            if not space.legal(space.origin):raise ValueError('Configure a valid initial filter before guided tuning')
        return dict(kind=kind,resume_checkpoint=resume_checkpoint, auto_roi=auto_roi,auto_roi_max_width=auto_roi_max_width, shape_enabled=shape_enabled, peak=peak, roi=roi, trials=trials, reference_seconds=reference_seconds,
                    trial_seconds=trial_seconds, validation_seconds=validation_seconds,
                    reference_net=reference_net, trial_net=trial_net, validation_net=validation_net), config

    def targets(self, body):
        if not isinstance(body, dict):raise ValueError('JSON configuration required')
        targets = body.get('targets')
        if targets is None:targets = [dict(board=body.get('board','0'), channel=body.get('channel',1))]
        if not isinstance(targets,list) or not 1 <= len(targets) <= 128:raise ValueError('Select between 1 and 128 targets')
        result=[]
        for item in targets:
            if not isinstance(item,dict):raise ValueError('Invalid target')
            board,channel=self.schema.validate_target(item.get('board','0'),item.get('channel',1))
            merged=dict(body);merged.update(item);merged.update(board=board,channel=channel);result.append(merged)
        return result

    def start(self, body, initial, preflight):
        with self.guard, (self.runtime / 'control.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.freeze_status().get('active'):raise RuntimeError('Freeze in progress; wait for saving to finish')
            previous = self.job()
            if (previous and previous['active']) or self.external_busy():
                raise RuntimeError('An optimizer is already running, possibly from the terminal')
            targets=self.targets(body)
            repeat=body.get('repeat',1)
            if isinstance(repeat,bool) or not isinstance(repeat,int) or not 1<=repeat<=20:raise ValueError('Repetitions must be between 1 and 20')
            keep_going=body.get('continue_on_error',False)
            if not isinstance(keep_going,bool):raise ValueError('Invalid error policy')
            plan=[]
            for target in targets:
                registers=initial(target['board'],target['channel']) if callable(initial) else initial
                try:options,search=self.validate(target,registers)
                except ValueError as e:raise ValueError(f"B{target['board']}/Ch{target['channel']}: {e}")from e
                plan.append(dict(board=target['board'],channel=target['channel'],options=options,search=search))
            preflight()
            ident=uuid.uuid4().hex
            config_file=self.runtime/(ident+'.json')
            atomic(config_file,dict(targets=plan,repeat=repeat,continue_on_error=keep_going))
            script='queue_runner.py'
            args=[sys.executable,'-u',str(self.root/script),'--plan',str(config_file),'--state',str(self.runtime/(ident+'.queue.json'))]
            env=dict(os.environ)
            for key in ('ROOTSYS','PYTHONPATH'):env.pop(key,None)
            env['LUNADAQ_API_TOKEN']=self.api_token or ''
            env.update(LUNADAQ_API_URL=self.api_url,LUNADAQ_PROFILE_DIR=str(self.profile),LUNADAQ_TUNER_SESSION_FILE=str(self.runtime/(ident+'.session')))
            with (self.runtime/(ident+'.log')).open('wb') as log:
                process=subprocess.Popen(args,cwd=str(self.root),env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            job=dict(id=ident,pid=process.pid,identity=self.identity(process.pid),status='running',kind='batch',created_at=time.time(),
                     targets=[dict(board=t['board'],channel=t['channel'],kind=t['options']['kind']) for t in plan],repeat=repeat,script=script)
            self.children[ident]=process
            atomic(self.runtime/'job.json',job)
            return self.job()

    def freeze_status(self):
        data=read_json(self.runtime/'freeze-job.json',{})
        if data.get('active') and data.get('owner_pid')!=os.getpid():
            data.update(active=False,status='failed',error='Backend restarted during freeze; preliminary snapshot preserved')
            atomic(self.runtime/'freeze-job.json',data)
        return data

    def list_checkpoints(self):
        result=[];directory=self.root/'checkpoints'
        if not directory.exists():return result
        for folder in sorted(directory.iterdir(),reverse=True):
            if not re.fullmatch(r'freeze-\d{8}-\d{6}(?:-[a-f0-9]{6})?',folder.name)or not folder.is_dir()or folder.is_symlink():continue
            meta=read_json(folder/'checkpoint.json',{})
            if meta.get('status')=='paused':result.append(dict(id=folder.name,**{k:meta.get(k)for k in ['status','source_session','board','channel','created_at','observations','completed_trials','requested_trials','remaining_trials','conflicts']}))
        return result[:100]

    def freeze(self):
        with self.guard:
            if self.freeze_status().get('active'):raise RuntimeError('Freeze already in progress')
            job=self.job()
            if not job or not job.get('active'):raise RuntimeError('No active scan to freeze')
            plan=read_json(self.runtime/(job['id']+'.json'),{})
            targets=plan.get('targets',[])
            if len(targets)!=1 or plan.get('repeat',1)!=1 or targets[0]['options']['kind']!='adaptive':raise ValueError('Freezing requires a single adaptive target without repeated queue cycles')
            control=module(self.root/'checkpoint_control.py','tuner_checkpoint_control')
            state=dict(active=True,status='freezing',stage='Capturing current state',owner_pid=os.getpid(),job_id=job['id'],started_at=time.time())
            atomic(self.runtime/'freeze-job.json',state)
            api_token=self.api_token
            def worker():
                def progress(stage):
                    state['stage']=stage;atomic(self.runtime/'freeze-job.json',state)
                try:
                    client=control.LocalClient(self.api_url,self.profile,api_token)
                    name,meta=control.freeze(self.root,client,job,self.stop,progress)
                    state.update(active=False,status='paused',checkpoint=name,completed_trials=meta['completed_trials'],remaining_trials=meta['remaining_trials'])
                except Exception as exc:state.update(active=False,status='failed',error=str(exc))
                finally:atomic(self.runtime/'freeze-job.json',state)
            threading.Thread(target=worker,daemon=True,name='tuner-freeze').start()
            return state

    def resume(self,name,initial,preflight):
        with self.guard:
            if not isinstance(name,str)or not re.fullmatch(r'freeze-\d{8}-\d{6}(?:-[a-f0-9]{6})?',name):raise ValueError('Invalid checkpoint')
            folder=self.root/'checkpoints'/name
            if folder.is_symlink():raise ValueError('Invalid checkpoint')
            control=module(self.root/'checkpoint_control.py','tuner_checkpoint_resume_control')
            meta=read_json(folder/'checkpoint.json',{})
            control.check_frozen(folder,initial(str(meta.get('board','0')),meta.get('channel',1)))
            # prepare() uses the same canonical parameter definitions as this manager.
            import sys
            if str(self.root)not in sys.path:sys.path.insert(0,str(self.root))
            from resume_checkpoint import prepare
            _,body=prepare(folder)
            result=self.start(body,initial,lambda:preflight(self.targets(body)))
            atomic(folder/'resume-job.json',dict(job_id=result['id'],resumed_at=time.time()))
            return result

    def stop(self):
        with self.guard:
            job = self.job()
            if not job or not job['active']:
                raise RuntimeError('No managed optimizer is running')
            command = Path(f"/proc/{job['pid']}/cmdline").read_bytes().split(b'\0')
            if str(self.root / job['script']).encode() not in command:
                raise RuntimeError('Process identity could not be verified; no signal sent')
            # Keep the process alive through stop/restore/report; never SIGKILL.
            if not processes.interrupt(job['pid']):
                raise RuntimeError('Could not request graceful tuner cleanup; process left running')
            job.pop('log', None)
            job['status'] = 'stopping'
            atomic(self.runtime / 'job.json', job)
            return dict(status='stopping', message='Stop requested; waiting for cleanup and report')

    def list_sessions(self):
        result = []
        for p in sorted(self.root.iterdir(), key=lambda p: p.name[-15:], reverse=True):
            if not SESSION_RE.fullmatch(p.name) or not p.is_dir() or p.is_symlink():
                continue
            summary = read_json(p / 'summary.json', {})
            manifest = read_json(p / 'report/manifest.json', {})
            failure = read_json(p / 'failure.json', {})
            result.append(dict(id=p.name, kind=p.name.rsplit('-', 2)[0], complete=bool(summary.get('complete', bool(summary.get('applied')))),
                               retained=summary.get('retained', summary.get('improvement_confirmed')),
                               pending=(p / 'pending-energy.json').exists(), failed=bool(failure),
                               count=manifest.get('observations'), target=read_json(p/'target.json',{'board':'0','channel':1} if not p.name.startswith('batch-') else None), report=self.report_path(p)))
        return result[:100]

    @staticmethod
    def report_path(folder):
        for name in ('report/report.pdf', 'report.pdf'):
            if (folder / name).is_file():
                return name
        return None

    def normalize(self, row, initial, index, phase):
        registers = {k: v.get('value_dec') for k, v in initial.items() if isinstance(v, dict)}
        registers.update(row.get('registers', {}))
        for field, key in [('rise_samples', 'reg_115C'), ('flat_samples', 'reg_1160'), ('tau_samples', 'reg_1168')]:
            if field in row:
                registers[key] = row[field]
        params = {}
        control = registers.get('reg_1180')
        for p in self.defs.PARAMETERS:
            raw = registers.get(p['id'])
            if p['id'] == 'peak_mean': raw = (control >> 12) & 3 if control is not None else None
            if p['id'] == 'baseline_mean': raw = (control >> 20) & 7 if control is not None else None
            if p['id'] == 'smoothing_exp': raw = int(math.log2(registers['reg_1154'])) if registers.get('reg_1154', 0) > 0 else None
            try: params[p['id']] = self.defs.display(p, raw) if raw is not None else None
            except (IndexError, ValueError): params[p['id']] = None
        f = row.get('fit') or {}
        q = row.get('acquisition_quality') or {}
        shape=row.get('shape_quality')or{}
        rate = row.get('rates') or {}
        pileup = q.get('pileup_pct', row.get('pileup_pct'))
        if pileup is None and rate.get('event_rate'):
            pileup = 100 * rate.get('pileup_rate', 0) / rate['event_rate']
        return dict(index=index, label=row.get('label', str(index)), phase=phase, valid=bool(row.get('valid')),
                    params=params, registers=registers, resolution=f.get('resolution_pct'), resolution_error=f.get('resolution_err_pct'),
                    centroid=f.get('centroid'), fwhm=f.get('fwhm'), net=f.get('net'), roi=f.get('roi'),
                    score=row.get('objective', row.get('score')), pileup=pileup, rms=shape.get('model_rmse_pct',row.get('model_rmse_pct')),
                    overshoot=shape.get('overshoot_pct',row.get('overshoot_pct')), undershoot=shape.get('undershoot_pct',row.get('undershoot_pct')), tail=shape.get('tail_pct',row.get('tail_pct')), tilt=shape.get('tilt_pct'), shape_valid=shape.get('valid'), shape_score=shape.get('score'), shape_penalty=q.get('shape_penalty'),
                    elapsed=row.get('elapsed_s'), target_reached=row.get('target_reached'),
                    warning=f.get('warning') or shape.get('reason'), tracking=(row.get('tracking') or {}).get('reason'))

    def details(self, name):
        folder = self.session(name)
        initial = read_json(folder / 'initial-config.json', {})
        batch=read_json(folder/'batch-status.json',{})
        if batch:
            raw_rows=[(dict(r,label=f"cycle-{r['cycle']}-B{r['board']}-Ch{r['channel']}",valid=r['status']=='completed'), 'energy') for r in batch.get('entries',[])]
        elif (folder / 'shape-observations.json').exists():
            shape_rows = read_json(folder / 'combined-shape-observations.json', read_json(folder / 'shape-observations.json', []))
            energy_rows = read_json(folder / 'combined-energy-observations.json', read_json(folder / 'energy-observations.json', []))
            raw_rows = [(r, 'shape') for r in shape_rows] + [(r, 'energy') for r in energy_rows]
        else:
            raw_rows = [(r, 'shape' if 'tau_samples' in r else 'energy') for r in read_json(folder / 'observations.json', [])]
        rows = [self.normalize(r, initial, i, phase) for i, (r, phase) in enumerate(raw_rows)]
        for r in rows:
            options = [f"report/steps/{r['index']:03d}_{r['label']}.png", r['label'] + '.png']
            r['image'] = next((p for p in options if (folder / p).is_file()), None)
            timing = f"report/steps/{r['index']:03d}_{r['label']}-timing.png"
            r['timing_image'] = timing if (folder / timing).is_file() else None
            shape_image=f"report/steps/{r['index']:03d}_{r['label']}-shape.png"
            r['shape_image']=shape_image if (folder/shape_image).is_file()else None
        summary = read_json(folder / 'summary.json', {})
        sensitivity_path=self.root/'sensitivity.py'
        learning=module(sensitivity_path,'tuner_sensitivity').session(folder) if sensitivity_path.exists() and not batch else None
        saved_learning=read_json(folder/'sensitivity.json',None)
        if saved_learning:learning=saved_learning
        # Do not return hundreds of per-waveform metrics embedded in summaries.
        simple_summary = {k: v for k, v in summary.items() if k not in ('reference_shape', 'validation_shape', 'reference_energy', 'validation_energy', 'reference', 'selected', 'validation')}
        return dict(id=name, auto_roi=read_json(folder/'auto-roi.json',None), sensitivity=learning, target=read_json(folder/'target.json',{'board':'0','channel':1} if not batch else None), batch=batch or None, rows=rows, live=read_json(folder / 'live-status.json', {}), summary=simple_summary,
                    failure=read_json(folder / 'failure.json', {}), report=self.report_path(folder),
                    initial=self.normalize({}, initial, -1, 'initial')['params'])

    def live_plot(self,name):
        folder=self.session(name)
        return module(self.root/'live_fit.py','tuner_live_fit').view(folder)

    def plot(self, name, index):
        folder = self.session(name)
        detail = self.details(name)
        if not 0 <= index < len(detail['rows']):
            raise ValueError('Measurement not found')
        row = detail['rows'][index]
        label = row['label']
        if not re.fullmatch(r'[A-Za-z0-9_-]+', label):
            raise ValueError('Invalid label')
        hist = read_json(folder / (label + '-hist.json'), [])
        wave = read_json(folder / (label + '-wave.json'), {}).get('fArray', [])[1:-1]
        if not wave and (folder / (label + '-probes.json')).is_file():
            wave = read_json(folder / (label + '-probes.json'), {}).get('1', {}).get('fArray', [])[1:-1]
        spectrum = []
        roi = []
        if len(hist) > 2:
            bins = hist[1:-1]
            step = max(1, len(bins) // 1500)
            spectrum = [dict(x=i, y=sum(bins[i:i + step])) for i in range(0, len(bins), step)]
            low, high = row.get('roi') or [0, min(4000, len(bins))]
            roi = [dict(x=i, y=bins[i]) for i in range(max(0, int(low)), min(len(bins), int(high) + 1))]
        return dict(spectrum=spectrum, roi=roi, waveform=[dict(x=i * .01, y=v) for i, v in enumerate(wave)], row=row)
