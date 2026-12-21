#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2024 Klarälvdalens Datakonsult AB, a KDAB Group company <info@kdab.com>
# SPDX-License-Identifier: MIT

# Scripts related to GitHub

# Examples:
# $ gh_utils.py --get-latest-release=KDAB/KDDockWidgets
# v2.1.0
#
# $ gh_utils.py --test-tarball KDSoap --version 2.2.0 --sha1 <sha1>
# Creates a tarball with submodules for KDSoap 2.2.0 without creating a release

import json
import argparse
import re
import shlex
import sys
import tarfile
import uuid
from utils import get_projects, repo_exists, run_command, run_command_with_output, run_command_silent, tag_for_version, get_project, get_submodule_builtin_dependencies
import utils
import ecm_utils
from version_utils import is_numeric, previous_version, get_current_version_in_cmake
from changelog_utils import get_changelog


def get_latest_release_tag_in_github(repo, repo_path, main_branch, via_tag=False):
    """
    Returns the tag of latest release
    repo is for example 'KDAB/KDReports'. If None, then gh will be run inside the repo at cwd.
    If via_tag is true, we'll try git locally, instead of gh release, which doesn't require local repo.
    """

    if via_tag:
        cmd = f"git -C {repo_path} describe --tags --abbrev=0 origin/{main_branch}"
        return run_command_with_output(cmd).strip()

    # Via gh release:
    try:
        repo_arg = f"--repo {repo}" if repo else ""

        cmd = f"gh release list {repo_arg} --limit 1"
        lines = run_command_with_output(cmd, repo_path).split('\n')
        if not lines or lines == ['']:
            return None

        # print(f"lines={lines}, cmd={cmd}, cwd={cwd}")

        # example:
        # TITLE            TYPE    TAG NAME         PUBLISHED
        # KDReports 2.3.0  Latest  kdreports-2.3.0  about 2 months ago
        version = lines[0].split('\t')
        if len(version) < 3:
            print(f"get_latest_release_tag_in_github: could not parse {lines}")
            return None
        version = version[2]
    except Exception as e:
        print(f"Failed to get latest release: {e}")
        return None
    return version


def extract_version_from_tag(tag):
    match = re.search(r'\d+(?:\.\d+)*', tag)
    return match.group(0) if match else None


def get_latest_version_in_github(repo, repo_path, main_branch, via_tag=False):
    return extract_version_from_tag(get_latest_release_tag_in_github(repo, repo_path, main_branch, via_tag))


def tag_exists(repo, tag):
    return run_command_silent(f"gh api repos/KDAB/{repo}/git/refs/tags/{tag}")


def sha1_for_tag(repo_path, tag):
    """
    uses gh to create a tag
    """
    output = run_command_with_output(
        f"git -C {repo_path} rev-parse {tag}^{{commit}}")
    return output.strip()


def create_tag(proj_name, tag, sha1):
    cmd = f"gh api -X POST /repos/KDAB/{proj_name}/git/refs -f ref=refs/tags/{tag} -f sha={sha1}"
    return run_command(cmd)


def create_tag_via_git(proj_name, version, sha, repo_path):
    """
    uses git to create a sha
    """
    tag = tag_for_version(proj_name, version)
    if tag_exists(proj_name, tag):
        existing_tagged_sha1 = sha1_for_tag(repo_path, tag)
        if sha != existing_tagged_sha1:
            print(
                f"Tag {tag} already exists but points to different sha {sha} != {existing_tagged_sha1}!")
            return False
    else:
        cmd = f"git -C {repo_path} tag -a {tag} {sha} -m \"{proj_name} {tag}\""
        if not run_command(cmd):
            print(f"Failed to create tag {tag}")
            return False

    if not run_command(f"git -C {repo_path} push origin {tag}"):
        print(f"Failed to push tag {tag}")
        return False
    return True


def sha1_for_tag_remote(repo, tag):
    output = run_command_with_output(
        f"gh api repos/KDAB/{repo}/commits/{tag} --jq .sha")
    return output.strip()


def download_tarball(repo, tag, version):
    return run_command_silent(f"curl -L -o {repo.lower()}-{version}.tar.gz https://github.com/KDAB/{repo}/archive/refs/tags/{tag}.tar.gz")


