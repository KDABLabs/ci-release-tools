#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Klarälvdalens Datakonsult AB, a KDAB Group company <info@kdab.com>
# SPDX-License-Identifier: MIT

import subprocess
import ecm_utils


def test_releases_excludes_prereleases():
    tags = ['v6.33.0', 'v6.33.0-rc1', 'v5.245.0', 'v6.4.0', 'vfoo']
    assert ecm_utils.releases(tags) == ['v6.33.0', 'v5.245.0', 'v6.4.0']
    assert max(ecm_utils.releases(tags),
               key=ecm_utils.version_tuple) == 'v6.33.0'


def test_referenced_modules():
    content = '''
include(${CMAKE_CURRENT_LIST_DIR}/QtVersionOption.cmake)
include(CheckLanguage)
  include( ECMQueryQt )
include(${CMAKE_CURRENT_LIST_DIR}/../modules/ECMFindModuleHelpers.cmake)
configure_file("${CMAKE_CURRENT_LIST_DIR}/ECMVersionHeader.h.in" "${_header}")
'''
    assert ecm_utils.referenced_modules(content) == {
        'QtVersionOption', 'CheckLanguage', 'ECMQueryQt', 'ECMFindModuleHelpers', 'ECMVersionHeader.h.in'}


def test_cmake_version_regex():
    assert ecm_utils.CMAKE_VERSION_RE.findall(
        'cmake_policy(VERSION 3.16)') == ['3.16']
    assert ecm_utils.CMAKE_VERSION_RE.findall(
        'cmake_minimum_required(VERSION 3.16...3.30)') == ['3.16']


def test_skipped_file_is_not_added_back(tmp_path):
    '''
    A file in ecm_skip may carry local changes: syncing must not overwrite it, even when another module needs it.
    '''
    upstream = tmp_path / 'upstream'
    (upstream / 'modules').mkdir(parents=True)
    setup_version = upstream / 'modules' / 'ECMSetupVersion.cmake'
    commit = ['-c', 'user.name=t', '-c',
              'user.email=t@t', 'commit', '-q', '-m', 'release']
    subprocess.run(['git', '-C', str(upstream), 'init', '-q'], check=True)

    setup_version.write_text('old\n')
    (upstream / 'modules' / 'ECMVersionHeader.h.in').write_text('upstream\n')
    for cmd in (['add', '.'], commit, ['tag', 'v5.0.0']):
        subprocess.run(['git', '-C', str(upstream), *cmd], check=True)

    setup_version.write_text(
        'configure_file("${CMAKE_CURRENT_LIST_DIR}/ECMVersionHeader.h.in" x)\n')
    for cmd in (['add', '.'], commit, ['tag', 'v6.0.0']):
        subprocess.run(['git', '-C', str(upstream), *cmd], check=True)

    repo = tmp_path / 'repo'
    (repo / 'cmake' / 'ECM' / 'modules').mkdir(parents=True)
    (repo / 'cmake' / 'ECM' / 'modules' /
     'ECMSetupVersion.cmake').write_text('old\n')
    patched = repo / 'cmake' / 'ECM' / 'modules' / 'ECMVersionHeader.h.in'
    patched.write_text('patched\n')

    result = ecm_utils.sync(str(repo), str(upstream), 'v6.0.0', skip=[
                            'modules/ECMVersionHeader.h.in'])
    assert result == (['modules/ECMSetupVersion.cmake'], [])
    assert patched.read_text() == 'patched\n'


def test_describe_sync():
    states = [
        {'path': 'modules/ECMQueryQt.cmake',
            'state': ecm_utils.OUTDATED, 'since': 'v6.3.0'},
        {'path': 'modules/ECMSetupVersion.cmake',
            'state': ecm_utils.CURRENT, 'since': None},
        {'path': 'modules/ECMVersionHeader.h.in',
            'state': ecm_utils.SKIPPED, 'since': None},
    ]
    body = ecm_utils.describe_sync(
        states, ['modules/QtVersionOption.cmake'], 'v6.33.0')
    assert body.splitlines() == [
        'Updates the modules vendored in `cmake/ECM` to ECM '
        '[v6.33.0](https://invent.kde.org/frameworks/extra-cmake-modules/-/tree/v6.33.0):',
        '',
        '- `modules/ECMQueryQt.cmake`, from v6.3.0',
        '- `modules/QtVersionOption.cmake`, added: a vendored module now includes it',
        '',
        'Left alone, as configured in `ecm_skip`: `modules/ECMVersionHeader.h.in`',
    ]
