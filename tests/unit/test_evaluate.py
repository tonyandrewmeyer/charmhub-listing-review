# Copyright 2025 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Test the automated criteria evaluation."""

import http.client
import subprocess  # ruff: ignore[suspicious-subprocess-import]
from unittest import mock

import pytest

import charmhub_listing_review.evaluate as evaluate
import charmhub_listing_review.update_issue as update_issue
from charmhub_listing_review.sphinx_refs import convert_sphinx_refs


class TestGetDefaultBranch:
    @mock.patch('subprocess.run')
    def test_detects_main(self, mock_run):
        mock_run.return_value = mock.Mock(stdout='ref: refs/heads/main\tHEAD\nabc123\tHEAD\n')
        assert evaluate.get_default_branch('https://github.com/org/repo') == 'main'

    @mock.patch('subprocess.run')
    def test_detects_master(self, mock_run):
        mock_run.return_value = mock.Mock(stdout='ref: refs/heads/master\tHEAD\nabc123\tHEAD\n')
        assert evaluate.get_default_branch('https://github.com/org/repo') == 'master'

    @mock.patch('subprocess.run')
    def test_detects_custom_branch(self, mock_run):
        mock_run.return_value = mock.Mock(stdout='ref: refs/heads/26.04\tHEAD\nabc123\tHEAD\n')
        assert evaluate.get_default_branch('https://github.com/org/repo') == '26.04'

    @mock.patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, 'git'))
    def test_falls_back_to_main_on_error(self, mock_run):
        assert evaluate.get_default_branch('https://github.com/org/repo') == 'main'

    @mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('git', 5))
    def test_falls_back_to_main_on_timeout(self, mock_run):
        assert evaluate.get_default_branch('https://github.com/org/repo') == 'main'


class TestEvaluateCharmDir:
    """Test that evaluate() correctly handles the charm_dir parameter."""

    @mock.patch('charmhub_listing_review.evaluate._clone_repo')
    def test_evaluate_with_charm_dir(self, mock_clone, tmp_path):
        """evaluate() runs checks against the subdirectory."""
        charm_subdir = tmp_path / 'charms' / 'my-charm'
        charm_subdir.mkdir(parents=True)
        (charm_subdir / 'charmcraft.yaml').write_text(
            'name: my-charm\ntitle: My Charm\nsummary: A charm.\n'
            'description: A charm that does things.\n'
        )
        (charm_subdir / 'pyproject.toml').write_text('[project]\nrequires-python = ">=3.10"\n')
        mock_clone.return_value = tmp_path
        evaluation = evaluate.evaluate(
            charm_name='my-charm',
            repository_url='https://github.com/org/my-charm-operator',
            linting_url='',
            contribution_url='',
            license_url='',
            security_url='',
            charm_dir='charms/my-charm',
        )
        # python_requires_version should pass because pyproject.toml is in the subdirectory.
        python_result = [r for r in evaluation.checks if r.name == 'python_requires_version']
        assert python_result
        assert python_result[0].passed is True

    @mock.patch('charmhub_listing_review.evaluate._clone_repo')
    def test_evaluate_rejects_absolute_charm_dir(self, mock_clone):
        with pytest.raises(ValueError, match='relative path'):
            evaluate.evaluate(
                charm_name='my-charm',
                repository_url='https://github.com/org/repo',
                linting_url='',
                contribution_url='',
                license_url='',
                security_url='',
                charm_dir='/etc',
            )
        mock_clone.assert_not_called()

    @mock.patch('charmhub_listing_review.evaluate._clone_repo')
    def test_evaluate_rejects_traversal_charm_dir(self, mock_clone):
        with pytest.raises(ValueError, match="'\\.\\.'") as exc_info:
            evaluate.evaluate(
                charm_name='my-charm',
                repository_url='https://github.com/org/repo',
                linting_url='',
                contribution_url='',
                license_url='',
                security_url='',
                charm_dir='../../etc',
            )
        assert not isinstance(exc_info.value, evaluate.CharmDirNotFoundError)
        mock_clone.assert_not_called()

    @mock.patch('charmhub_listing_review.evaluate._clone_repo')
    def test_evaluate_rejects_nonexistent_charm_dir(self, mock_clone, tmp_path):
        mock_clone.return_value = tmp_path
        with pytest.raises(evaluate.CharmDirNotFoundError, match='does not exist') as exc_info:
            evaluate.evaluate(
                charm_name='my-charm',
                repository_url='https://github.com/org/repo',
                linting_url='',
                contribution_url='',
                license_url='',
                security_url='',
                charm_dir='nonexistent',
            )
        # It's still a ValueError, so existing callers that catch that are unaffected.
        assert isinstance(exc_info.value, ValueError)
        assert exc_info.value.charm_dir == 'nonexistent'
        # The checks that don't need the charm directory still ran.
        assert [c.name for c in exc_info.value.checks] == [
            'coding_conventions',
            'contribution_guidelines',
            'license_statement',
            'security_doc',
            'check_charm_name',
            'repository_name',
        ]

    @mock.patch('charmhub_listing_review.evaluate._clone_repo')
    def test_evaluate_absolute_charm_dir_is_not_a_missing_dir(self, mock_clone):
        with pytest.raises(ValueError) as exc_info:
            evaluate.evaluate(
                charm_name='my-charm',
                repository_url='https://github.com/org/repo',
                linting_url='',
                contribution_url='',
                license_url='',
                security_url='',
                charm_dir='/etc',
            )
        assert not isinstance(exc_info.value, evaluate.CharmDirNotFoundError)
        # The path is rejected before any clone.
        mock_clone.assert_not_called()