def tarball_has_integrity(filename):
    return run_command_silent(f"tar tzf {filename}")


def sign_file(filename):
    return run_command(f"gpg --local-user \"KDAB Products\" --armor --detach-sign {filename}")


def can_bump_to(proj_name, version, sha1, check_ci=True):
    """
    Returns True if we can bump to the specified version
    Reasons not to, include:
        - The previous semantic tag doesn't exist
        - Version in CMake doesn't match
        - Changelog entry doesn't exist
        - CI has failures
    """
    if not is_numeric(version):
        print("Do not pass versions with prefixes")
        return False

    prev = previous_version(version)
    proj = get_project(proj_name)
    tag_prefix = proj['tag_prefix']

    new_tag = f"{tag_prefix}{version}"
    prev_tag = f"{tag_prefix}{prev}"
    if prev != '0.0.0' and not tag_exists(proj_name, prev_tag):
        print(f"Error: Can't tag {new_tag} without {prev_tag}")
        return False

    if not get_changelog(proj_name, version, sha1):
        print(f"Error: No changelog found for version {version}")
        return False

    cur_cmake_version = get_current_version_in_cmake(proj_name, sha1)
    if cur_cmake_version != version:
        print(
            f"You need to bump the version in CMakeLists.txt, currently it's at {cur_cmake_version}")
        return False

    if check_ci:
        ci_in_progress, ci_completed, ci_failed = ci_run_status(
            proj_name, sha1)
        if ci_in_progress:
            print("error: CI is still running, please try again later")
            return False

        if ci_failed:
            print(f"error: CI has failed jobs for sha1 {sha1}")
            return False

        if not ci_completed:
            print(f"error: CI doesn't have completed runs for {sha1}")
            return False

    return True


def release_exists(repo, tag):
    return run_command_silent(f"gh release view {tag} --repo KDAB/{repo}")


def create_release(repo, version, sha1, notes, repo_path, should_sign):
    tag = tag_for_version(repo, version)
    if not repo_exists(repo):
        print(f"error: unknown repo {repo}, check releasing.toml")
        return False

    if not can_bump_to(repo, version, sha1):
        print("error: Project not ready to be tagged.")
        return False

    if not create_tag_via_git(repo, version, sha1, repo_path):
        print("error: Could not create tag")
        return False

    if release_exists(repo, tag):
        print(f"error: release {tag} already exists in {repo}")
        return False

    proj = get_project(repo)
    if proj.get('tarball_includes_submodules'):
        if not utils.create_tarball_with_submodules(repo, sha1, version):
            print(
                f"error: failed to create tarball with submodules for {repo}")
            return False
    elif not download_tarball(repo, tag, version):
        print(f"error: failed to download tarball from repo {repo}")
        return False

    tarball = f"{repo}-{version}.tar.gz".lower()
    if not tarball_has_integrity(tarball):
        print(f"error: Tarball {tarball} is corrupted")
        return False

    files_to_upload = ""
    if should_sign:
        if not sign_file(tarball):
            print(f"error: Failed to sign {tarball}")
            return False
        files_to_upload = f"{tarball}.asc {tarball}"
    else:
        files_to_upload = f"{tarball}"

    cmd = f"gh release create {tag} " \
        f"--repo KDAB/{repo} " \
        f'--title "Release {tag}" ' \
        f'--notes {shlex.quote(notes)} ' + files_to_upload

    if not run_command(cmd):
        print("error: Could not create release")
        return False

    return True


def download_sign_and_verify(filename, download_cmd):
    """
    Downloads a file, signs it, and returns True on success.
    download_cmd is the shell command to download the file.
    """
    if not run_command(download_cmd):
        print(f"error: failed to download {filename}")
        return False

    if not sign_file(filename):
        print(f"error: Failed to sign {filename}")
        return False

    return True


def download_and_verify(filename, download_cmd):
    """
    Downloads a file and verifies its .asc signature. Returns True on success.
    The .asc file must already be present locally.
    """
    if not run_command(download_cmd):
        print(f"error: failed to download {filename}")
        return False

    print(f"Verifying {filename} with signature {filename}.asc")
    if not run_command(f"gpg --verify {filename}.asc {filename}"):
        print(f"error: GPG signature verification failed for {filename}")
        return False

    print(f"Signature verification successful for {filename}")
    return True


