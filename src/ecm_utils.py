#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Klarälvdalens Datakonsult AB, a KDAB Group company <info@kdab.com>
# SPDX-License-Identifier: MIT

# Syncs a project's vendored copy of KDE's extra-cmake-modules (usually cmake/ECM) with an ECM release.
# Only the files the project already vendors are updated, plus any upstream module they start depending on.
#
# Examples:
# $ ecm_utils.py --repo-path ../GammaRay
# Prints the state of each vendored file compared to the latest ECM release
#
# $ ecm_utils.py --repo-path ../GammaRay --sync --tag v6.33.0
# Copies the files from ECM v6.33.0 into ../GammaRay/cmake/ECM, without committing

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

ECM_REPO = "https://invent.kde.org/frameworks/extra-cmake-modules.git"
DEFAULT_ECM_PATH = "cmake/ECM"
VENDORED_DIRS = ("modules", "find-modules")

# Where to look upstream for a vendored file whose own path doesn't exist there.
FALLBACK_DIRS = ("modules", "find-modules", "LICENSES")

CURRENT = "current"
OUTDATED = "outdated"
MODIFIED = "modified"
NOT_UPSTREAM = "not upstream"
SKIPPED = "skipped"

_INCLUDE_RE = re.compile(
    r'^\s*include\s*\(\s*([A-Za-z0-9_]+)\s*[)\s]', re.MULTILINE)
_LIST_DIR_RE = re.compile(
    r'\$\{CMAKE_CURRENT_LIST_DIR\}/(?:\.\./)?(?:modules/|find-modules/)?([A-Za-z0-9_.-]+)')
CMAKE_VERSION_RE = re.compile(
    r'(?:cmake_policy|cmake_minimum_required)\s*\(\s*VERSION\s+(\d+(?:\.\d+)*)', re.IGNORECASE)