class TestCloneRepo:
    @mock.patch('subprocess.run')
    def test_clone_without_branch(self, mock_run):
        evaluate._clone_repo('https://github.com/org/repo')
        cmd = mock_run.call_args[0][0]
        assert '--branch' not in cmd

    @mock.patch('subprocess.run')
    def test_clone_with_branch(self, mock_run):
        evaluate._clone_repo('https://github.com/org/repo', branch='develop')
        cmd = mock_run.call_args[0][0]
        assert '--branch' in cmd
        assert cmd[cmd.index('--branch') + 1] == 'develop'

    @mock.patch('subprocess.run')
    def test_clone_with_empty_branch(self, mock_run):
        evaluate._clone_repo('https://github.com/org/repo', branch='')
        cmd = mock_run.call_args[0][0]
        assert '--branch' not in cmd


@pytest.mark.parametrize(
    'name,expected',
    [
        ('valid-name', True),
        ('Invalid-Name', False),
        ('invalid--name', False),
        ('invalid_name', False),
        ('validname', True),
        ('-invalid', False),
        ('invalid-', False),
    ],
)
@pytest.mark.parametrize('method', ['action_names', 'option_names'])
def test_check_action_and_config_names(name, expected, method, tmp_path):
    charmcraft_yaml = tmp_path / 'charmcraft.yaml'
    if method == 'action_names':
        yaml_content = f"""
name: test-charm
actions:
    {name}: {{}}
"""
    else:  # option_names
        yaml_content = f"""
name: test-charm
config:
    options:
        {name}: {{}}
"""
    charmcraft_yaml.write_text(yaml_content)
    result = getattr(evaluate, method)(tmp_path)
    assert result.passed == expected


