"""Verify connector policy decisions and the hooks installed in both clients."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / 'claude' / 'hooks'))
import common  # noqa: E402
import connector_merge  # noqa: E402

SLUG = 'example/widgets'
HEAD = 'a' * 40
NUMBER = 42
APP = 'mcp__codex_apps__github_merge_pull_request'
AUTO = 'mcp__codex_apps__github_enable_auto_merge'
OFFICIAL = ('mcp__github__merge_pull_request', 'mcp__github-mcp-server__merge_pull_request',
            'mcp__plugin_github_github__merge_pull_request')
UNRELATED = ('mcp__github__pull_request_read', 'mcp__codex_apps__github_disable_auto_merge',
             'mcp__other__merge_pull_request', 'prefix_' + APP, APP + '_extra')


def event(tool=APP, **options):
    args = ({'owner': 'example', 'repo': 'widgets', 'pullNumber': NUMBER} if tool in OFFICIAL
            else {'repository_full_name': SLUG, 'pr_number': NUMBER})
    return {'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': dict(args, **options)}


def pr_metadata(branch='main', head=HEAD, url='https://github.com/%s/pull/%d' % (SLUG, NUMBER)):
    return json.dumps({'url': url, 'baseRefName': branch, 'headRefOid': head})


class ConnectorMerge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / 'config.json'
        config_patch = patch.multiple(common, CONFIG_PATH=str(self.config), _CONFIG=None)
        config_patch.start()
        self.addCleanup(config_patch.stop)

    def policy(self, **gate):
        self.config.write_text(json.dumps({'pr_gate': gate}), encoding='utf-8')
        common.config(reload=True)

    def test_covered_merge_redirects_each_connector_schema_with_the_verified_head(self):
        for tool in (APP, *OFFICIAL):
            with self.subTest(tool=tool), patch.object(connector_merge.subprocess, 'run') as gh:
                gh.return_value.stdout = pr_metadata(url='https://github.com/Example/Widgets/pull/42')
                expected_key = 'expectedHeadSha' if tool in OFFICIAL else 'expected_head_sha'
                reason = connector_merge.deny_reason(event(tool, merge_method='squash', **{expected_key: HEAD}))
                self.assertIn('gh pr merge 42 --repo github.com/%s --match-head-commit %s --squash' % (SLUG, HEAD),
                              reason)
                self.assertEqual(gh.call_args.args[0][1:],
                                 ['pr', 'view', '42', '--repo', 'github.com/' + SLUG,
                                  '--json', 'url,baseRefName,headRefOid'])
                self.assertEqual(gh.call_args.kwargs['timeout'], connector_merge.GH_TIMEOUT)
                self.assertTrue(gh.call_args.kwargs['check'])

    def test_policy_applies_custom_repo_and_branch_filters_to_both_operations(self):
        self.policy(repos=' EXAMPLE/Widgets ', branches=' release ')
        with patch.object(connector_merge.subprocess, 'run') as gh:
            for tool in (APP, AUTO):
                self.assertEqual(connector_merge.deny_reason(event(tool, repository_full_name='example/other')), '')
            self.assertIn('Auto-merge is blocked', connector_merge.deny_reason(event(AUTO)))
            gh.assert_not_called()
            gh.return_value.stdout = pr_metadata(branch='main')
            self.assertEqual(connector_merge.deny_reason(event()), '')
            gh.return_value.stdout = pr_metadata(branch='release')
            self.assertIn('--match-head-commit ' + HEAD, connector_merge.deny_reason(event()))

    def test_disabled_gate_and_empty_filters_allow_connector_operations(self):
        with patch.object(connector_merge.subprocess, 'run') as gh:
            for gate in ({'enabled': False}, {'branches': []}, {'repos': []}):
                with self.subTest(gate=gate):
                    self.policy(**gate)
                    for tool in (APP, AUTO, *OFFICIAL):
                        self.assertEqual(connector_merge.deny_reason(event(tool)), '')
            gh.assert_not_called()

    def test_default_and_malformed_switches_block_scheduling_without_a_lookup(self):
        with patch.object(connector_merge.subprocess, 'run') as gh:
            self.assertIn('Auto-merge is blocked', connector_merge.deny_reason(event(AUTO)))
            self.policy(enabled='false')
            self.assertIn('Auto-merge is blocked', connector_merge.deny_reason(event(AUTO)))
            gh.assert_not_called()

    def test_unrelated_tools_do_not_load_the_policy(self):
        with patch.object(connector_merge, 'gate_branches') as branches:
            for tool in UNRELATED:
                self.assertEqual(connector_merge.deny_reason(event(tool)), '')
            branches.assert_not_called()

    def test_invalid_target_or_head_fails_before_lookup(self):
        with patch.object(connector_merge.subprocess, 'run') as gh:
            for payload in (event(pr_number=True), event(pr_number='42'), event(AUTO, pr_number=0),
                            event(repository_full_name='example'), event(OFFICIAL[0], pullNumber=0),
                            event(OFFICIAL[0], repo=''), event(expected_head_sha='unverified')):
                with self.subTest(payload=payload):
                    self.assertIn('incomplete or invalid', connector_merge.deny_reason(payload))
            gh.assert_not_called()

    def test_lookup_failure_or_unusable_metadata_holds_the_merge(self):
        for failure in (subprocess.TimeoutExpired('gh', 4), OSError('gh unavailable'),
                        subprocess.CalledProcessError(1, 'gh'), 'invalid JSON', '{}',
                        pr_metadata(head=''), pr_metadata(branch=' '),
                        pr_metadata(url='https://github.com/example/widgets/pull/41'),
                        pr_metadata(url='https://github.com/example/other/pull/42')):
            with self.subTest(failure=failure), patch.object(connector_merge.subprocess, 'run') as gh:
                if isinstance(failure, Exception):
                    gh.side_effect = failure
                else:
                    gh.return_value.stdout = failure
                self.assertIn('Could not verify', connector_merge.deny_reason(event()))

    def test_stale_expected_head_requires_review_before_retry(self):
        with patch.object(connector_merge.subprocess, 'run') as gh:
            gh.return_value.stdout = pr_metadata()
            for tool, field in ((APP, 'expected_head_sha'), (OFFICIAL[0], 'expectedHeadSha')):
                reason = connector_merge.deny_reason(event(tool, **{field: 'b' * 40}))
                self.assertIn('head moved', reason)
                self.assertNotIn('gh pr merge', reason)


class InstalledConnectorHooks(unittest.TestCase):
    def test_installed_matchers_and_commands_in_both_clients(self):
        with tempfile.TemporaryDirectory(prefix='akit-connector-') as tmp:
            root = Path(tmp)
            home, kit, local = (root / name for name in ('test home', 'kit', 'policy'))
            (home / '.codex').mkdir(parents=True)
            local.mkdir()
            shutil.copyfile(CORE / 'templates' / 'core' / 'AGENTS.md', local / 'AGENTS.md')
            (local / 'config.json').write_text(json.dumps({'pr_gate': {'branches': ['release']}}), encoding='utf-8')
            shutil.copytree(CORE, kit, ignore=shutil.ignore_patterns('.git', 'build', 'local', 'tests', '__pycache__'))
            gh = root / 'gh'
            gh.write_text('#!/bin/sh\n[ "$1 $2" = "pr view" ] || exit 1\nprintf "%s\\n" "$PR_METADATA"\n',
                          encoding='utf-8')
            gh.chmod(0o700)
            env = dict(os.environ, HOME=str(home), AGENT_CORE_DIR=str(kit), AGENT_CORE_LOCAL=str(local),
                       AGENT_CORE_BACKUP=str(local / 'backups' / 'test'), AGENT_CORE_CODEX_RUNNING='0',
                       AGENT_CORE_GH=str(gh), PR_METADATA=pr_metadata(branch='release'))
            for args in (('--install-claude',), ('--merge-settings', 'keep'), ('--install-codex',)):
                out = subprocess.run([sys.executable, str(kit / 'bin' / 'build.py'), *args],
                                     cwd=kit, env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            # Use the installed location markers just as a new session does.
            env.pop('AGENT_CORE_DIR')
            env.pop('AGENT_CORE_LOCAL')
            script = home / '.claude' / 'hooks' / 'agent-core' / 'connector_merge.py'
            self.assertTrue(script.is_file())
            for settings in ('.claude/settings.json', '.codex/hooks.json'):
                with self.subTest(settings=settings):
                    entries = json.loads((home / settings).read_text(encoding='utf-8'))['hooks']['PreToolUse']
                    bridge = [(entry['matcher'], hook) for entry in entries for hook in entry['hooks']
                              if 'connector_merge.py' in hook['command']]
                    self.assertTrue(any(re.search(entry['matcher'], 'Bash') and
                                        any('guard.py' in h['command'] or 'codex_hook.py pre-bash' in h['command']
                                            for h in entry['hooks']) for entry in entries))
                    for tool in UNRELATED:
                        self.assertFalse(any(re.search(matcher, tool) for matcher, _ in bridge))
                    for tool in (APP, AUTO, *OFFICIAL):
                        (hook,) = [hook for matcher, hook in bridge if re.search(matcher, tool)]
                        self.assertGreater(hook['timeout'], connector_merge.GH_TIMEOUT)
                        if settings.startswith('.claude/'):
                            self.assertEqual(hook['onFailure'], 'block')
                        for payload, code, message in (
                                (json.dumps(event(tool)), 2, 'Auto-merge is blocked' if tool == AUTO else HEAD),
                                ('invalid JSON', 2, 'Could not verify GitHub merge policy')):
                            out = subprocess.run(hook['command'], shell=True, cwd=kit, env=env,
                                                 input=payload, capture_output=True, text=True, timeout=10)
                            self.assertEqual(out.returncode, code, out.stderr)
                            self.assertIn(message, out.stderr)
                    hook = next(h for matcher, h in bridge if re.search(matcher, APP))
                    out = subprocess.run(hook['command'], shell=True, cwd=kit,
                                         env=dict(env, PR_METADATA=pr_metadata(branch='main')),
                                         input=json.dumps(event()), capture_output=True, text=True, timeout=10)
                    self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == '__main__':
    unittest.main()