def sign_and_upload(proj_name, version, upload=True):
    """
    Since GH actions can't sign, here's a function that signs and uploads
    To be run locally, example:
        ./src/sign_and_upload.py --repo KDDockWidgets --version 2.2.1
    Pass upload=False (or --no-upload) to only create the .asc file without uploading.

    Signs:
        1. The release tarball (uploaded as a release asset)
        2. The GitHub auto-generated .tar.gz archive
        3. The GitHub auto-generated .zip archive
    """
    tag = tag_for_version(proj_name, version)
    tarball = f"{proj_name}-{version}.tar.gz".lower()
    gh_tarball = f"{tag}.tar.gz"
    gh_zip = f"{tag}.zip"
    gh_archive_base = f"https://github.com/KDAB/{proj_name}/archive/refs/tags/{tag}"

    files = [
        (tarball,
         f"curl -fL -o {tarball} https://github.com/KDAB/{proj_name}/releases/download/{tag}/{tarball}"),
        (gh_tarball, f"curl -L -o {gh_tarball} {gh_archive_base}.tar.gz"),
        (gh_zip, f"curl -L -o {gh_zip} {gh_archive_base}.zip"),
    ]

    for filename, download_cmd in files:
        if not download_sign_and_verify(filename, download_cmd):
            return False

    if not upload:
        asc_list = ', '.join(f"{f}.asc" for f, _ in files)
        print(f"Signatures written to {asc_list} (skipping upload)")
        return True

    asc_files = ' '.join(f"{f}.asc" for f, _ in files)
    if not run_command(f"gh release upload -R KDAB/{proj_name} {tag} {asc_files} --clobber"):
        print("error: Could not upload signatures")
        return False

    return True


def verify_signature(proj_name, version):
    """
    Verifies the GPG signatures of a released tarball and the GitHub auto-generated archives.
    Downloads the tarball, zip, and their .asc signatures from the GitHub release, then
    runs gpg --verify to confirm the signatures are valid.
    For projects with has_version_txt, also checks version.txt inside the tarball.
    To be run locally, example:
        ./src/sign_and_upload.py --repo KDDockWidgets --version 2.2.1 --verify
    """
    tag = tag_for_version(proj_name, version)
    proj = get_project(proj_name)

    tarball = f"{proj_name}-{version}.tar.gz".lower()
    gh_tarball = f"{tag}.tar.gz"
    gh_zip = f"{tag}.zip"
    gh_archive_base = f"https://github.com/KDAB/{proj_name}/archive/refs/tags/{tag}"

    # Download release assets (tarballs and .asc signatures)
    if not run_command(f"gh release download {tag} --repo KDAB/{proj_name} --pattern '*.tar.gz' --clobber"):
        print(f"error: failed to download tarball for {proj_name} {tag}")
        return False

    if not run_command(f"gh release download {tag} --repo KDAB/{proj_name} --pattern '*.asc' --clobber"):
        print(
            f"error: failed to download .asc signatures for {proj_name} {tag}")
        return False

    # Verify the release tarball
    print(f"Verifying {tarball} with signature {tarball}.asc")
    if not run_command(f"gpg --verify {tarball}.asc {tarball}"):
        print(f"error: GPG signature verification failed for {tarball}")
        return False
    print(f"Signature verification successful for {tarball}")

    # Verify the GitHub auto-generated archives
    gh_files = [
        (gh_tarball, f"curl -L -o {gh_tarball} {gh_archive_base}.tar.gz"),
        (gh_zip, f"curl -L -o {gh_zip} {gh_archive_base}.zip"),
    ]

    for filename, download_cmd in gh_files:
        if not download_and_verify(filename, download_cmd):
            return False

    if proj.get('has_version_txt'):
        with tarfile.open(tarball, 'r:gz') as tf:
            member = next(
                (m for m in tf.getmembers() if m.name.endswith(
                    '/version.txt') or m.name == 'version.txt'),
                None
            )
            if member is None:
                print(f"error: version.txt not found in {tarball}")
                return False
            content = tf.extractfile(member).read().decode().strip()
            if content != version:
                print(
                    f"error: version.txt contains '{content}' but expected '{version}'")
                return False
        print(f"version.txt matches: {version}")

    return True


