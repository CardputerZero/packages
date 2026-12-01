"""Guard GitHub Actions' 21,000-character limit for each run command."""
import re
import subprocess
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github/workflows'
RUN_LIMIT = 21_000


def run_commands(source):
    """Extract ordinary inline and block run scalars used by these workflows."""
    lines = source.splitlines()
    for index, line in enumerate(lines):
        match = re.fullmatch(r'( *)(- +)?run:\s*(.*)', line)
        if not match:
            continue
        indent, dash, value = match.groups()
        key_indent = len(indent) + len(dash or '')
        if re.fullmatch(r'[|>][-+]?\s*(?:#.*)?', value):
            end = index + 1
            while end < len(lines):
                candidate = lines[end]
                if candidate.strip() and len(candidate) - len(candidate.lstrip()) <= key_indent:
                    break
                end += 1
            value = textwrap.dedent('\n'.join(lines[index + 1:end])).rstrip('\n') + '\n'
        yield index + 1, value


class WorkflowLimitsTests(unittest.TestCase):
    def test_run_command_lengths(self):
        commands = 0
        for path in sorted(WORKFLOWS.glob('*.y*ml')):
            for line, command in run_commands(path.read_text()):
                commands += 1
                with self.subTest(workflow=path.name, line=line):
                    self.assertLessEqual(len(command), RUN_LIMIT,
                                         f'{path.name}:{line}: run command has {len(command)} characters')
        self.assertGreater(commands, 0)

    def test_length_check_detects_indented_multiline_run(self):
        source = '      run: |\n        ' + 'x' * RUN_LIMIT + '\n      name: next\n'
        self.assertGreater(len(list(run_commands(source))[0][1]), RUN_LIMIT)
        source = '      - run: |\n          ' + 'x' * RUN_LIMIT + '\n      - run: echo next\n'
        commands = list(run_commands(source))
        self.assertEqual(len(commands), 2)
        self.assertGreater(len(commands[0][1]), RUN_LIMIT)

    def test_validation_uses_trusted_base_script(self):
        workflow = (WORKFLOWS / 'validate-pr.yml').read_text()
        script = ROOT / '.github/scripts/validate-package-pr.sh'
        self.assertIn('git show "$BASE_SHA:.github/scripts/validate-package-pr.sh" > "$script"', workflow)
        self.assertIn('bash -e "$script"', workflow)
        self.assertIn('contents: read', workflow)
        self.assertNotIn('${{', script.read_text())
        subprocess.run(['bash', '-n', str(script)], check=True)
