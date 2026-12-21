# ci-release-tools

Scripts related to making releases and GitHub actions.

## gh_utils.py

Scripts related to GitHub, for example:

### Get latest releases

```bash
./src/gh_utils.py --get-latest-release=KDAB/KDAlgorithms
```

### Create a release

```bash
./src/create_release.py --repo KDDockWidgets --version 2.2.1 --sha1 3aaccddc00a11a643e0959a24677838993de15ac --repo-path path/to/KDDockWidgets/
```

### Testing Changelog related code

```bash
./src/create_release.py --only-print-changelog --repo KDDockWidgets --version 2.2.1 --sha1 3aaccddc00a11a643e0959a24677838993de15ac --repo-path path/to/KDDockWidgets/
```

### Sign and upload tarball+signature

```bash
python3 src/sign_and_upload.py --repo KDDockWidgets --version 2.2.3
```
### Download and verify tarball signature

```bash
python3 src/sign_and_upload.py --repo KDSoap --version 2.3.0 --verify
```

## Get versions of submodules or FetchContent dependencies

```bash
python3 ci-release-tools/src/update_dependencies.py --print-dependency-versions --proj-name KDStateMachineEditor --repo-path KDStateMachineEditor
```

## Sync a vendored copy of extra-cmake-modules

Compares each file under `cmake/ECM/{modules,find-modules}` with the latest ECM release, and flags local changes:

```bash
python3 src/ecm_utils.py --repo-path ../GammaRay
```

`--sync` copies the release's version of each vendored file, plus any upstream module they now include. It never adds unrelated modules.
It refuses if a file has local changes or isn't in ECM, unless it's passed with `--skip`.

For projects with a `vendored_ecm_path` dependency in `releasing.toml`, `update_dependencies.py` does the same and opens a pull request:

```bash
python3 src/update_dependencies.py --update-dependency ECM --proj-name GammaRay --repo-path ../GammaRay
```
