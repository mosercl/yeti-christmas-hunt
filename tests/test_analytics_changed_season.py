"""Run the project's actual changed-season fixture in the simulated browser.

Extract just the fixture function because the original browser test executes
Chromium on import. No changes are written to the current season.
"""
import ast, json, re, shutil, subprocess, tempfile
from pathlib import Path
root = Path(__file__).resolve().parents[1]
module = ast.parse((root/'tests/test_offline.py').read_text())
fixture = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == 'changed_season')
namespace = {'re': re, 'json': json}
exec(compile(ast.Module(body=[fixture], type_ignores=[]), 'fixture', 'exec'), namespace)
key = re.search(r"const key\s*=\s*['\"]([^'\"]+)", (root/'game.js').read_text())[1]
with tempfile.TemporaryDirectory() as temp:
    site = Path(temp)/'site'
    shutil.copytree(root, site, ignore=shutil.ignore_patterns('.git', '__pycache__'))
    namespace['changed_season'](site, {'key': key})
    subprocess.run(['node', str(root/'tools/prepare-analytics-season.mjs'), str(site), '2027', 'frost'], check=True)
    subprocess.run(['node', str(root/'tests/test_offline_simulated.mjs'), str(site)], check=True)
