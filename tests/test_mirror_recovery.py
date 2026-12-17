"""Exercise the deployment shell commands without GitHub or OSS credentials."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

WORKFLOW = (Path(__file__).resolve().parents[1] / '.github/workflows/update-index.yml').read_text()


def script(step):
    section = WORKFLOW.split('- name: ' + step, 1)[1].split('        run: |\n', 1)[1]
    return textwrap.dedent(re.split(r'\n(?= {0,8}\S)', section, 1)[0])


class MirrorRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.output = root / 'output'
        self.output.touch()
        self.env = dict(os.environ, GITHUB_OUTPUT=str(self.output),
                        GITHUB_STEP_SUMMARY=str(root / 'summary'),
                        GITHUB_RUN_ID='42', GITHUB_REPOSITORY='owner/repo',
                        OSS_PREFIX='custom prefix')

    def execute(self, step, setup):
        return subprocess.run(['bash', '-eo', 'pipefail', '-c', setup + '\n' + script(step)],
                              env=self.env, capture_output=True, text=True)

    def test_only_transient_errors_and_sync_deadlines_request_recovery(self):
        for code in (0, 1, 75, 124):
            with self.subTest(code=code):
                self.output.write_text('')
                result = self.execute('Sync APT repository to Aliyun OSS',
                                      'timeout() { return %d; }' % code)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(self.output.read_text(),
                                 'retry_mirror=true\n' if code in (75, 124) else '')

    def test_dispatch_once_on_main_with_original_prefix_or_defer_to_pending_run(self):
        job = WORKFLOW.split('  recover-mirror:', 1)[1].split('  complete-withdrawals:', 1)[0]
        for guard in ('!inputs.mirror_recovery', 'github.run_attempt == 1',
                      "github.ref == 'refs/heads/main'", "outputs.retry_mirror == 'true'"):
            self.assertIn(guard, job)
        for latest in ('42', '43'):
            self.env['LATEST'] = latest
            result = self.execute('Schedule one fresh deployment', '''
                gh() {
                  if [[ $1 == api ]]; then echo "$LATEST"
                  else printf '%s\\n' "$@" >> "$GITHUB_OUTPUT"; fi
                }
            ''')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.output.read_text().splitlines(), [
                'workflow', 'run', 'update-index.yml', '--repo', 'owner/repo', '--ref', 'main',
                '-f', 'mirror_recovery=true', '-f', 'sync_oss=true', '-f', 'oss_prefix=custom prefix'
            ] if latest == '42' else [])
            self.output.write_text('')

    def test_preinstalled_tools_skip_apt_and_only_missing_packages_are_installed(self):
        setup = '''
            command() { [[ "$2" != "$MISSING" ]]; }
            sudo() { echo "$@"; }
        '''
        self.env['MISSING'] = ''
        result = self.execute('Install tools', setup)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')
        self.env['MISSING'] = 'dpkg-scanpackages'
        result = self.execute('Install tools', setup)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip().endswith('install -y dpkg-dev'))