@pytest.mark.parametrize(
    'charm_name,expected',
    [
        # Shapes the documentation gives as correct.
        ('mega-calendar', True),
        ('mega-calendar-k8s', True),
        ('argo-server-k8s', True),
        ('foo-integrator', True),
        ('bar-configurator', True),
        ('postgresql', True),
        # Don't allow an `operator` or `charm` prefix/suffix.
        ('mega-calendar-operator', False),
        ('mega-calendar-charm', False),
        ('operator-mega-calendar', False),
        ('charm-mega-calendar', False),
        # A segment that merely contains the word is fine -- only whole
        # leading/trailing segments are reserved.
        ('charmcraft-dashboard', True),
        ('mega-operators', True),
        # Character set and hyphen placement.
        ('Mega-Calendar', False),
        ('mega_calendar', False),
        ('mega--calendar', False),
        ('-mega-calendar', False),
        ('mega-calendar-', False),
        ('', False),
        # ASCII specifically: `islower()` and `isalnum()` both accept these,
        # which is why the check does not use them.
        ('mega-café', False),
        # Written as an escape: ruff rejects the literal as an ambiguous
        # character, which is rather the point of the case.
        ('mega-calendar\u0661', False),  # ARABIC-INDIC DIGIT ONE
    ],
)
def test_check_charm_name(charm_name, expected):
    result = evaluate.check_charm_name(charm_name)
    assert result.passed == expected
    assert result.checklist_id == 'charm-name'


def test_check_charm_name_text_matches_the_checklist_item():
    """Check that `check_charm_name`'s text appears verbatim in `issue_comment`.

    This is important because `apply_automated_checks` ticks requirements by
    matching the unticked text then swapping in the ticked text.
    """
    unticked = evaluate.check_charm_name('Not-A-Valid-Name')
    comment = update_issue.issue_comment(
        name='mega-calendar',
        demo_url='https://example.com/demo',
        documentation_link='https://example.com/docs',
        ci_release_url='https://example.com/release',
        ci_integration_url='https://example.com/integration',
    )
    assert convert_sphinx_refs(unticked.description) in comment


@mock.patch('charmhub_listing_review.evaluate._url_ok')
@pytest.mark.parametrize('status,expected', [(True, True), (False, False)])
def test_contribution_guidelines(mock_url_ok, status, expected):
    mock_url_ok.return_value = status
    result = evaluate.contribution_guidelines('url')
    assert result.passed == expected


@mock.patch('charmhub_listing_review.evaluate._url_ok')
@pytest.mark.parametrize('status,expected', [(True, True), (False, False)])
def test_coding_conventions(mock_url_ok, status, expected):
    mock_url_ok.return_value = status
    result = evaluate.coding_conventions('url')
    assert result.passed == expected
    assert result.checklist_id == 'best-practice-automated-ci'
    assert result.description.replace('* [x]', '* [ ]') == (
        '* [ ] The quality assurance pipeline of a charm should be automated '
        'using a continuous integration (CI) system.'
    )


@pytest.mark.parametrize(
    'error', [http.client.IncompleteRead(b'partial'), http.client.BadStatusLine('nope')]
)
def test_url_helpers_treat_http_protocol_errors_as_failure(error):
    """`HTTPException` is not an `OSError`, so it needs catching separately."""
    with mock.patch('urllib.request.urlopen', side_effect=error):
        assert evaluate._fetch_url('https://example.com/LICENSE') is None
        assert evaluate._url_ok('https://example.com/') is False


@mock.patch('charmhub_listing_review.evaluate._fetch_url')
@pytest.mark.parametrize('license_hash', sorted(evaluate._known_licenses))
def test_license_statement_known_license(mock_fetch, license_hash):
    mock_fetch.return_value = 'Some License Version x.0, January 1979'
    with mock.patch('hashlib.sha512') as mock_hash:
        mock_hash.return_value.hexdigest.return_value = license_hash
        result = evaluate.license_statement('url')
        assert result.passed is True


@mock.patch('charmhub_listing_review.evaluate._fetch_url')
def test_license_statement_fails(mock_fetch):
    mock_fetch.return_value = None
    result = evaluate.license_statement('url')
    assert result.passed is False

    mock_fetch.return_value = 'Some Unknown License'
    result = evaluate.license_statement('url')
    assert result.passed is False