def _git(clone_dir, *args, check=True):
    result = subprocess.run(['git', '-C', clone_dir, *args],
                            capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip() if result.returncode == 0 else None


def version_tuple(version):
    return tuple(int(x) for x in version.lstrip('v').split('.'))


def clone_ecm(dest_dir):
    '''
    Full clone: the whole history is a few MB and is needed to recognise older releases of a file.
    '''
    result = subprocess.run(['git', 'clone', '-q', '--bare', ECM_REPO, dest_dir],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(
            f"Could not clone {ECM_REPO}: {result.stderr.strip()}")
    return dest_dir


def releases(tags):
    return [t for t in tags if re.fullmatch(r'v\d+\.\d+\.\d+', t)]


def latest_release_tag(clone_dir):
    found = releases(_git(clone_dir, 'tag', '--list', 'v*').split())
    if not found:
        raise RuntimeError("No ECM release tags found")
    return max(found, key=version_tuple)


def is_tag(clone_dir, tag):
    return bool(_git(clone_dir, 'rev-parse', '--verify', '--quiet', f"refs/tags/{tag}", check=False))


def vendored_files(ecm_dir):
    '''
    Returns the files vendored under ecm_dir, relative to it, for example 'modules/ECMQueryQt.cmake'
    '''
    result = []
    for sub in VENDORED_DIRS:
        sub_dir = os.path.join(ecm_dir, sub)
        if not os.path.isdir(sub_dir):
            continue
        for name in sorted(os.listdir(sub_dir)):
            if os.path.isfile(os.path.join(sub_dir, name)):
                result.append(f"{sub}/{name}")
    return result


def _blob_at(clone_dir, tag, path):
    return _git(clone_dir, 'rev-parse', '--verify', '--quiet', f"{tag}:{path}", check=False)


def upstream_path(clone_dir, tag, rel_path):
    '''
    Returns where rel_path lives in ECM at tag, or None if it isn't there
    '''
    if _blob_at(clone_dir, tag, rel_path):
        return rel_path
    name = os.path.basename(rel_path)
    for sub in FALLBACK_DIRS:
        candidate = f"{sub}/{name}"
        if _blob_at(clone_dir, tag, candidate):
            return candidate
    return None


def _first_release_with_blob(clone_dir, blob):
    commits = _git(clone_dir, 'log', '--all', '--format=%H',
                   f"--find-object={blob}", check=False)
    if not commits:
        return None
    oldest = commits.split()[-1]
    found = releases(_git(clone_dir, 'tag', '--contains', oldest).split())
    return min(found, key=version_tuple) if found else 'an unreleased commit'


def file_states(repo_path, clone_dir, tag, ecm_path=DEFAULT_ECM_PATH, skip=()):
    '''
    Returns one dict per vendored file: path, upstream_path, state and, for outdated files, since:
    the first upstream release that contained the vendored content.
    '''
    ecm_dir = os.path.join(repo_path, ecm_path)
    result = []
    for rel in vendored_files(ecm_dir):
        entry = {'path': rel, 'upstream_path': None,
                 'state': None, 'since': None}
        result.append(entry)
        if rel in skip:
            entry['state'] = SKIPPED
            continue

        up = upstream_path(clone_dir, tag, rel)
        entry['upstream_path'] = up
        if not up:
            entry['state'] = NOT_UPSTREAM
            continue

        local_blob = _git(repo_path, 'hash-object',
                          os.path.join(ecm_path, rel))
        if local_blob == _blob_at(clone_dir, tag, up):
            entry['state'] = CURRENT
            continue

        since = _first_release_with_blob(clone_dir, local_blob)
        if since:
            entry['state'] = OUTDATED
            entry['since'] = since
        else:
            entry['state'] = MODIFIED
    return result


def referenced_modules(content):
    names = set(_INCLUDE_RE.findall(content))
    names.update(n[:-len('.cmake')] if n.endswith('.cmake')
                 else n for n in _LIST_DIR_RE.findall(content))
    return names


def missing_dependencies(clone_dir, tag, upstream_paths, vendored):
    '''
    Upstream files that upstream_paths at tag reference but that aren't among vendored, the files present
    in the vendored directory. Followed transitively.
    Returns paths relative to the ECM root, for example 'modules/QtVersionOption.cmake'
    '''
    have = {os.path.basename(p) for p in vendored}
    upstream_files = _git(clone_dir, 'ls-tree', '-r',
                          '--name-only', tag, '--', *VENDORED_DIRS).split('\n')
    by_name = {}
    for path in upstream_files:
        name = os.path.basename(path)
        by_name.setdefault(name, path)
        if name.endswith('.cmake'):
            by_name.setdefault(name[:-len('.cmake')], path)

    missing = []
    queue = list(upstream_paths)
    while queue:
        path = queue.pop()
        content = _git(clone_dir, 'show', f"{tag}:{path}", check=False)
        if content is None:
            continue
        for ref in referenced_modules(content):
            dep = by_name.get(ref)
            if not dep or os.path.basename(dep) in have:
                continue
            have.add(os.path.basename(dep))
            missing.append(dep)
            queue.append(dep)
    return sorted(missing)


def project_cmake_minimum(repo_path):
    try:
        with open(os.path.join(repo_path, 'CMakeLists.txt'), encoding='UTF-8') as f:
            match = re.search(
                r'cmake_minimum_required\s*\(\s*VERSION\s+(\d+(?:\.\d+)*)', f.read(), re.IGNORECASE)
    except FileNotFoundError:
        return None
    return match.group(1) if match else None


def files_needing_newer_cmake(clone_dir, tag, upstream_paths, minimum):
    '''
    Returns (path, version) for upstream files whose cmake_policy/cmake_minimum_required exceed minimum
    '''
    result = []
    for path in upstream_paths:
        content = _git(clone_dir, 'show', f"{tag}:{path}", check=False) or ''
        for version in CMAKE_VERSION_RE.findall(content):
            if version_tuple(version) > version_tuple(minimum):
                result.append((path, version))
                break
    return result


def print_states(states, tag):
    for entry in states:
        path, state = entry['path'], entry['state']
        if state == CURRENT:
            print(f"::notice::{path} is up to date with ECM {tag}")
        elif state == OUTDATED:
            print(
                f"::warning::{path} is from ECM {entry['since']}, can be bumped to {tag}")
        elif state == MODIFIED:
            print(
                f"::error::{path} matches no upstream ECM version, it has local changes")
        elif state == NOT_UPSTREAM:
            print(
                f"::error::{path} does not exist in ECM {tag}. Remove it or list it in ecm_skip")
        elif state == SKIPPED:
            print(f"::notice::{path} skipped, as configured in ecm_skip")


def _cmake_minimum_suffices(repo_path, clone_dir, tag, upstream_paths):
    minimum = project_cmake_minimum(repo_path)
    if not minimum:
        return True
    too_new = files_needing_newer_cmake(
        clone_dir, tag, upstream_paths, minimum)
    for path, version in too_new:
        print(
            f"::error::ECM {tag} {path} requires CMake {version}, the project requires only {minimum}")
    return not too_new


def _write_upstream_files(clone_dir, tag, ecm_dir, to_copy):
    for rel, up in to_copy.items():
        dest = os.path.join(ecm_dir, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        content = subprocess.run(['git', '-C', clone_dir, 'cat-file', 'blob', f"{tag}:{up}"],
                                 capture_output=True, check=True).stdout
        with open(dest, 'wb') as f:
            f.write(content)


def sync(repo_path, clone_dir, tag, ecm_path=DEFAULT_ECM_PATH, skip=()):
    '''
    Copies the vendored files from ECM at tag into repo_path/ecm_path.
    Refuses, changing nothing, if a file has local changes or doesn't exist upstream: the copy would lose them.
    Returns (changed, added) lists of paths relative to ecm_path, or None on refusal.
    '''
    if not is_tag(clone_dir, tag):
        print(f"::error::{tag} is not an ECM tag")
        return None

    states = file_states(repo_path, clone_dir, tag, ecm_path, skip)
    blockers = [s for s in states if s['state'] in (MODIFIED, NOT_UPSTREAM)]
    if blockers:
        print_states(blockers, tag)
        return None

    to_copy = {s['path']: s['upstream_path']
               for s in states if s['state'] == OUTDATED}
    added = missing_dependencies(
        clone_dir, tag, [s['upstream_path'] for s in states if s['upstream_path']], [s['path'] for s in states])
    for dep in added:
        to_copy[dep] = dep

    if not _cmake_minimum_suffices(repo_path, clone_dir, tag, list(to_copy.values())):
        return None

    _write_upstream_files(clone_dir, tag, os.path.join(
        repo_path, ecm_path), to_copy)
    return [p for p in to_copy if p not in added], added


def describe_sync(states, added, tag, ecm_path=DEFAULT_ECM_PATH):
    '''
    Markdown summary of a sync, for a pull request: states as file_states() returned them before the sync,
    added as sync() returned it.
    '''
    lines = [f"Updates the modules vendored in `{ecm_path}` to ECM "
             f"[{tag}]({ECM_REPO.removesuffix('.git')}/-/tree/{tag}):", ""]
    lines += [f"- `{s['path']}`, from {s['since']}" for s in states if s['state'] == OUTDATED]
    lines += [f"- `{path}`, added: a vendored module now includes it" for path in added]
    skipped = [s['path'] for s in states if s['state'] == SKIPPED]
    if skipped:
        lines += ["", "Left alone, as configured in `ecm_skip`: " +
                  ", ".join(f"`{p}`" for p in skipped)]
    return "\n".join(lines)


def with_ecm_clone(callback):
    temp_dir = tempfile.mkdtemp(prefix='ecm-')
    try:
        return callback(clone_ecm(os.path.join(temp_dir, 'ecm.git')))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(
        description="Compare or sync a vendored copy of extra-cmake-modules")
    parser.add_argument('--repo-path', required=True,
                        help="Path to the project's repository")
    parser.add_argument('--ecm-path', default=DEFAULT_ECM_PATH,
                        help=f"Vendored ECM directory, relative to the repository. Default: {DEFAULT_ECM_PATH}")
    parser.add_argument(
        '--tag', help="ECM tag to compare to or sync from. Default: latest release")
    parser.add_argument('--skip', action='append', default=[],
                        help="Vendored file to leave alone, relative to the ECM directory, e.g. find-modules/FindXKB.cmake")
    parser.add_argument('--sync', action='store_true',
                        help="Copy the files from ECM instead of only comparing")
    parser.add_argument(
        '--ecm-clone', help="Use this existing ECM clone instead of cloning")
    args = parser.parse_args()

    def run(clone_dir):
        tag = args.tag or latest_release_tag(clone_dir)
        if args.sync:
            result = sync(args.repo_path, clone_dir,
                          tag, args.ecm_path, args.skip)
            if result is None:
                return 1
            changed, added = result
            for path in changed:
                print(f"Updated {path} to ECM {tag}")
            for path in added:
                print(
                    f"Added {path} from ECM {tag}, a vendored module needs it")
            return 0

        states = file_states(args.repo_path, clone_dir,
                             tag, args.ecm_path, args.skip)
        print_states(states, tag)
        return 1 if any(s['state'] in (MODIFIED, NOT_UPSTREAM) for s in states) else 0

    if args.ecm_clone:
        return run(args.ecm_clone)
    return with_ecm_clone(run)


if __name__ == '__main__':
    sys.exit(main())
