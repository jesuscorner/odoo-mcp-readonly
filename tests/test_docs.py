"""Copy-paste snippets in the docs must stay valid, and CI must keep running the suite."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
SHELL_BLOCKS = re.findall(r"```(?:sh|bash|shell)\n(.*?)```", README, re.DOTALL)


def bash_syntax_ok(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
def test_syntax_checker_catches_unquoted_placeholders():
    # The bug this guards against: `export X=<your-subject-id>` is a redirection.
    assert bash_syntax_ok("export MCP_OAUTH_ALLOWED_SUBJECTS=<your-subject-id>\n").returncode != 0


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
@pytest.mark.parametrize("block", SHELL_BLOCKS, ids=lambda b: b.splitlines()[0][:40])
def test_readme_shell_snippets_parse(block):
    result = bash_syntax_ok(block)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
def test_env_example_parses_with_every_line_uncommented():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assignments = [re.sub(r"^# ?", "", line) for line in lines if re.match(r"^#? ?[A-Z_]+=", line)]
    assert assignments
    result = bash_syntax_ok("\n".join(assignments) + "\n")
    assert result.returncode == 0, result.stderr


def test_readme_has_shell_snippets():
    assert len(SHELL_BLOCKS) >= 3


def test_ci_runs_locked_install_and_pytest_on_python_312():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "uv sync --frozen" in workflow
    assert re.search(r"run: uv run --frozen pytest", workflow)
    assert 'python-version: "3.12"' in workflow
    # Third-party actions are pinned to a commit.
    for ref in re.findall(r"uses: \S+@(\S+)", workflow):
        assert re.fullmatch(r"[0-9a-f]{40}", ref), ref
