"""
The shape of the server, checked (see CLAUDE.md, "Architecture").

Each rule lists the files that break it today. The lists only shrink: a new
file that breaks a rule fails here, and so does a listed file that no longer
breaks it (take it off the list). When a list is empty, the rule holds
everywhere.
"""
import ast
import os
import re
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app')


def _files():
    for folder, _dirs, names in os.walk(APP):
        for name in names:
            if name.endswith('.py'):
                path = os.path.join(folder, name)
                yield os.path.relpath(path, os.path.dirname(APP)).replace(os.sep, '/'), path


def _source(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def _module_of(rel):
    return rel[:-3].replace('/', '.').removesuffix('.__init__')


def _imports(rel, tree):
    """Absolute names of the modules a file imports from."""
    package = _module_of(rel) if rel.endswith('__init__.py') else _module_of(rel).rsplit('.', 1)[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split('.')
                base = '.'.join(parts[:len(parts) - (node.level - 1)])
                full = f'{base}.{node.module}' if node.module else base
            else:
                full = node.module or ''
            yield full
            for alias in node.names:
                yield f'{full}.{alias.name}'


# 1. Routes are the outside of the server: only app/__init__.py registers them.
#    Logic that another module needs lives in a service or a domain package.
ROUTES_IMPORTED = {'app/routes/analysis.py'}

# 2. Settings files (conf/) are read and written through utils/conf_files.py:
#    a last good copy, damaged files set aside and listed.
CONF_DIRECT = {
    # Reads the raw text of a file that is no longer JSON to recover its identifier.
    'app/services/experiment_info.py',
}

# 3. Only one place ends a run (writes its end time).
END_TIME_WRITTEN = set()

# 4. The kind of a board is asked in one place (the boards package).
BOARD_KIND_ASKED = set()
BOARD_KIND_HOME = ('app/boards/',)
END_TIME_HOME = ('app/runs/close.py',)

# 5. No file grows past 1000 lines; these are split by the restructuring.
LONG_FILES = {
    'app/services/alerting.py',
    'app/services/audit.py', 'app/services/backup.py',
    'app/services/coincidences.py', 'app/services/dataset.py',
    'app/services/diagnostics.py', 'app/services/metric_store.py',
}
MAX_LINES = 1000

# 6. The boards domain uses neither the runs domain, the readers nor a route module.
BOARDS_IMPORT = set()
_NOT_FOR_BOARDS = ('app.runs', 'app.readers', 'app.routes')

# 7. The readers domain uses neither the boards nor a route module: it learns
#    about runs from app.runs (the run-state listener, the run's records).
READERS_IMPORT = set()
_NOT_FOR_READERS = ('app.boards', 'app.routes')

_KIND_CHECK = re.compile(r"""is_sis3316\(|is_plugin_board\(|['"]sis3316['"]\s*(==|!=)|(==|!=)\s*['"]sis3316['"]""")
_CONF_HOME = ('app/utils/conf_files.py', 'app/utils/board_files.py')
_IO_CALLS = {'open', 'write_json_atomic'}


def _is_conf_path(node, names):
    """A path expression that names something in conf/: a literal, an
    f-string or os.path.join starting with conf, or a name given one."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.startswith('conf/') or node.value == 'conf'
    if isinstance(node, ast.JoinedStr) and node.values:
        return _is_conf_path(node.values[0], names)
    if isinstance(node, ast.Call) and getattr(node.func, 'attr', None) == 'join' and node.args:
        return _is_conf_path(node.args[0], names)
    if isinstance(node, ast.BinOp):
        return _is_conf_path(node.left, names)
    if isinstance(node, ast.Name):
        return node.id in names
    return False


def _touches_conf(tree):
    names = set()
    for node in ast.walk(tree):                     # names (any scope) given a conf/ path
        if isinstance(node, ast.Assign) and _is_conf_path(node.value, names):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            func = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, 'attr', None)
            if func in _IO_CALLS and _is_conf_path(node.args[0], names):
                return True
    return False


def _measure():
    found = {'routes': set(), 'conf': set(), 'end_time': set(), 'kind': set(), 'long': set(), 'boards': set(),
             'readers': set()}
    for rel, path in _files():
        text = _source(path)
        tree = ast.parse(text)
        if rel != 'app/__init__.py' and any(
                name == 'app.routes' or name.startswith('app.routes.') for name in _imports(rel, tree)):
            found['routes'].add(rel)
        if rel not in _CONF_HOME and _touches_conf(tree):
            found['conf'].add(rel)
        for node in ast.walk(tree):
            targets = (node.targets if isinstance(node, ast.Assign)
                       else [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
            if rel not in END_TIME_HOME and any(
                    isinstance(x, ast.Attribute) and x.attr == 'end_time' for t in targets for x in ast.walk(t)):
                found['end_time'].add(rel)
        if not rel.startswith(BOARD_KIND_HOME) and _KIND_CHECK.search(text):
            found['kind'].add(rel)
        if text.count('\n') > MAX_LINES:
            found['long'].add(rel)
        if rel.startswith('app/boards/') and any(
                name == home or name.startswith(home + '.') for name in _imports(rel, tree) for home in _NOT_FOR_BOARDS):
            found['boards'].add(rel)
        if rel.startswith('app/readers/') and any(
                name == home or name.startswith(home + '.') for name in _imports(rel, tree) for home in _NOT_FOR_READERS):
            found['readers'].add(rel)
    return found


class Architecture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.found = _measure()

    def check(self, rule, allowed, why):
        found = self.found[rule]
        new = sorted(found - allowed)
        fixed = sorted(allowed - found)
        self.assertFalse(new, f'{why}\nNew: {new}')
        self.assertFalse(fixed, f'These no longer break the rule: take them off its list in '
                                f'tests/test_architecture.py.\n{fixed}')

    def test_routes_are_imported_by_the_app_only(self):
        self.check('routes', ROUTES_IMPORTED, 'A module imports a route module. Move what it needs into a service.')

    def test_settings_files_go_through_conf_files(self):
        self.check('conf', CONF_DIRECT, 'A module reads or writes conf/ itself. Use utils/conf_files.py.')

    def test_one_place_ends_a_run(self):
        self.check('end_time', END_TIME_WRITTEN, 'A module writes a run\'s end time. Close runs in one place.')

    def test_the_kind_of_a_board_is_asked_in_one_place(self):
        self.check('kind', BOARD_KIND_ASKED, 'A module checks the kind of a board itself.')

    def test_no_file_grows_past_a_thousand_lines(self):
        self.check('long', LONG_FILES, f'A file is longer than {MAX_LINES} lines. Split it by what it does.')

    def test_the_boards_use_neither_runs_nor_routes(self):
        self.check('boards', BOARDS_IMPORT, 'A module of app/boards imports app.runs, app.readers or a route '
                                            'module. The runs use the boards, not the other way round.')

    def test_the_readers_use_neither_boards_nor_routes(self):
        self.check('readers', READERS_IMPORT, 'A module of app/readers imports app.boards or a route module. '
                                              'The readers learn about runs from app.runs.')



if __name__ == '__main__':
    unittest.main()