@mock.patch('charmhub_listing_review.evaluate._fetch_url')
def test_license_statement_fetches_raw_content(mock_fetch):
    """The GitHub web page for a file is HTML, so the license must be fetched raw."""
    mock_fetch.return_value = None
    evaluate.license_statement('https://github.com/canonical/my-charm/blob/main/LICENSE')
    mock_fetch.assert_called_once_with(
        'https://raw.githubusercontent.com/canonical/my-charm/main/LICENSE'
    )


@pytest.mark.parametrize(
    'url,expected',
    [
        (
            'https://github.com/canonical/my-charm/blob/main/LICENSE',
            'https://raw.githubusercontent.com/canonical/my-charm/main/LICENSE',
        ),
        (
            'https://github.com/canonical/my-charm/blob/26.04/charms/my-charm/LICENSE',
            'https://raw.githubusercontent.com/canonical/my-charm/26.04/charms/my-charm/LICENSE',
        ),
        # Not a GitHub blob URL: left alone.
        ('file:///home/charmer/my-charm/LICENSE', 'file:///home/charmer/my-charm/LICENSE'),
        (
            'https://raw.githubusercontent.com/canonical/my-charm/main/LICENSE',
            'https://raw.githubusercontent.com/canonical/my-charm/main/LICENSE',
        ),
        (
            'https://git.launchpad.net/my-charm/plain/LICENSE',
            'https://git.launchpad.net/my-charm/plain/LICENSE',
        ),
    ],
)
def test_raw_content_url(url, expected):
    assert evaluate._raw_content_url(url) == expected


@mock.patch('charmhub_listing_review.evaluate._url_ok')
@pytest.mark.parametrize('status,expected', [(True, True), (False, False)])
def test_security_doc(mock_url_ok, status, expected):
    mock_url_ok.return_value = status
    result = evaluate.security_doc('url')
    assert result.passed == expected


@pytest.mark.parametrize(
    'url,charm_name,expected',
    [
        ('https://github.com/canonical/foo-operator', 'foo', True),
        ('https://github.com/canonical/foo-operators', 'foo', True),
        ('https://github.com/canonical/bar', 'foo', False),
        ('https://github.com/canonical/data-integrator', 'data-integrator', True),
        ('https://github.com/canonical/data-integrator-operator', 'data-integrator', False),
        ('https://github.com/canonical/data-integrator', 'foo', False),
        (
            'https://github.com/canonical/request-authentication-configurator',
            'request-authentication-configurator',
            True,
        ),
        ('https://github.com/canonical/foo', 'foo', False),
    ],
)
def test_repository_name(url, charm_name, expected):
    result = evaluate.repository_name(url, charm_name)
    assert result.passed == expected
    assert result.checklist_id == 'best-practice-repository-naming'


def test_python_requires_version(tmp_path):
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text("""
    [project]
    requires-python = ">=3.10"
    """)
    result = evaluate.python_requires_version(tmp_path)
    assert result.passed is True
    assert result.checklist_id == 'best-practice-requires-python'


def test_missing_python_requires_version(tmp_path):
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text("""
    [project]
    name = "foo"
    """)
    result = evaluate.python_requires_version(tmp_path)
    assert result.passed is False
    assert result.checklist_id == 'best-practice-requires-python'


@pytest.mark.parametrize(
    'content',
    [b'[project\nrequires-python = ">=3.10"\n', b'[project]\nname = "\xff"\n'],
    ids=['invalid-toml', 'invalid-utf-8'],
)
def test_unparseable_pyproject_fails_python_requires_version(tmp_path, content):
    (tmp_path / 'pyproject.toml').write_bytes(content)
    result = evaluate.python_requires_version(tmp_path)
    assert result.passed is False
    assert result.context['error'].startswith('failed to parse pyproject.toml: ')


