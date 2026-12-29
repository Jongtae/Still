"""What a published release offered by name is still there: commands, options, settings variables, package schemas.

The release policy's compatibility surface (docs/governance/release-policy.en.md) says an upgrade keeps the owner's
setup working through a major version.  The stores are held by ``test_upgrade_safety_net_2137``; this holds the names.
Names are kept from v0.10.0, the surface 1.0 starts from; earlier 0.x releases removed some and said so.  Every
later release is compared, so a name can go only in a change that edits this file, which is a decision about the
next major version.  Package documents are kept from the first release.

Evidence class: local deterministic; each release's own code answers ``--help`` in a temporary home.
"""
import ast
import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from test_upgrade_safety_net_2137 import RELEASES, _tag_available

REPO = Path(__file__).resolve().parents[1]
#: The releases whose names are promised.
KEPT = tuple(tag for tag in RELEASES if tuple(map(int, tag[1:].split('.'))) >= (0, 10, 0))


def commands(source):
    """The subcommands ``main`` dispatches on ``sys.argv[1]``, and the plain start command."""
    found = {''}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Compare) and ast.unparse(node.left) == 'sys.argv[1]':
            found |= {item.value for item in node.comparators if isinstance(item, ast.Constant)}
    return found


def variables(package):
    """The ``AGENTOS_*`` variables the package reads from its environment, by literal name."""
    names = set()
    for path in package.rglob('*.py'):
        for line in path.read_text(encoding='utf-8').splitlines():
            if re.search(r'environ|getenv|\benv\b', line):
                names |= set(re.findall(r"""['"](AGENTOS_[A-Z_]*[A-Z])['"]""", line))
    return names - {'AGENTOS_FAKE_MODEL_KEY'}   # a dummy the CLI check sets for itself


@unittest.skipUnless(all(map(_tag_available, RELEASES)) or os.environ.get('CI'),
                     'release tags are not fetched in this clone (CI fetches them)')
class PublicSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory(prefix='still-surface-')
        cls.work = Path(cls.temp.name)
        (cls.work / 'home').mkdir()
        cls.trees = {}
        for tag in RELEASES:
            archive = subprocess.run(['git', '-C', str(REPO), 'archive', tag, 'src', 'schemas', 'pyproject.toml'],
                                     capture_output=True, check=True).stdout
            with tarfile.open(fileobj=BytesIO(archive)) as bundle:
                bundle.extractall(cls.work / tag, filter='data')
            cls.trees[tag] = cls.work / tag
        cls.now = cls.offered(REPO)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def offered(cls, tree):
        """``{command: options and choices}`` as the build in ``tree`` prints them."""
        names = commands((tree / 'src/personal_agent/quickstart.py').read_text(encoding='utf-8'))
        env = {'HOME': str(cls.work / 'home'), 'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(tree / 'src'),
               'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'C.UTF-8', 'COLUMNS': '200'}
        found = {}
        for name in names:
            done = subprocess.run([sys.executable, '-m', 'personal_agent.quickstart', *([name] if name else []), '--help'],
                                  env=env, cwd=cls.work, capture_output=True, text=True, timeout=60)
            if done.returncode:
                raise AssertionError(f'{tree.name} {name} --help failed:\n{done.stderr[-2000:]}')
            choices = {item for group in re.findall(r'\{([a-z_,-]+)\}', done.stdout) for item in group.split(',')}
            found[name] = set(re.findall(r'(?<![\w-])--[a-z][a-z-]+', done.stdout)) | choices
        return found

    def test_every_command_option_and_action_is_still_offered(self):
        for tag in KEPT:
            tree = self.trees[tag]
            with self.subTest(release=tag):
                before = self.offered(tree)
                self.assertIn('service', before)     # the reading itself works on this release
                self.assertIn('--port', before[''])
                self.assertEqual({name: sorted(options - self.now.get(name, set())) for name, options in before.items()
                                  if name not in self.now or options - self.now[name]}, {})

    def test_every_settings_variable_is_still_read(self):
        now = variables(REPO / 'src/personal_agent')
        for tag in KEPT:
            tree = self.trees[tag]
            with self.subTest(release=tag):
                before = variables(tree / 'src/personal_agent')
                self.assertIn('AGENTOS_DATA', before)
                self.assertEqual(sorted(before - now), [])

    def test_the_installed_commands_and_python_floor_are_kept(self):
        def project(tree):
            return tomllib.loads((tree / 'pyproject.toml').read_text(encoding='utf-8'))['project']

        def floor(value):
            return tuple(map(int, re.fullmatch(r'>=(\d+)\.(\d+)', value['requires-python']).groups()))
        now = project(REPO)
        for tag in KEPT:
            tree = self.trees[tag]
            with self.subTest(release=tag):
                before = project(tree)
                self.assertEqual(set(before['scripts']) - set(now['scripts']), set())
                self.assertEqual(before['name'], now['name'])
                self.assertLessEqual(floor(now), floor(before))

    def test_a_package_document_a_release_accepted_is_accepted_now(self):
        sys.path.insert(0, str(REPO / 'scripts'))
        self.addCleanup(sys.path.remove, str(REPO / 'scripts'))
        import verify_agentpackage_v01 as check
        validators = check.load_validators()
        for tag, tree in self.trees.items():
            root = tree / 'schemas/v0.1'
            with self.subTest(release=tag):
                self.assertEqual({path.name for path in root.glob('*.schema.json')} - set(validators), set())
                documents = json.loads((root / 'fixtures/catalog.json').read_text(encoding='utf-8'))['positive']
                self.assertTrue(documents)
                for row in documents:
                    document = json.loads((root / 'fixtures' / row['file']).read_text(encoding='utf-8'))
                    self.assertEqual(check.schema_errors(document, validators[row['schema']]), [], row['file'])


if __name__ == '__main__':
    unittest.main()
