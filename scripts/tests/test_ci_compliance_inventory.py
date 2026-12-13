#!/usr/bin/env python3
"""The real audit runner supplies one safe inventory to both setup plays."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/run-ci-compliance-audits.sh'


class ComplianceInventory(unittest.TestCase):
    def run_runner(self, overrides=None, fail_first=False, source=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / 'repo/scripts'
            scripts.mkdir(parents=True)
            runner = scripts / SCRIPT.name
            runner.write_text(SCRIPT.read_text() if source is None else source)
            commands = root / 'bin'
            commands.mkdir()
            ci_temp = root / 'runner-temp'
            ci_temp.mkdir()
            capture = root / 'calls.jsonl'
            fake = commands / 'ansible-playbook'
            fake.write_text('#!' + sys.executable + '\n' + '''import json, os, pathlib, stat, sys
args = sys.argv[1:]
path = pathlib.Path(args[args.index('-i') + 1])
play = next(a for a in args if a.endswith('.yml'))
record = {'play': play, 'args': args, 'path': str(path),
          'mode': stat.S_IMODE(path.stat().st_mode),
          'inventory': json.loads(path.read_text()),
          'key_modes': {p.name: stat.S_IMODE(p.stat().st_mode)
                        for p in path.parent.glob('vps-scaffold-ci-key.*') if not p.name.endswith('.pub')}}
with open(os.environ['CAPTURE'], 'a') as out:
    out.write(json.dumps(record) + '\\n')
if os.environ.get('FAIL_FIRST') == '1':
    sys.exit(2)
if play.endswith('site-first-run.yml'):
    sys.exit(73)  # Stop before any host audit command runs.
''')
            fake.chmod(0o755)
            systemctl = commands / 'systemctl'
            systemctl.write_text('#!/bin/sh\nexit 1\n')
            systemctl.chmod(0o755)
            # A mistaken host-changing command must stop the test, never run.
            sudo = commands / 'sudo'
            sudo.write_text('#!/bin/sh\nexit 98\n')
            sudo.chmod(0o755)
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('ANSIBLE_', 'DEPLOY_')) and k != 'XDG_CACHE_HOME'}
            env.update(PATH=str(commands) + os.pathsep + os.environ['PATH'], RUNNER_TEMP=str(ci_temp),
                       CAPTURE=str(capture), FAIL_FIRST='1' if fail_first else '0')
            env.update(overrides or {})
            result = subprocess.run(['bash', str(runner)], env=env, capture_output=True, text=True, timeout=20)
            records = [json.loads(line) for line in capture.read_text().splitlines()] if capture.exists() else []
            leftovers = list(ci_temp.glob('vps-scaffold-ci-*'))
            self.assertEqual(leftovers, [], 'inventory and generated key files must be removed on exit')
            return result, records

    def assert_setup_contract(self, records):
        self.assertEqual([r['play'] for r in records], ['ansible/bootstrap.yml', 'ansible/site-first-run.yml'])
        self.assertEqual(records[0]['path'], records[1]['path'])
        self.assertTrue(records[0]['path'].endswith('.json'), 'Ansible must select the JSON/YAML inventory parser')
        self.assertEqual(records[0]['inventory'], records[1]['inventory'])
        for r in records:
            self.assertEqual(r['mode'], 0o600)
            self.assertTrue(all(mode == 0o600 for mode in r['key_modes'].values()))
            protected = ('deploy_user_public_key', 'deploy_admin_public_key',
                         'deploy_restricted_mode', 'deploy_release_tree',
                         'deploy_verify_signature', 'deploy_access_exceptions')
            for arg in r['args']:
                self.assertFalse(any(name in arg for name in protected),
                                 'setup variables must not be overridden by higher-precedence extra vars')
            group = r['inventory']['all']
            self.assertEqual(set(group['hosts']), {'ci-runner'})
            self.assertEqual(group['hosts']['ci-runner']['ansible_connection'], 'local')
            variables = group['vars']
            deploy = variables['deploy_user_public_key'].split()
            admin = variables['deploy_admin_public_key'].split()
            self.assertEqual(deploy[0], 'ssh-ed25519')
            self.assertEqual(admin[0], 'ssh-ed25519')
            self.assertNotEqual(deploy[:2], admin[:2], 'admin and deploy must use distinct key material')
            self.assertIs(variables['deploy_restricted_mode'], True)
            self.assertIs(variables['deploy_release_tree'], False)
            self.assertIs(variables['deploy_verify_signature'], False)
            self.assertEqual({e['name'] for e in variables['deploy_access_exceptions']},
                             {'checkout-layout', 'unsigned-deploy'})
            self.assertTrue(all(len(e['reason']) >= 10 for e in variables['deploy_access_exceptions']))
        return records[0]['inventory']['all']['vars']

    def test_generated_identities_and_exceptions_reach_both_plays(self):
        result, records = self.run_runner()
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assert_setup_contract(records)
        self.assertEqual(len(records[0]['key_modes']), 2)

    def test_supplied_public_keys_are_preserved_without_shell_or_json_interpretation(self):
        supplied = {'DEPLOY_USER_PUBLIC_KEY': 'ssh-ed25519 AAAADEPLOY ci "quoted" $(false)',
                    'DEPLOY_ADMIN_PUBLIC_KEY': 'ssh-ed25519 AAAAADMIN ci `false` \\comment'}
        result, records = self.run_runner(supplied)
        self.assertEqual(result.returncode, 73, result.stderr)
        variables = self.assert_setup_contract(records)
        self.assertEqual(variables['deploy_user_public_key'], supplied['DEPLOY_USER_PUBLIC_KEY'])
        self.assertEqual(variables['deploy_admin_public_key'], supplied['DEPLOY_ADMIN_PUBLIC_KEY'])

    def test_failed_bootstrap_stops_before_site_play_and_cleans_up(self):
        result, records = self.run_runner(fail_first=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual([r['play'] for r in records], ['ansible/bootstrap.yml'])


if __name__ == '__main__':
    unittest.main()