@pytest.mark.parametrize('lock_file', ['uv.lock', 'poetry.lock'])
def test_repo_has_lock_file(tmp_path, lock_file):
    (tmp_path / 'pyproject.toml').write_text("[project]\nname = 'foo'\n")
    (tmp_path / lock_file).write_text('lock')
    result = evaluate.repo_has_lock_file(tmp_path)
    assert result.passed is True
    assert result.checklist_id == 'best-practice-commit-lock-file'

    tmp2 = tmp_path / 'no_repo'
    tmp2.mkdir()
    (tmp2 / 'pyproject.toml').write_text("[project]\nname = 'foo'\n")
    result = evaluate.repo_has_lock_file(tmp2)
    assert result.passed is False
    assert result.checklist_id == 'best-practice-commit-lock-file'


@pytest.mark.parametrize('lock_file', ['uv.lock', 'poetry.lock'])
def test_repo_has_lock_file_missing_pyproject(tmp_path, lock_file):
    """A lock file with no pyproject.toml must not tick the item."""
    (tmp_path / lock_file).write_text('lock')
    result = evaluate.repo_has_lock_file(tmp_path)
    assert result.passed is False
    assert result.checklist_id == 'best-practice-commit-lock-file'


def test_charm_has_icon(tmp_path):
    icon = tmp_path / 'icon.svg'
    icon.write_text('<svg width="100" height="100"></svg>')
    result = evaluate.charm_has_icon(tmp_path)
    assert result.passed is True
    assert result.checklist_id == 'charm-has-icon'
    assert result.optional is True

    icon.write_text('<svg viewBox="0 0 100 100"></svg>')
    result = evaluate.charm_has_icon(tmp_path)
    assert result.passed is True

    icon.write_text('<svg width="99" height="99"></svg>')
    result = evaluate.charm_has_icon(tmp_path)
    assert result.passed is False
    assert result.optional is True


def test_charm_has_icon_missing_is_optional(tmp_path):
    """A missing icon is a recommendation, not a hard requirement."""
    result = evaluate.charm_has_icon(tmp_path)
    assert result.passed is False
    assert result.optional is True


@pytest.mark.parametrize(
    'svg',
    [
        '<svg width="200mm" height="200mm"></svg>',
        '<svg width="100%" height="100%"></svg>',
        '<svg viewBox="0 0 wide tall"></svg>',
        '<svg viewBox="0 0"></svg>',
    ],
)
def test_charm_has_icon_unsupported_size(tmp_path, svg):
    """Non-pixel or malformed sizes fail the check rather than crashing."""
    (tmp_path / 'icon.svg').write_text(svg)
    result = evaluate.charm_has_icon(tmp_path)
    assert result.passed is False
    assert 'error' in result.context


def test_charm_has_icon_px_units_and_comma_viewbox(tmp_path):
    icon = tmp_path / 'icon.svg'
    icon.write_text('<svg width="100px" height="100px"></svg>')
    assert evaluate.charm_has_icon(tmp_path).passed is True
    icon.write_text('<svg viewBox="0,0,100,100"></svg>')
    assert evaluate.charm_has_icon(tmp_path).passed is True


