"""
The run summary of the logbook: a Markdown table of runs.

* one row per run, in the order asked, with start, duration, type, target,
  the experiment's parameters with their units, the charge and the ROI counts
  at the end of each run;
* a column empty for every run is left out; a run not found is listed apart;
* "12, 15-18" is understood, and a typing mistake is a 400, not a 500;
* without runs, the latest run; a viewer may ask for it.
"""

import json
import os
import re
import unittest
from datetime import timedelta

import tests  # noqa: F401  (scratch installation directory and run database)

from app import db                                           # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.services import run_fields, run_summary             # noqa: E402
from tests.test_logbook import LogbookCase                   # noqa: E402


class Parsing(unittest.TestCase):
    def test_numbers_and_ranges(self):
        self.assertEqual(run_summary.parse_runs('12, 15-17 12'), [12, 15, 16, 17])
        self.assertEqual(run_summary.parse_runs('9-7'), [7, 8, 9])
        self.assertEqual(run_summary.parse_runs(''), [])
        for bad in ('x', '1-', '3,,a', '1-1000'):
            with self.assertRaises(run_summary.RunSummaryError, msg=bad):
                run_summary.parse_runs(bad)


class Table(LogbookCase):
    def summary(self, runs=None, auth=None, expect=200):
        r = self.client.get('/logbook/run_summary', headers=auth or self.vera,
                            query_string={'runs': runs} if runs is not None else {})
        self.assertEqual(r.status_code, expect, r.get_json())
        return r.get_json()

    def rows(self, markdown):
        # Cells split on | but not on an escaped \|.
        return [[c.strip() for c in re.split(r'(?<!\\)\|', line.strip()[1:-1])] for line in markdown.splitlines()]

    def test_one_row_per_run_with_what_was_recorded(self):
        out = self.summary('41,42,99')
        self.assertEqual(out['runs'], [41, 42])
        self.assertEqual(out['missing'], [99])
        header, rule, first, second = self.rows(out['markdown'])
        self.assertEqual(header, ['Run', 'Start', 'Duration', 'Type', 'Run name', 'Charge (µC)', 'Flag'])
        self.assertTrue(rule[0].startswith('---'))
        self.assertEqual(first[0], '41')
        self.assertEqual(first[2], '1 h 00 min')
        self.assertEqual(first[3], 'Long run')
        self.assertEqual(first[4], 'LiF target')
        self.assertEqual(first[5], '12.50')
        self.assertEqual(first[6], 'good')
        self.assertEqual(second[2], 'running')          # no end time
        self.assertEqual(second[5], '')

    def test_one_charge_unit_for_the_column(self):
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=42).first().accumulated_charge = 1510.0
            db.session.commit()
        header, _, first, second = self.rows(self.summary('41,42')['markdown'])
        self.assertIn('Charge (mC)', header)
        self.assertEqual(first[header.index('Charge (mC)')], '0.013')
        self.assertEqual(second[header.index('Charge (mC)')], '1.510')

    def test_the_experiments_parameters_with_their_units_and_the_roi_counts(self):
        fields = run_fields.clean_fields([{'key': 'gas_pressure', 'label': 'Gas pressure', 'type': 'number',
                                           'unit': 'mbar'}, {'key': 'beam', 'label': 'Beam', 'type': 'text'}])
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=41).first()
            run_fields.apply(run, {'gas_pressure': '0.35', 'beam': 'alpha | p'}, fields)
            db.session.commit()
        folder = os.path.join('data', 'run41')
        os.makedirs(folder, exist_ok=True)
        about = {'histogram': 'h1', 'roi': 'r1', 'low': 400, 'high': 600, 'pileup': True,
                 'saturated': True, 'recorded': [[0, None]]}
        with open(os.path.join(folder, 'roi_history.csv'), 'w', encoding='utf-8') as f:
            f.write('# ROI history of run 41, started 2026-03-14T08:00:00. One row every 10 s.\n')
            f.write(f'# column "Peak 478": {json.dumps(about)[1:-1].join("{}")}\n')
            f.write('time_s,charge_uC,Peak 478\n0,0,0\n10,1.2,150\n20,2.5,\n')
        header, _, first, _ = self.rows(self.summary('41-42')['markdown'])
        self.assertIn('Gas pressure (mbar)', header)
        self.assertIn('Beam', header)
        self.assertIn('Peak 478 (counts)', header)
        self.assertEqual(first[header.index('Gas pressure (mbar)')], '0.35')
        self.assertEqual(first[header.index('Peak 478 (counts)')], '150')
        # A | in a value does not split the cell.
        self.assertIn('alpha \\| p', self.summary('41')['markdown'])

    def test_the_latest_run_without_a_list_and_a_mistake_is_a_400(self):
        self.assertEqual(self.summary()['runs'], [42])
        self.assertIn('error', self.summary('12a', expect=400))
        self.assertEqual(self.summary('500'), {'markdown': '', 'runs': [], 'missing': [500]})

    def test_a_running_run_and_no_runs_at_all(self):
        with self.app.app_context():
            RunMetadata.query.delete()
            db.session.commit()
        self.assertEqual(self.summary(), {'markdown': '', 'runs': [], 'missing': []})


if __name__ == '__main__':
    unittest.main()
