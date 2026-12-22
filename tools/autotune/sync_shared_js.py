"""Rebuild the tuner's shared peak and waveform functions from WebDAQ sources."""
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    root = Path(__file__).resolve().parents[2]
    frontend = root / 'frontend'
    compiler = frontend / 'node_modules/typescript/bin/tsc'
    if not compiler.is_file():
        raise SystemExit('Install frontend dependencies with npm ci before synchronizing shared functions')
    with tempfile.TemporaryDirectory(prefix='webdaq-tuner-js-') as directory:
        subprocess.run([
            'node', str(compiler), '--target', 'ES2020', '--module', 'commonjs',
            '--skipLibCheck', '--outDir', directory,
            'src/lib/peak-fit.ts', 'src/lib/trace-metrics.ts',
        ], cwd=frontend, check=True)
        for name in ('peak-fit.js', 'trace-metrics.js'):
            shutil.copyfile(Path(directory) / name, Path(__file__).parent / 'shared-js' / name)


if __name__ == '__main__':
    main()