def ci_run_status(proj_name, sha1):
    output = run_command_with_output(
        f"gh run list -R KDAB/{proj_name} --commit {sha1} --json status,name")

    try:
        output = json.loads(output)
    except Exception as e:
        print(f"Failed to parse JSON: {output}")
        raise e

    filtered_data = [
        item for item in output if item["name"] != "Create release"]

    in_progress = any(item["status"] ==
                      "in_progress" for item in filtered_data)
    completed = any(item["status"] == "completed" for item in filtered_data)

    failure_states = ["failure", "timed_out", "cancelled"]
    failed = any(item["status"] in failure_states for item in filtered_data)

    if in_progress or completed or failed:
        print(output)

    return in_progress, completed, failed


def get_head_version(repo_path, sha1='HEAD'):
    '''
    Returns the tagged version of a repo located at repo_path.

    Runs git-describe on a git repo, for example:
        git -C ../KDStateMachineEditor/3rdparty/graphviz describe --tags HEAD
        which returns: 11.0.0-546-gb4650ee85
    This won't update/init submodules, be sure to not run on an old checkout.
    '''
    return run_command_with_output(f"git -C {repo_path} describe --abbrev=0 --tags {sha1}").strip()


def checkout_randomly_named_branch(repo_path, prefix, base_branch=None):
    if base_branch and not run_command(f"git -C {repo_path} checkout {base_branch}"):
        return False

    branch = f"{prefix}-{str(uuid.uuid4())}"
    if run_command(f"git -C {repo_path} checkout -B {branch}"):
        return branch
    return None


def get_current_fetchcontent_sha1s(repo_path, proj_name, dep_name=None):
    '''
    Returns the current shas of our fetchcontent dependencies.
    Example:
        shas = gh_utils.get_current_fetchcontent_sha1s(kdutils_dir, 'KDUtils')
     would return: [{'name': 'fmt', 'repo': 'https://github.com/fmtlib/fmt.git', 'sha1': 'e69e5f977d458f2650bb346dadf2ad30c5320281'}, (etc...) ]
    '''

    deps = utils.get_fetchcontent_builtin_dependencies(proj_name)
    if not deps.items():
        return []

    result = []
    for key, dep in deps.items():

        if dep_name and dep_name != key:
            continue

        cmake_filename = repo_path + '/' + dep['fetchcontent_path']
        with open(cmake_filename, 'r', encoding='UTF-8') as file:
            cmake_code = file.read()
            fetch_content = utils.get_fetchcontents_from_code(cmake_code, key)[
                0]
            fetch_content['main_branch'] = dep['main_branch']
            fetch_content['fetchcontent_path'] = dep['fetchcontent_path']
            result.append(fetch_content)
    return result


def get_fetchcontent_versions(repo_path, proj_name, dep_name=None):
    deps = get_current_fetchcontent_sha1s(repo_path, proj_name, dep_name)
    result = []

    for dep in deps:
        def get_versions(dep_repo_path):
            current = get_head_version(dep_repo_path, dep['sha1'])
            latest = None
            latest_sha1 = None
            if current:
                latest = get_latest_release_tag_in_github(
                    None, dep_repo_path, dep['main_branch'], True)
                latest_sha1 = run_command_with_output(
                    f"git -C {dep_repo_path} rev-parse {latest}").strip()

            return (current, latest, latest_sha1)

        current_version = None
        latest_version = None
        latest_version_sha1 = None
        clone_result = utils.clone_repo(dep['repo'], get_versions)
        if clone_result and isinstance(clone_result, tuple):
            current_version, latest_version, latest_version_sha1 = clone_result

        result.append(
            {'name': dep['name'],
             'fetchcontent_path': dep['fetchcontent_path'],
             'current_version': current_version,
             'current_version_sha1': dep['sha1'],
             'latest_version': latest_version,
             'latest_version_sha1': latest_version_sha1
             })

    return result


