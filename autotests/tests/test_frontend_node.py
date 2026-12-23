"""Frontend tests: runs the project's existing Node test suite (`node --test`)."""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from helpers import FRONTEND_DIR

pytestmark = pytest.mark.frontend

NODE = shutil.which('node')


def test_existing_frontend_node_suite_passes():
    if not NODE:
        pytest.fail('node executable not found in PATH; frontend tests need Node.js >= 20')
    process = subprocess.run(
        [NODE, '--test'],
        cwd=str(FRONTEND_DIR),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=120,
    )
    output = (process.stdout or '') + '\n' + (process.stderr or '')
    assert process.returncode == 0, f'node --test failed:\n{output}'

    total = re.search(r'tests (\d+)', output)
    passed = re.search(r'pass (\d+)', output)
    failed = re.search(r'fail (\d+)', output)
    assert total and passed and failed, f'could not parse node test summary:\n{output}'
    assert int(total.group(1)) >= 16, output
    assert int(passed.group(1)) >= 16, output
    assert int(failed.group(1)) == 0, output
    assert int(passed.group(1)) == int(total.group(1)), output
