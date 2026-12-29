"""The release workflow's file edits, checked on temporary copies (#1472).

`.github/workflows/release.yml` makes every GitHub call; `scripts/dev/release.py`
makes every repository edit. These tests run the edits against copies of the
real files, then hold the result to the same invariants
tests/test_release_traceability.py and tests/test_install_script.py hold main
to, and pin the workflow's authority shape: nothing publishes before the
`release` environment (owner approval) and its credential. Both the first Still
release (#45) and a later one are exercised.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'dev'))

import release  # noqa: E402

WORKFLOW = ROOT / '.github' / 'workflows' / 'release.yml'
VALIDATE = ROOT / '.github' / 'workflows' / 'validate.yml'
SHA = 'a' * 64
COMMIT = 'b' * 40


class ReleaseScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in (release.MANIFEST, release.INSTALLER, release.PYPROJECT, *release.RELEASE_PROSE):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, target)

    def tearDown(self):
        self.tmp.cleanup()

    def publish_previous(self, version='8.0.0', tag_date='2026-10-30'):
        """Put the copy in the state a recorded earlier release leaves behind."""
        data = release.load_manifest(self.root)
        if data['published']:
            return release.newest_published(data)
        data['published'].append({'version': version, 'tag': f'v{version}', 'commit': COMMIT,
                                  'archive_sha256': 'd' * 64, 'state': 'published', 'tag_date': tag_date})
        release.save_manifest(self.root, data)
        for name in release.RELEASE_PROSE:
            before, after = release.FIRST_RELEASE_PROSE[name]
            path = self.root / name
            path.write_text(path.read_text(encoding='utf-8').replace(
                before, after.format(version=version, date=tag_date)), encoding='utf-8')
        return data['published'][-1]

    def before_first_release(self):
        """Put the copy in the state before the first Still release (#45), whatever main holds today."""
        data = release.load_manifest(self.root)
        newest = release.newest_published(data)
        if newest is None:
            return
        for name in release.RELEASE_PROSE:
            before, after = release.FIRST_RELEASE_PROSE[name]
            path, released = self.root / name, after.format(version=newest['version'], date=newest['tag_date'])
            text = path.read_text(encoding='utf-8')
            self.assertIn(released, text, name)
            path.write_text(text.replace(released, before), encoding='utf-8')
        installer = self.root / release.INSTALLER
        installer.write_text(re.sub(r'^(AGENTOS_VERSION|AGENTOS_ARCHIVE_SHA256)="[^"]*"$', r'\1=""',
                                    installer.read_text(encoding='utf-8'), flags=re.M), encoding='utf-8')
        data['published'] = []
        release.save_manifest(self.root, data)

    def prepare(self, version='9.0.0', not_claimed='No live order was observed.'):
        """What a release-preparation PR does: name the version, state its boundary."""
        pyproject = self.root / release.PYPROJECT
        pyproject.write_text(re.sub(r'^version = "[^"]+"$', f'version = "{version}"',
                                    pyproject.read_text(encoding='utf-8'), count=1, flags=re.M),
                             encoding='utf-8')
        data = release.load_manifest(self.root)
        data['unpublished'] = [{
            'version': version, 'tag': None, 'commit': None, 'why_no_commit': 'not merged',
            'archive_sha256': None, 'state': 'unpublished', 'why_no_checksum': 'not tagged',
            'carries': 'Brokerage connections: reads run freely, every order asks first.',
            'not_claimed': not_claimed,
        }]
        release.save_manifest(self.root, data)

    def test_the_post_release_placeholder_is_not_publishable(self):
        """The entry `record` leaves behind, not whatever main holds today."""
        self.prepare(version='9.0.1')
        data = release.load_manifest(self.root)
        del data['unpublished'][0]['not_claimed']
        release.save_manifest(self.root, data)
        with self.assertRaisesRegex(release.ReleaseError, 'not_claimed'):
            release.check(self.root)

    def test_a_prepared_release_is_publishable(self):
        self.prepare()
        self.assertEqual(release.check(self.root), '9.0.0')

    def test_a_release_must_say_what_it_does_not_claim(self):
        self.prepare(not_claimed='  ')
        with self.assertRaisesRegex(release.ReleaseError, 'not_claimed'):
            release.check(self.root)

    def test_the_first_release_needs_no_earlier_one(self):
        self.before_first_release()
        self.assertIsNone(release.newest_published(release.load_manifest(self.root)))
        self.prepare(version='0.1.0')
        self.assertEqual(release.check(self.root), '0.1.0')

    def test_a_version_not_newer_than_the_published_one_is_refused(self):
        previous = self.publish_previous()
        self.prepare(version=previous['version'])
        with self.assertRaisesRegex(release.ReleaseError, 'not newer'):
            release.check(self.root)

    def test_notes_carry_the_scope_and_the_boundary(self):
        self.prepare()
        data = release.load_manifest(self.root)
        milestone = 'https://github.com/Jongtae/Still/milestone/99'
        carries = (
            'Order controls are available.\n\n'
            '## New features\n\n'
            '- **Order approval.** Unattended orders needed a decision. '
            'Every order asks first. [#123](https://github.com/Jongtae/Still/issues/123)\n\n'
            '## Upgrade notes\n\n'
            'No manual upgrade steps are needed.'
        )
        release.unpublished_entry(data, '9.0.0')['carries'] = carries
        release.save_manifest(self.root, data)
        self.assertEqual(
            release.notes(self.root, '9.0.0', milestone),
            f'{carries}\n\n## Verification at release\n\n'
            f'No live order was observed.\n\n[Release milestone]({milestone})\n',
        )

    def test_record_leaves_main_in_the_state_the_traceability_tests_require(self):
        self.prepare()
        following = release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-02',
                                   'https://github.com/Jongtae/Still/pull/99')
        self.assertEqual(following, '9.0.1')
        data = release.load_manifest(self.root)
        published = release.newest_published(data)
        self.assertEqual((published['version'], published['tag'], published['commit'], published['archive_sha256']),
                         ('9.0.0', 'v9.0.0', COMMIT, SHA))
        self.assertEqual(published['not_claimed'], 'No live order was observed.')
        self.assertIn('not yet recorded', published['observed'])
        with open(self.root / release.PYPROJECT, 'rb') as handle:
            in_tree = tomllib.load(handle)['project']['version']
        self.assertEqual(in_tree, '9.0.1')
        self.assertNotIn(in_tree, {row['version'] for row in data['published']})
        [placeholder] = data['unpublished']
        self.assertEqual(placeholder['version'], '9.0.1')
        self.assertIsNone(placeholder['tag'])
        self.assertIsNone(placeholder['commit'])
        self.assertIsNone(placeholder['archive_sha256'])
        self.assertNotIn('not_claimed', placeholder)
        installer = (self.root / release.INSTALLER).read_text(encoding='utf-8')
        self.assertIn('AGENTOS_VERSION="9.0.0"', installer)
        self.assertIn(f'AGENTOS_ARCHIVE_SHA256="{SHA}"', installer)

    def test_main_names_the_newest_release_where_the_next_record_looks(self):
        """#86: the next `record` moves each file's version, so each must name the newest one now."""
        newest = release.newest_published(release.load_manifest(ROOT))
        if newest is None:
            self.skipTest('no Still release is published yet')
        for name in release.RELEASE_PROSE:
            with self.subTest(name=name):
                self.assertRegex((ROOT / name).read_text(encoding='utf-8'),
                                 re.escape('v' + newest['version']) + r'(?![\d.])')

    def test_the_first_record_replaces_every_no_release_sentence(self):
        self.before_first_release()
        self.prepare(version='0.1.0')
        release.record(self.root, '0.1.0', COMMIT, SHA, '2026-11-02', 'formula-pr')
        for name in release.RELEASE_PROSE:
            before, after = release.FIRST_RELEASE_PROSE[name]
            with self.subTest(name=name):
                text = (self.root / name).read_text(encoding='utf-8')
                self.assertNotIn(before, text)
                self.assertIn(after.format(version='0.1.0', date='2026-11-02'), text)
        installer = (self.root / release.INSTALLER).read_text(encoding='utf-8')
        self.assertIn('AGENTOS_VERSION="0.1.0"', installer)

    def test_the_first_record_refuses_a_reworded_no_release_sentence_and_changes_nothing(self):
        self.before_first_release()
        self.prepare(version='0.1.0')
        status = self.root / 'docs/product-status.ko.md'
        before, _after = release.FIRST_RELEASE_PROSE['docs/product-status.ko.md']
        status.write_text(status.read_text(encoding='utf-8').replace(before, '배포 예정입니다.'), encoding='utf-8')
        readme_before = (self.root / 'README.md').read_text(encoding='utf-8')
        with self.assertRaisesRegex(release.ReleaseError, 'product-status.ko.md no longer carries'):
            release.record(self.root, '0.1.0', COMMIT, SHA, '2026-11-02', 'formula-pr')
        self.assertEqual((self.root / 'README.md').read_text(encoding='utf-8'), readme_before)

    def test_record_moves_every_release_status_sentence_to_the_new_version(self):
        previous = self.publish_previous()
        self.prepare()
        release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-02', 'formula-pr')
        old = 'v' + previous['version']
        for name in release.RELEASE_PROSE:
            with self.subTest(name=name):
                text = (self.root / name).read_text(encoding='utf-8')
                self.assertIn('v9.0.0', text)
                self.assertNotRegex(text, re.escape(old) + r'(?![\d.])')
        for name in release.READMES:
            with self.subTest(name=name):
                self.assertIn('2026-11-02', (self.root / name).read_text(encoding='utf-8'))

    def test_record_keeps_lines_about_an_earlier_release(self):
        """#313: a note on an earlier release's behavior keeps naming that release."""
        previous = self.publish_previous()
        self.prepare()
        old = 'v' + previous['version']
        note = f'`{old}` resolved `PATH` first, which is why the Homebrew command passes `--cli-path`.\n'
        quickstart = self.root / release.QUICKSTART
        quickstart.write_text(quickstart.read_text(encoding='utf-8') + note, encoding='utf-8')
        release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-02', 'formula-pr')
        text = quickstart.read_text(encoding='utf-8')
        self.assertIn(note, text)
        self.assertIn('`v9.0.0` (2026-11-02)', text)

    def test_record_refuses_a_reworded_status_sentence(self):
        previous = self.publish_previous()
        self.prepare()
        readme = self.root / 'README.md'
        readme.write_text(readme.read_text(encoding='utf-8').replace('v' + previous['version'], 'the latest'),
                          encoding='utf-8')
        with self.assertRaisesRegex(release.ReleaseError, 'README.md no longer names'):
            release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-02', 'formula-pr')

    def test_record_refuses_values_that_are_not_measurements(self):
        self.prepare()
        for commit, sha in (('main', SHA), (COMMIT, 'latest'), (COMMIT, 'A' * 64)):
            with self.subTest(commit=commit, sha=sha), self.assertRaises(release.ReleaseError):
                release.record(self.root, '9.0.0', commit, sha, '2026-11-02', 'formula-pr')

    def test_the_first_formula_is_written_from_the_template(self):
        """No formula exists before the first release; `formula` creates it."""
        self.assertFalse((self.root / release.FORMULA).exists())
        release.formula(self.root, '0.1.0', SHA)
        text = (self.root / release.FORMULA).read_text(encoding='utf-8')
        self.assertTrue(text.startswith(release.FORMULA_HEADER))
        self.assertIn('url "https://github.com/Jongtae/Still/archive/refs/tags/v0.1.0.tar.gz"', text)
        self.assertIn(f'sha256 "{SHA}"', text)
        self.assertNotIn('__', text)

    def test_formula_moves_an_existing_formula_to_the_new_archive(self):
        release.formula(self.root, '0.1.0', 'c' * 64)
        release.formula(self.root, '9.0.0', SHA)
        text = (self.root / release.FORMULA).read_text(encoding='utf-8')
        self.assertIn('url "https://github.com/Jongtae/Still/archive/refs/tags/v9.0.0.tar.gz"', text)
        self.assertIn(f'sha256 "{SHA}"', text)
        self.assertNotIn('v0.1.0', text)

    def test_formula_refuses_a_formula_that_drifted_from_the_template(self):
        """`brew test` runs the formula's own test, so a weakened body would pass it."""
        release.formula(self.root, '0.1.0', 'c' * 64)
        path = self.root / release.FORMULA
        before = path.read_text(encoding='utf-8').replace('[mcp-host]', '')
        path.write_text(before, encoding='utf-8')
        with self.assertRaisesRegex(release.ReleaseError, 'differs from'):
            release.formula(self.root, '9.0.0', SHA)
        self.assertEqual(path.read_text(encoding='utf-8'), before)

    def test_formula_never_takes_the_template_placeholder(self):
        """A formula holding the template's `__SHA256__` slot is not a release formula."""
        path = self.root / release.FORMULA
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / 'deploy' / 'homebrew' / 'agentos.rb.template', path)
        with self.assertRaisesRegex(release.ReleaseError, 'sha256'):
            release.formula(self.root, '9.0.0', SHA)

    # #533: a release from a maintenance line maint/X.Y.

    def in_tree(self):
        return release.project_version(self.root)

    def main_after(self, previous):
        """Main right after `previous` was recorded: placeholder = its next patch."""
        following = release._next_patch(previous['version'])
        data = release.load_manifest(self.root)
        data['unpublished'] = [release._placeholder(following, previous['version'])]
        release.save_manifest(self.root, data)
        release._set_project_version(self.root, following)
        return following

    def line_source(self, version):
        """The approved release commit's tree on the line: its prepared entry."""
        source = self.root / 'line'
        (source / 'docs').mkdir(parents=True, exist_ok=True)
        data = release.load_manifest(self.root)
        data['unpublished'] = [{'version': version, 'tag': None, 'commit': None, 'why_no_commit': 'not merged',
                                'archive_sha256': None, 'state': 'unpublished', 'why_no_checksum': 'not tagged',
                                'carries': 'Fixes only.', 'not_claimed': 'No live upgrade was observed.'}]
        release.save_manifest(source, data)
        return source

    def snapshot(self):
        return {name: (self.root / name).read_text(encoding='utf-8')
                for name in (release.INSTALLER, *release.RELEASE_PROSE)}

    def test_a_maintenance_line_publishes_only_its_own_patches(self):
        self.prepare(version='9.0.3')
        self.assertEqual(release.check(self.root, 'maint/9.0'), '9.0.3')
        for branch in ('maint/9.1', 'maint/8.0'):
            with self.subTest(branch=branch), self.assertRaisesRegex(release.ReleaseError, 'not a patch'):
                release.check(self.root, branch)

    def test_only_main_and_maintenance_lines_publish(self):
        """A preparation branch, or any other ref, is not a release line."""
        self.prepare(version='9.0.3')
        for branch in ('release/533-v9.0.3', 'release/9.0', 'maint/9', 'maint/9.0/x', 'feature/9.0'):
            with self.subTest(branch=branch), self.assertRaisesRegex(release.ReleaseError, 'neither main'):
                release.check(self.root, branch)

    def test_newest_compares_with_mains_newest_published_release(self):
        previous = self.publish_previous()
        major, minor, patch = release.version_key(previous['version'])[:3]
        self.assertTrue(release.newest(self.root, release._next_patch(previous['version'])))
        self.assertTrue(release.newest(self.root, previous['version']), 'a re-run after register still moves on')
        older = f'{major}.{minor - 1}.99' if minor else f'{major - 1}.99.99'
        self.assertFalse(release.newest(self.root, older))

    def test_a_line_record_moves_the_lines_formula_with_it(self):
        """Codex on #536: the line's formula must name the line's newest release after record."""
        previous = self.publish_previous()
        release.formula(self.root, previous['version'], previous['archive_sha256'])
        patch = self.main_after(previous)
        self.prepare(version=patch)
        release.record(self.root, patch, COMMIT, SHA, '2026-11-02', '')
        text = (self.root / release.FORMULA).read_text(encoding='utf-8')
        self.assertIn(f'/archive/refs/tags/v{patch}.tar.gz"', text)
        self.assertIn(f'sha256 "{SHA}"', text)

    def test_record_on_main_leaves_the_formula_the_formula_pr_merged(self):
        self.prepare()
        release.formula(self.root, '9.0.0', SHA)
        before = (self.root / release.FORMULA).read_text(encoding='utf-8')
        release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-02', 'formula-pr')
        self.assertEqual((self.root / release.FORMULA).read_text(encoding='utf-8'), before)

    def test_register_of_the_newest_patch_moves_main_past_it(self):
        """The v0.3.1 case: main still carries the placeholder the line now publishes."""
        previous = self.publish_previous()
        patch = self.main_after(previous)
        source = self.line_source(patch)
        in_tree = release.register(self.root, source, patch, COMMIT, SHA, '2026-11-02', 'formula-pr')
        following = release._next_patch(patch)
        self.assertEqual((in_tree, self.in_tree()), (following, following))
        data = release.load_manifest(self.root)
        self.assertEqual(release.newest_published(data)['version'], patch)
        self.assertEqual(release.newest_published(data)['not_claimed'], 'No live upgrade was observed.')
        self.assertEqual([row['version'] for row in data['unpublished']], [following])
        installer = (self.root / release.INSTALLER).read_text(encoding='utf-8')
        self.assertIn(f'AGENTOS_VERSION="{patch}"', installer)
        self.assertIn(f'AGENTOS_ARCHIVE_SHA256="{SHA}"', installer)
        for name in release.RELEASE_PROSE:
            with self.subTest(name=name):
                self.assertIn(f'v{patch}', (self.root / name).read_text(encoding='utf-8'))

    def test_register_keeps_a_main_already_ahead_of_the_patch(self):
        previous = self.publish_previous()
        patch = release._next_patch(previous['version'])
        major, minor, _ = release.version_key(previous['version'])[:3]
        self.prepare(version=f'{major}.{minor + 1}.0')
        release.register(self.root, self.line_source(patch), patch, COMMIT, SHA, '2026-11-02', 'formula-pr')
        self.assertEqual(self.in_tree(), f'{major}.{minor + 1}.0')
        data = release.load_manifest(self.root)
        self.assertEqual([row['version'] for row in data['unpublished']], [f'{major}.{minor + 1}.0'])
        self.assertIn('not_claimed', data['unpublished'][0], 'the prepared next minor keeps its boundary')
        self.assertIn(f'AGENTOS_VERSION="{patch}"', (self.root / release.INSTALLER).read_text(encoding='utf-8'))

    def test_a_patch_of_an_older_minor_never_moves_main_backwards(self):
        previous = self.publish_previous()
        patch = release._next_patch(previous['version'])
        self.prepare(version='9.0.0')
        release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-02', 'formula-pr')
        before = self.snapshot()
        in_tree = release.register(self.root, self.line_source(patch), patch, 'c' * 40, 'e' * 64,
                                   '2026-11-03', '')
        self.assertEqual((in_tree, self.in_tree()), ('9.0.1', '9.0.1'))
        self.assertEqual(self.snapshot(), before, 'installer or release-status prose moved to an older release')
        data = release.load_manifest(self.root)
        versions = [row['version'] for row in data['published']]
        self.assertEqual(versions, sorted(versions, key=release.version_key))
        self.assertEqual(release.newest_published(data)['version'], '9.0.0')
        row = next(row for row in data['published'] if row['version'] == patch)
        self.assertEqual((row['commit'], row['archive_sha256']), ('c' * 40, 'e' * 64))
        self.assertIn('left on the newer release', row['observed'])
        self.assertEqual([row['version'] for row in data['unpublished']], ['9.0.1'])

    def test_register_keeps_a_main_that_carries_a_candidate(self):
        """#2290: a patch published while main is on a candidate is recorded, and main stays on the candidate."""
        patch = release._next_patch(release.newest_published(release.load_manifest(self.root))['version'])
        data = release.load_manifest(self.root)
        data['unpublished'] = [release._placeholder('9.0.0-rc.2', '9.0.0-rc.1')]
        release.save_manifest(self.root, data)
        release._set_project_version(self.root, '9.0.0rc2')
        in_tree = release.register(self.root, self.line_source(patch), patch, COMMIT, SHA, '2026-11-02', 'formula-pr')
        self.assertEqual((in_tree, release.project_version(self.root)), ('9.0.0rc2', '9.0.0rc2'))
        after = release.load_manifest(self.root)
        self.assertIn(patch, [row['version'] for row in after['published']])
        self.assertEqual([row['version'] for row in after['unpublished']], ['9.0.0-rc.2'])

    def test_a_candidate_sorts_just_before_its_final_release(self):
        ordered = ['0.12.1', '1.0.0rc1', '1.0.0-rc.2', '1.0.0rc10', '1.0.0', '1.0.1']
        self.assertEqual(sorted(reversed(ordered), key=release.version_key), ordered)

    def test_register_refuses_a_release_main_already_records(self):
        previous = self.publish_previous()
        self.main_after(previous)
        source = self.line_source(previous['version'])
        with self.assertRaisesRegex(release.ReleaseError, 'already records'):
            release.register(self.root, source, previous['version'], COMMIT, SHA, '2026-11-02', '')

    def test_register_refuses_values_that_are_not_measurements_and_changes_nothing(self):
        previous = self.publish_previous()
        patch = self.main_after(previous)
        source = self.line_source(patch)
        before = (self.snapshot(), (self.root / release.MANIFEST).read_text(encoding='utf-8'))
        for commit, sha in (('main', SHA), (COMMIT, 'latest')):
            with self.subTest(commit=commit, sha=sha), self.assertRaises(release.ReleaseError):
                release.register(self.root, source, patch, commit, sha, '2026-11-02', '')
        self.assertEqual((self.snapshot(), (self.root / release.MANIFEST).read_text(encoding='utf-8')), before)

    def prepare_candidate(self, in_tree='9.0.0rc1', tag_version='9.0.0-rc.1'):
        """What a candidate's preparation PR does: PEP 440 in the tree, SemVer in the manifest."""
        self.prepare(version=tag_version)
        pyproject = self.root / release.PYPROJECT
        pyproject.write_text(re.sub(r'^version = "[^"]+"$', f'version = "{in_tree}"',
                                    pyproject.read_text(encoding='utf-8'), count=1, flags=re.M),
                             encoding='utf-8')

    def test_a_release_candidate_is_publishable_under_the_same_checks(self):
        self.publish_previous()
        self.prepare_candidate()
        self.assertEqual(release.check(self.root), '9.0.0-rc.1')
        data = release.load_manifest(self.root)
        del release.unpublished_entry(data, '9.0.0-rc.1')['not_claimed']
        release.save_manifest(self.root, data)
        with self.assertRaisesRegex(release.ReleaseError, 'not_claimed'):
            release.check(self.root)

    def test_a_candidate_needs_its_own_manifest_entry_and_a_newer_base(self):
        previous = self.publish_previous()
        self.prepare_candidate()
        data = release.load_manifest(self.root)
        release.unpublished_entry(data, '9.0.0-rc.1')['version'] = '9.0.0-rc.2'
        release.save_manifest(self.root, data)
        with self.assertRaisesRegex(release.ReleaseError, 'no unpublished entry'):
            release.check(self.root)
        # rc of a version that is not newer than a stable release is refused.
        self.prepare_candidate(f"{previous['version']}rc1", f"{previous['version']}-rc.1")
        with self.assertRaisesRegex(release.ReleaseError, 'not newer'):
            release.check(self.root)

    def test_only_a_well_formed_candidate_version_is_accepted(self):
        self.publish_previous()
        for in_tree in ('9.0.0rc0', '9.0.0rc01', '9.0.0-rc.1', '9.0.0a1', '9.0.0.dev1', '9.0.0rc'):
            with self.subTest(in_tree=in_tree):
                self.prepare(version='9.0.0')
                pyproject = self.root / release.PYPROJECT
                pyproject.write_text(re.sub(r'^version = "[^"]+"$', f'version = "{in_tree}"',
                                            pyproject.read_text(encoding='utf-8'), count=1, flags=re.M),
                                     encoding='utf-8')
                with self.assertRaises(release.ReleaseError):
                    release.check(self.root)

    def test_a_candidate_is_prepared_on_main_only(self):
        self.publish_previous()
        self.prepare_candidate()
        with self.assertRaisesRegex(release.ReleaseError, 'main only'):
            release.check(self.root, 'maint/9.0')
        source = self.root / 'source'
        (source / 'docs').mkdir(parents=True)
        shutil.copy(self.root / release.MANIFEST, source / release.MANIFEST)
        with self.assertRaisesRegex(release.ReleaseError, 'release candidate'):
            release.register(self.root, source, '9.0.0-rc.1', COMMIT, SHA, '2026-11-02', '')

    def test_the_two_spellings_of_a_candidate_version_agree(self):
        for tag_version, in_tree in (('1.0.0-rc.1', '1.0.0rc1'), ('1.2.3-rc.12', '1.2.3rc12')):
            self.assertEqual(release.candidate_tag_version(in_tree), tag_version)
            self.assertEqual(release.candidate_in_tree_version(tag_version), in_tree)

    def test_a_candidate_is_never_the_newest_release(self):
        """What keeps it off the formula, the installer pin, the README pin, the site and "Latest"."""
        self.publish_previous()
        self.assertFalse(release.newest(self.root, '99.0.0-rc.1'))
        self.assertTrue(release.newest(self.root, '99.0.0'))

    def test_candidate_notes_say_how_to_opt_in_and_how_to_go_back(self):
        self.publish_previous()
        self.prepare_candidate()
        text = release.notes(self.root, '9.0.0-rc.1', '')
        self.assertIn('archive/refs/tags/v9.0.0-rc.1.tar.gz', text)
        self.assertIn('uv tool install --force', text)
        self.assertIn('To go back', text)
        self.assertIn('newest stable release', text)
        self.prepare()
        self.assertNotIn('Try this release candidate', release.notes(self.root, '9.0.0', ''))

    def test_candidate_notes_install_what_the_installer_installs(self):
        """#2290: the installer adds the Linux browser on glibc Linux; the notes name both forms."""
        text = '\n'.join(release._candidate_instructions('9.0.0-rc.1'))
        installer = (ROOT / 'scripts/install.sh').read_text(encoding='utf-8')
        for extras in re.findall(r'extras="([^"]+)"', installer):
            self.assertIn(f'personal-agentos[{extras}] @', text)

    def test_recording_a_candidate_moves_nothing_that_owners_install(self):
        """A candidate cannot move the formula, the installer, the READMEs or the stable record."""
        previous = self.publish_previous()
        formula = self.root / release.FORMULA
        formula.parent.mkdir(parents=True, exist_ok=True)
        formula.write_text(release.render_formula(previous['version'], 'd' * 64), encoding='utf-8')
        before = (self.snapshot(), formula.read_text(encoding='utf-8'))
        stable = json.dumps(release.load_manifest(self.root)['published'])
        earlier = release.load_manifest(self.root)['candidates']   # this repository's own recorded candidates
        self.prepare_candidate()
        following = release.record(self.root, '9.0.0-rc.1', COMMIT, SHA, '2026-11-02', '')
        self.assertEqual(following, '9.0.0-rc.2')
        self.assertEqual((self.snapshot(), formula.read_text(encoding='utf-8')), before)
        data = release.load_manifest(self.root)
        self.assertEqual(json.dumps(data['published']), stable)
        self.assertEqual(data['candidates'][:-1], earlier)
        row = data['candidates'][-1]
        self.assertEqual((row['version'], row['tag'], row['commit'], row['archive_sha256'], row['state']),
                         ('9.0.0-rc.1', 'v9.0.0-rc.1', COMMIT, SHA, 'candidate'))
        self.assertEqual(release.newest_published(data)['version'], previous['version'])
        [placeholder] = data['unpublished']
        self.assertEqual(placeholder['version'], '9.0.0-rc.2')
        self.assertIsNone(placeholder['archive_sha256'])
        self.assertEqual(release.project_version(self.root), '9.0.0rc2')
        self.assertNotEqual(release.project_version(self.root), release.candidate_in_tree_version('9.0.0-rc.1'))

    def test_a_recorded_candidate_cannot_be_published_twice(self):
        self.publish_previous()
        self.prepare_candidate()
        release.record(self.root, '9.0.0-rc.1', COMMIT, SHA, '2026-11-02', '')
        self.prepare_candidate()
        data = release.load_manifest(self.root)
        data['candidates'] = [{'version': '9.0.0-rc.1'}]
        release.save_manifest(self.root, data)
        with self.assertRaisesRegex(release.ReleaseError, 'already records the candidate'):
            release.check(self.root)

    def test_a_final_release_still_follows_its_candidates(self):
        self.publish_previous()
        self.prepare_candidate()
        release.record(self.root, '9.0.0-rc.1', COMMIT, SHA, '2026-11-02', '')
        self.prepare(version='9.0.0')
        self.assertEqual(release.check(self.root), '9.0.0')
        self.assertTrue(release.newest(self.root, '9.0.0'))
        following = release.record(self.root, '9.0.0', COMMIT, SHA, '2026-11-09', 'https://github.com/Jongtae/Still/pull/99')
        self.assertEqual(following, '9.0.1')
        data = release.load_manifest(self.root)
        self.assertEqual(release.newest_published(data)['version'], '9.0.0')
        self.assertIn('AGENTOS_VERSION="9.0.0"', (self.root / release.INSTALLER).read_text(encoding='utf-8'))

    def test_pin_moves_every_readme_installer_url(self):
        release.pin(self.root, COMMIT)
        for name in release.READMES:
            with self.subTest(name=name):
                pins = {m.group(2) for m in release.PIN.finditer((self.root / name).read_text(encoding='utf-8'))}
                self.assertEqual(pins, {COMMIT})


class ReleaseWorkflowShapeTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        self.jobs = self.workflow['jobs']

    def step(self, needle):
        return next(step for step in self.jobs['publish']['steps'] if needle in step.get('run', ''))

    def test_it_runs_only_from_main_and_maintenance_lines(self):
        """#533: a preparation branch release/<issue>-vX.Y.Z never matches."""
        self.assertEqual(self.workflow[True], {'push': {'branches': ['main', 'maint/*'],
                                                        'paths': ['pyproject.toml', 'docs/release-manifest.json']}})
        source = next(step for step in self.jobs['prepare']['steps'] if step.get('id') == 'source')['run']
        self.assertIn('.base.ref == env.GITHUB_REF_NAME', source)
        self.assertNotIn('"main"', source)
        check = next(step for step in self.jobs['prepare']['steps'] if step.get('id') == 'check')['run']
        self.assertIn('release.py check --branch "$GITHUB_REF_NAME"', check)

    def test_only_the_newest_release_moves_what_owners_install(self):
        """#533: a patch of an older minor leaves the formula, pins, site and "Latest" alone."""
        steps = self.jobs['publish']['steps']
        newest = next(i for i, step in enumerate(steps) if step.get('id') == 'newest')
        create = next(i for i, step in enumerate(steps) if 'gh release create' in step.get('run', ''))
        self.assertLess(newest, create)
        self.assertIn('--root "$tree" newest', steps[newest]['run'])
        self.assertIn('--latest="$NEWEST"', steps[create]['run'])
        self.assertEqual(steps[create]['env']['NEWEST'], '${{ steps.newest.outputs.newest }}')
        gated = [step for step in steps if step.get('if') == "steps.newest.outputs.newest == 'true'"]
        self.assertEqual([step.get('id') or step['name'] for step in gated],
                         ['formula', 'Pin the README installer to the commit that installs this release',
                          'Deploy the site with the new release'])

    def test_a_line_records_on_itself_and_registers_on_main(self):
        record = next(step for step in self.jobs['publish']['steps'] if step.get('id') == 'record')
        self.assertIn('git worktree add -B "$branch" "$tree" "origin/$BRANCH"', record['run'])
        self.assertIn('--base "$BRANCH"', record['run'])
        self.assertEqual(self.jobs['publish']['env']['BRANCH'], '${{ github.ref_name }}')
        register = next(step for step in self.jobs['publish']['steps'] if step.get('id') == 'register')
        self.assertEqual(register['if'], "env.BRANCH != 'main'")
        self.assertIn('git worktree add -B "$branch" "$tree" origin/main', register['run'])
        self.assertIn('--base main', register['run'])
        self.assertIn('register --source "$GITHUB_WORKSPACE"', register['run'])
        pin = self.step('release.py --root "$tree" pin')
        self.assertEqual(pin['env']['RECORDED'],
                         '${{ steps.register.outputs.commit || steps.record.outputs.commit }}')

    def test_validate_keeps_every_release_line_commits_run(self):
        """#292 on maint/* too: a later merge must not cancel the release commit's validate."""
        validate = yaml.safe_load(VALIDATE.read_text(encoding='utf-8'))
        self.assertEqual(validate[True]['push']['branches'], ['main', 'maint/*'])
        self.assertEqual(validate[True]['pull_request']['branches'], ['main', 'maint/*'])
        self.assertIn("github.event_name == 'push' && github.sha", validate['concurrency']['group'])
        self.assertEqual(validate['concurrency']['cancel-in-progress'], "${{ github.event_name != 'push' }}")
    def test_the_read_only_job_holds_no_secret_and_no_write_permission(self):
        prepare = json.dumps(self.jobs['prepare'])
        self.assertNotIn('secrets.', prepare)
        self.assertEqual(self.jobs['prepare']['permissions'],
                         {'contents': 'read', 'pull-requests': 'read', 'issues': 'read'})
        self.assertEqual(self.workflow['permissions'], {'contents': 'read'})

    def test_credentialed_code_runs_from_the_approved_commit(self):
        """A newer main merged during the approval wait must not run with the token."""
        steps = self.jobs['publish']['steps']
        checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout'))
        self.assertEqual(checkout['with']['ref'], '${{ github.sha }}')
        for step in steps:
            run = step.get('run', '')
            if 'origin/' in run:
                with self.subTest(step=step.get('name')):
                    self.assertIn('worktree add', run)
                    self.assertIn('--root "$tree"', run)

    def test_publication_waits_for_validate_on_the_release_commit(self):
        steps = self.jobs['publish']['steps']
        gate = next(i for i, step in enumerate(steps) if 'check_name=validate' in step.get('run', ''))
        first_mutation = next(i for i, step in enumerate(steps) if 'gh release create' in step.get('run', ''))
        self.assertLess(gate, first_mutation)
        self.assertIn('completed:success', steps[gate]['run'])

    def test_a_rerun_accepts_only_a_merged_pr(self):
        for step in self.jobs['publish']['steps']:
            run = step.get('run', '')
            if 'gh pr create' in run:
                with self.subTest(step=step.get('name')):
                    self.assertIn('MERGED)', run)
                    self.assertIn('closed without merging', run)

    def tag_guard(self):
        """The prepare step's tag check, cut out of the workflow as it runs there."""
        check = next(step for step in self.jobs['prepare']['steps'] if step.get('id') == 'check')['run']
        lines = check.splitlines()
        start = next(i for i, line in enumerate(lines) if line.lstrip().startswith('tagged='))
        end = next(i for i, line in enumerate(lines) if 'resuming' in line and i > start)
        end = next(i for i in range(end, len(lines)) if lines[i].strip() == 'fi')
        return '\n'.join(lines[start:end + 1])

    def run_tag_guard(self, repo, sha):
        return subprocess.run(['bash', '-c', 'set -euo pipefail\nversion=9.0.0\n' + self.tag_guard()],
                              cwd=repo, env={**os.environ, 'GITHUB_SHA': sha},
                              capture_output=True, text=True)

    def test_a_rerun_resumes_only_on_the_tag_of_this_release_commit(self):
        """#313: Re-run all jobs finds its own tag; any other commit's tag still stops it."""
        with tempfile.TemporaryDirectory() as tmp:
            git = lambda *args: subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                                *args], cwd=tmp, check=True, capture_output=True, text=True).stdout.strip()
            git('init', '-q')
            git('commit', '-q', '--allow-empty', '-m', 'earlier')
            earlier = git('rev-parse', 'HEAD')
            git('commit', '-q', '--allow-empty', '-m', 'release')
            release_commit = git('rev-parse', 'HEAD')

            absent = self.run_tag_guard(tmp, release_commit)
            self.assertEqual(absent.returncode, 0, absent.stderr)
            self.assertNotIn('resuming', absent.stdout)

            for kind in ('lightweight', 'annotated'):
                with self.subTest(tag=kind):
                    git('tag', '-d', 'v9.0.0') if git('tag', '--list', 'v9.0.0') else None
                    git('tag', *(['-a', '-m', 'v9.0.0'] if kind == 'annotated' else []), 'v9.0.0', release_commit)
                    same = self.run_tag_guard(tmp, release_commit)
                    self.assertEqual(same.returncode, 0, same.stderr)
                    self.assertIn('resuming', same.stdout)

                    other = self.run_tag_guard(tmp, earlier)
                    self.assertNotEqual(other.returncode, 0)
                    self.assertIn(f'already exists at {release_commit}', other.stdout)

    def test_the_site_deploys_last_with_the_job_token(self):
        """#313: the release approval promotes the site; RELEASE_TOKEN never dispatches it."""
        publish = self.jobs['publish']
        steps = publish['steps']
        deploy = next(i for i, step in enumerate(steps) if 'deploy-pages.yml' in step.get('run', ''))
        pin = next(i for i, step in enumerate(steps) if 'release.py --root "$tree" pin' in step.get('run', ''))
        self.assertGreater(deploy, pin)
        self.assertEqual(steps[deploy]['env'], {'GH_TOKEN': '${{ github.token }}'})
        self.assertIn('--ref main', steps[deploy]['run'])
        self.assertIn('timeout-minutes', steps[deploy])
        self.assertEqual(publish['permissions'], {'contents': 'write', 'checks': 'read', 'actions': 'write'})

    def test_the_milestone_closes_only_after_publish_with_the_job_token(self):
        """#335: the scope milestone closes once every publish step succeeded."""
        close = self.jobs['close-milestone']
        self.assertEqual(close['needs'], ['prepare', 'publish'])
        self.assertEqual(close['if'], "needs.prepare.outputs.release == 'true'")
        self.assertEqual(close['permissions'], {'issues': 'write'})
        self.assertNotIn('environment', close)
        self.assertNotIn('secrets.', json.dumps(close))
        self.assertIn('timeout-minutes', close)
        self.assertEqual(close['steps'][0]['env']['GH_TOKEN'], '${{ github.token }}')
        self.assertEqual(self.jobs['prepare']['outputs']['milestone_number'],
                         '${{ steps.check.outputs.milestone_number }}')
        self.assertEqual(list(self.jobs), ['prepare', 'publish', 'close-milestone'])

    def run_close(self, milestone):
        """The close step with a fake `gh` that answers GET with `milestone` and logs every call."""
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'calls'
            gh = Path(tmp) / 'gh'
            gh.write_text('#!/bin/bash\necho "$*" >> "$GH_LOG"\n'
                          'if [[ "$*" == *PATCH* ]]; then echo closed; else echo "$FAKE_MILESTONE"; fi\n')
            gh.chmod(0o755)
            step = self.jobs['close-milestone']['steps'][0]
            result = subprocess.run(['bash', '-c', step['run']], capture_output=True, text=True,
                                    env={**os.environ, 'PATH': f'{tmp}:{os.environ["PATH"]}', 'GH_LOG': str(log),
                                         'FAKE_MILESTONE': milestone, 'GITHUB_REPOSITORY': 'o/r',
                                         'VERSION': '9.0.0', 'MILESTONE': '7'})
            calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def test_the_milestone_close_is_safe_to_rerun_and_refuses_a_changed_scope(self):
        opened, calls = self.run_close('v9.0.0 open 0')
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertEqual(calls[-1], 'api -X PATCH repos/o/r/milestones/7 -f state=closed --jq "closed \\(.html_url)"')

        for milestone, code in (('v9.0.0 closed 0', 0), ('v9.0.0 open 2', 1), ('v9.0.1 open 0', 1)):
            with self.subTest(milestone=milestone):
                result, calls = self.run_close(milestone)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual(len(calls), 1)
                self.assertNotIn('PATCH', calls[0])

    def run_close_issue(self, state):
        """The release-issue step with a fake `gh` that reports `state` and logs every call."""
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'calls'
            gh = Path(tmp) / 'gh'
            gh.write_text('#!/bin/bash\necho "$*" >> "$GH_LOG"\n'
                          'if [[ "$1" == api ]]; then echo "$FAKE_STATE"; fi\n')
            gh.chmod(0o755)
            step = self.jobs['close-milestone']['steps'][1]
            result = subprocess.run(['bash', '-c', step['run']], capture_output=True, text=True,
                                    env={**os.environ, 'PATH': f'{tmp}:{os.environ["PATH"]}', 'GH_LOG': str(log),
                                         'FAKE_STATE': state, 'GITHUB_REPOSITORY': 'o/r',
                                         'VERSION': '9.0.0', 'ISSUE': '42'})
            calls = log.read_text().splitlines() if log.exists() else []
        return step, result, calls

    def test_the_release_issue_closes_after_the_milestone_and_is_safe_to_rerun(self):
        """#844: the preparation PR only refers to the issue; publication closes it."""
        step, opened, calls = self.run_close_issue('open')
        self.assertEqual(step['env'], {'GH_TOKEN': '${{ github.token }}',
                                       'VERSION': '${{ needs.prepare.outputs.version }}',
                                       'ISSUE': '${{ needs.prepare.outputs.issue }}'})
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertEqual(calls[0], 'api repos/o/r/issues/42 --jq .state')
        self.assertTrue(calls[1].startswith('issue close 42 --repo o/r --reason completed --comment v9.0.0 is published: '
                                            'https://github.com/o/r/releases/tag/v9.0.0.'), calls[1])
        self.assertEqual(len(calls), 2)

        _, again, calls = self.run_close_issue('closed')
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(calls, ['api repos/o/r/issues/42 --jq .state'])

    def test_publication_waits_for_the_release_environment_and_its_credential(self):
        publish = self.jobs['publish']
        self.assertEqual(publish['environment'], 'release')
        self.assertEqual(publish['needs'], 'prepare')
        steps = publish['steps']
        self.assertIn('RELEASE_TOKEN', steps[0]['run'])
        self.assertIn('exit 1', steps[0]['run'])
        first_mutation = next(i for i, step in enumerate(steps) if 'gh release create' in step.get('run', ''))
        self.assertGreater(first_mutation, 0)

    def test_every_workflow_pr_merges_only_after_its_checks_pass(self):
        """#79: auto-merge needs branch protection on main, so no step relies on it."""
        steps = [step for step in self.jobs['publish']['steps'] if 'gh pr create' in step.get('run', '')]
        self.assertEqual(len(steps), 4)
        for step in steps:
            run = step['run']
            with self.subTest(step=step.get('name')):
                self.assertLess(run.index('gh pr checks'), run.index('gh pr merge'))
                self.assertIn('--fail-fast', run)
                self.assertIn('--repo "$GITHUB_REPOSITORY"', run)
                self.assertNotIn('--auto', run)

    def test_no_separate_tap_is_written(self):
        """The formula lives in this repository (#45)."""
        text = WORKFLOW.read_text(encoding='utf-8')
        self.assertNotIn('homebrew-agentos', text)
        self.assertNotIn('TAP', text)

    def test_a_release_candidate_is_a_pre_release_and_never_latest(self):
        """#2283: the same workflow and approval; `newest` is false for it, so every install path stays put."""
        create = self.step('gh release create')
        self.assertIn('*-rc.*) kind=(--prerelease)', create['run'])
        self.assertIn('--latest="$NEWEST" "${kind[@]}"', create['run'])
        check = next(step for step in self.jobs['prepare']['steps'] if step.get('id') == 'check')['run']
        self.assertIn('[0-9A-Za-z.-]+', check)
        publish = self.jobs['publish']
        self.assertEqual(publish['environment'], 'release')
        gated = [step.get('id') or step['name'] for step in publish['steps']
                 if step.get('if') == "steps.newest.outputs.newest == 'true'"]
        self.assertEqual(len(gated), 3, 'formula, installer pin and site stay behind `newest`')

    def test_the_release_branch_pattern_accepts_a_candidate_and_only_that(self):
        check = next(step for step in self.jobs['prepare']['steps'] if step.get('id') == 'check')['run']
        pattern = re.search(r"sed -nE '([^']+)'", check)[1]
        for head, issue in (('release/12-v1.0.0-rc.1', '12'), ('release/12-v1.0.0', '12')):
            out = subprocess.run(['sed', '-nE', pattern], input=head + '\n', capture_output=True, text=True).stdout
            self.assertEqual(out.strip(), issue, head)
        for head in ('release/12', 'feature/12-v1.0.0-rc.1', 'release/x-v1.0.0-rc.1'):
            out = subprocess.run(['sed', '-nE', pattern], input=head + '\n', capture_output=True, text=True).stdout
            self.assertEqual(out.strip(), '', head)

    def test_every_wait_is_bounded(self):
        self.assertIn('timeout-minutes', self.jobs['publish'])
        for step in self.jobs['publish']['steps']:
            if 'gh pr checks' in step.get('run', '') or 'sleep 30' in step.get('run', ''):
                with self.subTest(step=step.get('name')):
                    self.assertIn('timeout-minutes', step)


if __name__ == '__main__':
    unittest.main()