def get_submodule_versions(master_repo_path, proj_name, submodule_name=None):
    '''
        returns the list of submodule current and latest versions for give project
        example:
            get_submodule_versions('../KDStateMachineEditor', 'KDStateMachineEditor')
            returns: [
                {
                    'name': 'graphviz',
                    'current_version': '11.0.0',
                    'latest_version': '12.2.1'
                }
            ]
        If submodule_name is set, returns only versions for that particular submodule
    '''
    deps = get_submodule_builtin_dependencies(proj_name)
    if not deps.items():
        return []

    result = []
    for key, dep in deps.items():
        if submodule_name and key != submodule_name:
            continue

        repo_path = master_repo_path + '/' + dep['submodule_path']
        submodule_main_branch = dep.get('main_branch', 'main')
        latest_version = get_latest_release_tag_in_github(
            None, repo_path, submodule_main_branch, True)
        current_version = get_head_version(repo_path)

        result.append({
            'submodule_name': key,  # the key in releasing.yml
            'submodule_path': dep['submodule_path'],
            'current_version': current_version,
            'latest_version': latest_version
        })
    return result


def print_submodule_versions(repo_paths):
    '''
    prints the versions of submodules used by all KD* projects
    This won't update/init submodules, be sure to not run on an old checkout.
    '''
    projs = get_projects()
    for proj in projs:
        versions = get_submodule_versions(repo_paths + '/' + proj, proj)
        for version in versions:
            latest_version = version['latest_version']
            current_version = version['current_version']
            submodule_path = version['submodule_path']

            if latest_version == current_version or current_version == 'latest':
                print(
                    f"    {submodule_path}: {current_version}")
            elif latest_version:
                print(
                    f"    {submodule_path}: {current_version} ({latest_version} is available)")
            else:
                print(
                    f"    {submodule_path}: {current_version} -> ????")


def update_dependency(proj_name, dep_name, sha1, repo_path, remote, branch, owner='KDAB'):
    proj = get_project(proj_name)
    if 'dependencies' not in proj:
        print(
            f"Project {proj} does not have any dependencies, check releasing.toml")
        return False

    if not branch:
        branch = proj.get('main_branch', 'main')

    deps = proj['dependencies']
    dep = deps[dep_name]
    if 'submodule_path' in dep:
        return update_submodule(proj_name, dep_name, sha1, repo_path, remote, branch, owner)

    if 'fetchcontent_path' in dep:
        return update_fetchcontent(proj_name, dep_name, sha1, repo_path, remote, branch, owner)

    if 'vendored_ecm_path' in dep:
        return update_vendored_ecm(proj_name, dep_name, sha1, repo_path, remote, branch, owner)

    print("Dependency is neither a submodule, a FetchContent or a vendored ECM, check releasing.toml")
    return False


def update_fetchcontent(proj_name, dep_name, sha1, repo_path, remote, branch, owner='KDAB'):
    '''
    Like update_submodule() but bumps a FetchContent dependency.
    '''

    tmp_branch = checkout_randomly_named_branch(repo_path, "gh-actions")
    if not tmp_branch:
        return False

    versions = get_fetchcontent_versions(repo_path, proj_name, dep_name)
    versions = versions[0]
    tag_name = sha1  # gets replaced by a name if we have it
    current_sha1 = versions['current_version_sha1']

    if not sha1:
        if versions['current_version'] == versions['latest_version'] or versions['current_version'] == 'latest':
            # already latest
            return True

        sha1 = versions['latest_version_sha1']
        tag_name = versions['latest_version']

    cmake_filename = repo_path + '/' + versions['fetchcontent_path']
    if not utils.set_fetchcontent_sha1(cmake_filename, current_sha1, sha1, tag_name):
        print(f'Error while editing {cmake_filename}')
        return False

    if not run_command(f"git -C {repo_path} add {cmake_filename}"):
        return False

    commit_msg = f"\"Bump {dep_name} from {versions['current_version']} to {tag_name}\""

    if not commit_and_push_pr(commit_msg, f"{owner}/{proj_name}", repo_path, remote, branch, tmp_branch):
        return False

    return True