@pytest.mark.parametrize(
    'parts,expected_checked',
    [
        # No parts declared: charmcraft defaults to the `charm` plugin.
        ('', True),
        # The `charm` plugin bundles icon.svg automatically.
        ('parts:\n  charm:\n    plugin: charm\n', True),
        # Plugin inferred from the `charm` part name.
        ('parts:\n  charm:\n    source: .\n', True),
        # A non-charm plugin that explicitly stages the icon.
        (
            'parts:\n  files:\n    plugin: dump\n    source: .\n    stage:\n      - icon.svg\n',
            True,
        ),
        # Leading ./ and glob entries also count as staging the icon.
        ('parts:\n  files:\n    plugin: dump\n    stage:\n      - ./icon.svg\n', True),
        ('parts:\n  files:\n    plugin: dump\n    prime:\n      - "*.svg"\n', True),
        # `organize` that renames a file to `icon.svg` at the root.
        (
            'parts:\n  files:\n    plugin: dump\n    source: .\n'
            '    organize:\n      assets/logo.svg: icon.svg\n',
            True,
        ),
        # `organize` that places the icon at the root via a leading ./ prefix.
        (
            'parts:\n  files:\n    plugin: dump\n    source: .\n'
            '    organize:\n      assets/logo.svg: ./icon.svg\n',
            True,
        ),
        # A non-charm plugin that does not stage the icon: it won't be packed.
        (
            'parts:\n  files:\n    plugin: dump\n    source: .\n    stage:\n      - foo.txt\n',
            False,
        ),
        ('parts:\n  app:\n    plugin: python\n    source: .\n', False),
        # `organize` that places icon.svg in a subdirectory: the listing won't pick it up.
        (
            'parts:\n  files:\n    plugin: dump\n    source: .\n'
            '    organize:\n      logo.svg: assets/icon.svg\n',
            False,
        ),
        # `organize` that doesn't touch icon.svg at all.
        (
            'parts:\n  files:\n    plugin: dump\n    source: .\n'
            '    organize:\n      foo.txt: bar.txt\n',
            False,
        ),
    ],
)
def test_charm_has_icon_included_in_build(tmp_path, parts, expected_checked):
    (tmp_path / 'icon.svg').write_text('<svg width="100" height="100"></svg>')
    (tmp_path / 'charmcraft.yaml').write_text(f'name: test-charm\n{parts}')
    result = evaluate.charm_has_icon(tmp_path)
    if expected_checked:
        assert result.description.startswith('* [x]')
    else:
        assert result.description.startswith('* [ ]')


@pytest.mark.parametrize(
    'yaml_content,link_ok,expected_checked',
    [
        # Success: all fields present, links ok.
        (
            """
name: foo
title: Foo Charm
summary: A short summary.
description: Custom description.
links:
    documentation: https://docs.example.com
    issues: https://issues.example.com
    source: https://source.example.com
    website: https://website.example.com
    contact: contact@example.com
""",
            True,
            True,
        ),
        # Failure: missing required field 'title'.
        (
            """
name: foo
summary: A short summary.
description: Custom description.
links:
    documentation: https://docs.example.com
    issues: https://issues.example.com
    source: https://source.example.com
    website: https://website.example.com
    contact: contact@example.com
""",
            True,
            False,
        ),
        # Failure: default value for 'title'.
        (
            """
name: foo
title: Charm Template
summary: A short summary.
description: Custom description.
links:
    documentation: https://docs.example.com
    issues: https://issues.example.com
    source: https://source.example.com
    website: https://website.example.com
    contact: contact@example.com
""",
            True,
            False,
        ),
        # Failure: broken link (mock returns not ok).
        (
            """
name: foo
title: Foo Charm
summary: A short summary.
description: Custom description.
links:
    documentation: https://docs.example.com
    issues: https://issues.example.com
    source: https://source.example.com
    website: https://website.example.com
    contact: contact@example.com
""",
            False,
            False,
        ),
    ],
)
@mock.patch('charmhub_listing_review.evaluate._url_ok')
def test_metadata_links_parametrized(
    mock_url_ok, tmp_path, yaml_content, link_ok, expected_checked
):
    charmcraft_yaml = tmp_path / 'charmcraft.yaml'
    charmcraft_yaml.write_text(yaml_content)
    mock_url_ok.return_value = link_ok
    result = evaluate.metadata_links(tmp_path)
    assert result.passed == expected_checked


def test_check_action_names_monorepo(tmp_path):
    """Checks work when charm files are in a subdirectory (monorepo)."""
    charm_dir = tmp_path / 'charms' / 'my-charm'
    charm_dir.mkdir(parents=True)
    charmcraft_yaml = charm_dir / 'charmcraft.yaml'
    charmcraft_yaml.write_text("""
name: my-charm
actions:
    valid-action: {}
""")
    result = evaluate.action_names(charm_dir)
    assert result.passed is True


