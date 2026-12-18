"""Dashboard tests: no CAEN device, no API requests and no real subprocesses."""

import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

SERVICE = Path(__file__).resolve().parents[1] / 'app/services/autotune.py'
spec = importlib.util.spec_from_file_location('autotune_service_test', SERVICE)
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.root = base / 'autotune'
        self.root.mkdir()
        self.profile = base / 'hardware'
        self.profile.mkdir()
        sources = Path(__file__).resolve().parents[2] / 'tools/autotune'
        if not (sources / 'ui_parameters.py').exists():
            self.skipTest('Local tuner engine is not installed')
        for name in ['ui_parameters.py', 'parameter_space.py', 'target_schema.py']:
            shutil.copy2(sources / name, self.root / name)
        values = dict(reg_115C=120, reg_1160=160, reg_1168=32, reg_1164=40,
                      reg_1180=0xE31100C, reg_116C=28, reg_1154=8,
                      reg_1174=30, reg_1158=12, reg_1138=100, reg_8020=800)
        self.initial = {k: {'value_dec': v} for k, v in values.items()}
        self.m = service.TunerManager(self.root, self.profile, 'http://127.0.0.1:5001')
        self.body = dict(peak=1320, roi=[1145, 1495], trials=10,
                         parameters=[dict(id='reg_1168', low=160, high=640)])

    def tearDown(self):
        self.temp.cleanup()

    def test_unsupported_platform_does_not_break_server_import(self):
        with patch.object(service, 'fcntl', None):
            with self.assertRaisesRegex(ValueError, 'Linux or WSL'):
                service.TunerManager(self.root, self.root, 'http://127.0.0.1:5001')

    def test_mask_really_freezes_unchecked_parameters(self):
        _, config = self.m.validate(self.body, self.initial)
        s = self.m.space_type(self.initial, True)
        s.configure(config)
        import numpy as np
        self.assertTrue(np.all(np.isfinite(s.encode(s.origin))))
        self.assertEqual(config['enabled'], ['reg_1168'])
        for q in s.coordinates(s.origin):
            changed = [s.names[i] for i in range(len(q)) if q[i] != s.origin[i]]
            self.assertEqual(changed, ['reg_1168'])
        self.assertTrue(s.legal(s.origin))

    def test_discrete_search_finishes_when_no_candidates_remain(self):
        import ast
        import numpy as np
        source = Path(__file__).resolve().parents[2] / 'tools/autotune/adaptive_agent.py'
        fn = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'candidate')
        space = self.m.space_type(self.initial, True)
        space.configure({'enabled': ['peak_mean'], 'bounds': {'peak_mean': [0, 3]}})
        observations = []
        for code in [0, 1, 2]:
            v = space.origin.copy();v[space.names.index('peak_mean')] = code
            observations.append(dict(x=space.encode(v), valid=False))
        namespace = dict(np=np, space=space, observations=observations,
                         rng=np.random.default_rng(42), lo=space.lo, hi=space.hi, encode=space.encode)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
        proposal, reason = namespace['candidate']({'parameters': space.origin.tolist()})
        self.assertIsNone(proposal)
        self.assertIn('measured', reason['reason'])

    def test_gui_worker_never_stops_a_concurrent_run(self):
        import ast
        import os
        source = Path(__file__).resolve().parents[2] / 'tools/autotune/adaptive_agent.py'
        guard = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.If) and isinstance(n.test, ast.Call) and n.test.args and isinstance(n.test.args[0], ast.Constant) and n.test.args[0].value == '/experiment/get_run_status')
        client = Mock();client.get.return_value = True
        with patch.dict(os.environ, {'LUNADAQ_TUNER_SESSION_FILE': str(self.root / 'session')}):
            with self.assertRaises(RuntimeError):
                exec(compile(ast.Module(body=[guard], type_ignores=[]), str(source), 'exec'), dict(c=client, os=os))
        client.get.assert_called_once_with('/experiment/get_run_status')

    def test_germanium_ranges_are_derived_from_its_own_settings(self):
        initial={k:dict(v)for k,v in self.initial.items()}
        for key,value in dict(reg_115C=400,reg_1160=575,reg_1168=5500,reg_1164=356,reg_8020=2048).items():initial[key]['value_dec']=value
        parameters={p['id']:p for p in self.m.catalog(initial)}
        self.assertEqual(parameters['reg_1168']['current'],55000)
        self.assertGreater(parameters['reg_1168']['high'],55000)
        space=self.m.space_type(initial,True)
        self.assertTrue(space.legal(space.origin))

    def test_queue_reads_each_targets_initial_registers(self):
        body=dict(self.body,targets=[dict(board='0',channel=1),dict(board='2',channel=4,peak=900,roi=[700,1100])],repeat=3)
        initial=Mock(return_value=self.initial)
        child=Mock(pid=12345678);child.poll.return_value=None
        with patch.object(self.m,'external_busy',return_value=False),patch.object(self.m,'identity',return_value='token'),patch.object(service.subprocess,'Popen',return_value=child)as launch:
            self.m.start(body,initial,lambda:None)
        self.assertEqual(initial.call_args_list[0].args,('0',1))
        self.assertEqual(initial.call_args_list[1].args,('2',4))
        args=launch.call_args.args[0];plan=json.loads(Path(args[args.index('--plan')+1]).read_text())
        self.assertEqual(plan['repeat'],3)
        self.assertEqual([t['options']['peak']for t in plan['targets']],[1320,900])

    def test_invalid_queue_target_prevents_any_launch(self):
        for target in [dict(board='../bad',channel=1),dict(board='0',channel=True),dict(board='0',channel=8)]:
            with self.assertRaises(ValueError):self.m.targets(dict(self.body,targets=[target]))
        child=Mock()
        with patch.object(self.m,'external_busy',return_value=False),patch.object(service.subprocess,'Popen',child):
            with self.assertRaises(ValueError):self.m.start(dict(self.body,repeat=0),self.initial,lambda:None)
            child.assert_not_called()

    def test_limits_must_include_current_value(self):
        self.body['parameters'][0].update(low=400, high=640)
        with self.assertRaises(ValueError):
            self.m.validate(self.body, self.initial)

    def test_rejects_bad_units_and_nonfinite_values(self):
        for value in [321, float('nan'), '320; touch /tmp/no', True]:
            self.body['parameters'][0]['low'] = value
            with self.assertRaises(ValueError):
                self.m.validate(self.body, self.initial)

    def test_rejects_unknown_and_duplicate_parameters(self):
        self.body['parameters'].append(self.body['parameters'][0].copy())
        with self.assertRaises(ValueError): self.m.validate(self.body, self.initial)
        self.body['parameters'] = [dict(id='reg_8100', low=0, high=1)]
        with self.assertRaises(ValueError): self.m.validate(self.body, self.initial)

    def test_no_second_agent_or_preflight_failure_launch(self):
        with patch.object(self.m, 'external_busy', return_value=True), patch.object(service.subprocess, 'Popen') as launch:
            with self.assertRaises(RuntimeError): self.m.start(self.body, self.initial, lambda: None)
            launch.assert_not_called()
        with patch.object(self.m, 'external_busy', return_value=False), patch.object(service.subprocess, 'Popen') as launch:
            with self.assertRaises(RuntimeError): self.m.start(self.body, self.initial, Mock(side_effect=RuntimeError('run active')))
            launch.assert_not_called()

    def test_safe_process_args_and_owned_stop(self):
        child = Mock(pid=12345678)
        child.poll.return_value = None
        with patch.object(self.m, 'external_busy', return_value=False), patch.object(self.m, 'identity', return_value='start-token'), patch.object(service.subprocess, 'Popen', return_value=child) as launch:
            job = self.m.start(self.body, self.initial, lambda: None)
            args = launch.call_args.args[0]
            self.assertIsInstance(args, list)
            self.assertIn('--plan', args)
            plan=json.loads(Path(args[args.index('--plan')+1]).read_text())
            self.assertEqual(plan['targets'][0]['search']['enabled'],['reg_1168'])
            self.assertNotIn('shell', launch.call_args.kwargs)
            self.assertTrue(job['active'])
            with patch.object(Path, 'read_bytes', return_value=str(self.root / 'queue_runner.py').encode() + b'\0'), patch.object(service.processes, 'interrupt', return_value=True) as interrupt:
                self.m.stop()
                interrupt.assert_called_once_with(child.pid)

    def test_reused_pid_is_never_signalled(self):
        service.atomic(self.m.runtime / 'job.json', dict(id='test', pid=123, identity='old', status='running', script='adaptive_agent.py'))
        with patch.object(self.m, 'identity', return_value='new'), patch.object(service.processes, 'interrupt') as interrupt:
            with self.assertRaises(RuntimeError): self.m.stop()
            interrupt.assert_not_called()

    def test_session_traversal_and_symlink_are_rejected(self):
        folder = self.root / 'agent-20261209-120000'
        folder.mkdir()
        secret = self.root.parent / 'secret.json'
        secret.write_text('{}')
        (folder / 'escape.json').symlink_to(secret)
        for name in ['../hardware', 'agent-20261209-120000/..']:
            with self.assertRaises(ValueError): self.m.session(name)
        for file in ['../../secret.json', 'escape.json', '../secret.json']:
            with self.assertRaises(ValueError): self.m.file(folder.name, file)

    def test_historical_rows_use_real_units(self):
        folder = self.root / 'agent-20261209-120000'
        folder.mkdir()
        (folder / 'initial-config.json').write_text(json.dumps(self.initial))
        (folder / 'observations.json').write_text(json.dumps([dict(label='reference', valid=False, fit=dict(centroid=1320, resolution_pct=9.4), registers={'reg_1168': 40})]))
        (folder / 'summary.json').write_text(json.dumps(dict(complete=False, applied={'reg_1168': 32})))
        row = self.m.details(folder.name)['rows'][0]
        self.assertEqual(row['params']['reg_1168'], 400)
        self.assertEqual(row['params']['smoothing_exp'], 16)
        self.assertEqual(row['params']['peak_mean'], 4)
        self.assertEqual(row['params']['baseline_mean'], 256)
        self.assertFalse(self.m.list_sessions()[0]['complete'])


if __name__ == '__main__': unittest.main()

class ShapeOptionTest(unittest.TestCase):
    setUp=DashboardTest.setUp
    tearDown=DashboardTest.tearDown
    def test_shape_flag_is_validated_and_record_must_include_tail(self):
        options,_=self.m.validate({**self.body,'shape_enabled':True},self.initial)
        self.assertTrue(options['shape_enabled'])
        with self.assertRaises(ValueError):self.m.validate({**self.body,'shape_enabled':'yes'},self.initial)
        short={**self.initial,'reg_8020':{'value_dec':350}}
        with self.assertRaisesRegex(ValueError,'Record too short'):self.m.validate({**self.body,'shape_enabled':True},short)