def update_submodule(proj_name, submodule_name, sha1, repo_path, remote, branch, owner='KDAB'):
    proj = get_project(proj_name)

    deps = proj['dependencies']

    submodule = deps[submodule_name]
    submodule_path = repo_path + '/' + submodule['submodule_path']
    versions = get_submodule_versions(repo_path, proj_name, submodule_name)
    if len(versions) != 1:
        print("Could not get submodule versions")
        return False

    versions = versions[0]

    if not sha1:
        if versions['current_version'] == versions['latest_version'] or versions['current_version'] == 'latest':
            print(f"Already at latest version {versions['latest_version']}")
            return True

        sha1 = versions['latest_version']

    tmp_branch = checkout_randomly_named_branch(repo_path, "gh-actions")
    if not tmp_branch:
        return False

    if not run_command(f"git -C {submodule_path} checkout {sha1}"):
        return False

    if not run_command(f"git -C {repo_path} add {submodule['submodule_path']}"):
        return False

    commit_msg = f"\"Bump {submodule_name} from {versions['current_version']} to {sha1}\""
    if not commit_and_push_pr(commit_msg, f"{owner}/{proj_name}", repo_path, remote, branch, tmp_branch):
        return False

    return True


def update_vendored_ecm(proj_name, dep_name, tag, repo_path, remote, branch, owner='KDAB'):
    '''
    Like update_submodule() but syncs the files of a vendored extra-cmake-modules with an ECM release.
    tag defaults to the latest release.
    '''
    dep = get_project(proj_name)['dependencies'][dep_name]

    def sync(clone_dir):
        new_tag = tag or ecm_utils.latest_release_tag(clone_dir)
        sync_args = (repo_path, clone_dir, new_tag,
                     dep['vendored_ecm_path'], dep.get('ecm_skip', []))
        states = ecm_utils.file_states(
            *sync_args) if ecm_utils.is_tag(clone_dir, new_tag) else []
        result = ecm_utils.sync(*sync_args)
        if result is None:
            return None
        changed, added = result
        body = ecm_utils.describe_sync(
            states, added, new_tag, dep['vendored_ecm_path'])
        return new_tag, bool(changed or added), body

    synced = ecm_utils.with_ecm_clone(sync)
    if not synced:
        return False

    new_tag, changed, body = synced
    if not changed:
        print(f"Already at {dep_name} {new_tag}")
        return True

    tmp_branch = checkout_randomly_named_branch(repo_path, "gh-actions")
    if not tmp_branch:
        return False

    if not run_command(f"git -C {repo_path} add {dep['vendored_ecm_path']}"):
        return False

    commit_msg = f"\"Update {dep_name} modules to {new_tag}\""
    return commit_and_push_pr(commit_msg, f"{owner}/{proj_name}", repo_path, remote, branch, tmp_branch,
                              f"{body}\n\nAutomatically created via GH action.")


def commit_and_push_pr(commit_msg, gh_repo, repo_path, remote, branch, tmp_branch,
                       body="Automatically created via GH action."):
    if not run_command(f"git -C {repo_path} commit --author \"KDAB GitHub Actions <gh@kdab>\" -m {commit_msg}"):
        return False

    if not run_command(f"git -C {repo_path} push {remote} {tmp_branch}"):
        return False

    if not run_command(f"git -C {repo_path} push --set-upstream {remote} {tmp_branch}"):
        return False

    if not run_command(f"gh pr create -R {gh_repo} --base {branch} -H {tmp_branch} --title {commit_msg} --body {shlex.quote(body)}"):
        return False

    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--get-latest-release', metavar='REPO',
                        help="returns latest release for a repo")
    parser.add_argument('--get-latest-version', metavar='REPO',
                        help="returns latest version for a repo")
    parser.add_argument('--test-tarball', metavar='REPO',
                        help="test create_tarball_with_submodules for a repo (requires --version and --sha1)")
    parser.add_argument('--version', help="version for --test-tarball")
    parser.add_argument('--sha1', help="sha1 for --test-tarball")
    args = parser.parse_args()
    if args.get_latest_release:
        print(get_latest_release_tag_in_github(
            args.get_latest_release, None, None))
    if args.get_latest_version:
        print(get_latest_version_in_github(
            args.get_latest_version, None, None))
    if args.test_tarball:
        if not args.version or not args.sha1:
            print("--test-tarball requires --version and --sha1")
            sys.exit(1)
        tarball_ok = utils.create_tarball_with_submodules(
            args.test_tarball, args.sha1, args.version)
        sys.exit(0 if tarball_ok else 1)

# print_submodule_versions('..')