def test_python_requires_version_monorepo(tmp_path):
    """pyproject.toml is found in a charm subdirectory."""
    charm_dir = tmp_path / 'charms' / 'my-charm'
    charm_dir.mkdir(parents=True)
    pyproject = charm_dir / 'pyproject.toml'
    pyproject.write_text("""
[project]
requires-python = ">=3.10"
""")
    result = evaluate.python_requires_version(charm_dir)
    assert result.passed is True


def test_charm_has_icon_monorepo(tmp_path):
    """icon.svg is found in a charm subdirectory."""
    charm_dir = tmp_path / 'charms' / 'my-charm'
    charm_dir.mkdir(parents=True)
    icon = charm_dir / 'icon.svg'
    icon.write_text('<svg width="100" height="100"></svg>')
    result = evaluate.charm_has_icon(charm_dir)
    assert result.passed is True


@pytest.mark.parametrize(
    'yaml_content,expected_checked',
    [
        # Success: all relations have 'optional'.
        (
            """
name: foo
requires:
    database:
        interface: mysql
        optional: true
provides:
    cache:
        interface: redis
        optional: false
""",
            True,
        ),
        # Failure: missing 'optional' in requires.
        (
            """
name: foo
requires:
    database:
        interface: mysql
provides:
    cache:
        interface: redis
        optional: false
""",
            False,
        ),
        # Failure: missing 'optional' in provides.
        (
            """
name: foo
requires:
    database:
        interface: mysql
        optional: true
provides:
    cache:
        interface: redis
""",
            False,
        ),
        # Success: no relations defined.
        (
            """
name: foo
""",
            True,
        ),
    ],
)
def test_relations_includes_optional(tmp_path, yaml_content, expected_checked):
    charmcraft_yaml = tmp_path / 'charmcraft.yaml'
    charmcraft_yaml.write_text(yaml_content)
    result = evaluate.relations_includes_optional(tmp_path)
    assert result.passed == expected_checked
    # Awaiting the canonical/charmcraft `:name:` PR before this maps to an ID.
    assert result.checklist_id is None


def test_charmcraft_tooling_runs_the_commands_in_the_charm(tmp_path):
    """The profile commands run in the charm's directory, not the cwd.

    Without an explicit cwd the tooling commands ran wherever the reviewer
    happened to be, so a well-formed charm failed the check for reasons that
    had nothing to do with the charm.
    """
    (tmp_path / 'tox.ini').write_text(
        '[testenv:format]\ncommands = true\n'
        '[testenv:lint]\ncommands = true\n'
        '[testenv:unit]\ncommands = true\n'
        '[testenv:integration]\ncommands = true\n'
    )
    with mock.patch('subprocess.check_output') as check_output:
        result = evaluate.charmcraft_tooling(tmp_path)
    assert result.passed
    assert check_output.call_args_list
    for call in check_output.call_args_list:
        assert call.kwargs['cwd'] == tmp_path


def test_charm_lib_docs_without_library_files(tmp_path):
    """A `lib/charms/<name>/` with no library modules isn't a Charmhub library."""
    (tmp_path / 'charmcraft.yaml').write_text('name: my-charm\n')
    (tmp_path / 'lib' / 'charms' / 'my-charm' / 'v0').mkdir(parents=True)
    result = evaluate.charm_lib_docs(tmp_path)
    assert result.passed is None
    assert result.description == ''


def test_charm_lib_docs_with_library(tmp_path):
    (tmp_path / 'charmcraft.yaml').write_text('name: my-charm\n')
    lib_dir = tmp_path / 'lib' / 'charms' / 'my-charm' / 'v0'
    lib_dir.mkdir(parents=True)
    (lib_dir / 'my_lib.py').write_text('"""A library."""\n')
    result = evaluate.charm_lib_docs(tmp_path)
    assert result.passed is None
    assert 'the purpose of the library' in result.description
    assert result.context == {'charm_name': 'my-charm'}
