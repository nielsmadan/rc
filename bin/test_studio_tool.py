import hashlib
import io
import json
import shutil
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import time
import tempfile
import unittest
import zipfile


SCRIPT = Path(__file__).with_name("studio-tool")
CLAUDE_FPR = "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"

# gpg --dearmor copies the key; gpgv reports a good signature by $FAKE_SIGNER.
FAKE_GPG = """#!/bin/sh
cat
"""
FAKE_GPGV = """#!/bin/sh
echo "[GNUPG:] VALIDSIG AAAA 2026-11-05 0 0 4 0 1 10 00 $FAKE_SIGNER"
"""
FAKE_CODESIGN = """#!/bin/sh
[ "$1" = -dv ] && echo "TeamIdentifier=$FAKE_TEAM" >&2
exit 0
"""
# npm ci "installs" the pi package the lock names and records how it was called;
# in a lightbooth checkout, npm run build runs its fake-build.sh.
FAKE_NPM = """#!/bin/sh
echo "npm $* CI=${CI:-}" >> "$FAKE_LOG"
if [ -f fake-build.sh ]; then
  [ "$1" = run ] && exec sh fake-build.sh
  exit 0
fi
cp package-lock.json "$FAKE_LOG.lock"
pkg=node_modules/@earendil-works/pi-coding-agent
mkdir -p "$pkg/dist"
echo '{"bin": {"pi": "dist/cli.js"}}' > "$pkg/package.json"
echo 'console.log("pi")' > "$pkg/dist/cli.js"
"""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tarball(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def python_wheel(dist, version, command):
    buffer = io.BytesIO()
    info = f"{dist}-{version}.dist-info"
    with zipfile.ZipFile(buffer, "w") as wheel:
        wheel.writestr(f"{dist}/__init__.py", f"def main():\n    print('{command} {version}')\n")
        wheel.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {dist}\nVersion: {version}\n")
        wheel.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(f"{info}/entry_points.txt", f"[console_scripts]\n{command} = {dist}:main\n")
        wheel.writestr(f"{info}/RECORD", "")
    return buffer.getvalue()


# Builds the project's wheel, whose command prints the MARK file of the commit it was built from.
FAKE_BUILD_BACKEND = """
import pathlib, tomllib, zipfile

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    mark = pathlib.Path("MARK").read_text().strip()
    tool = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["name"]
    name = f"{tool}-0.0.1-py3-none-any.whl"
    info = f"{tool}-0.0.1.dist-info"
    with zipfile.ZipFile(pathlib.Path(wheel_directory) / name, "w") as wheel:
        wheel.writestr(f"{tool}/__init__.py", f"def main():\\n    print('{tool} {mark}')\\n")
        wheel.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\\nName: {tool}\\nVersion: 0.0.1\\n")
        wheel.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\\nGenerator: test\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        wheel.writestr(f"{info}/entry_points.txt", f"[console_scripts]\\n{tool} = {tool}:main\\n")
        wheel.writestr(f"{info}/RECORD", "")
    return name
"""
WHEEL_PYPROJECT = """[build-system]
requires = ["fakebuild"]
build-backend = "fakebuild"

[project]
name = "{tool}"
version = "0.0.1"
dependencies = []
"""
# Packs a release-shaped lightbooth tarball whose launcher prints the commit's MARK; MARK "broken" fails.
FAKE_CARGO = """#!/bin/sh
echo "cargo {version} $*" >> "$FAKE_LOG"
for name; do :; done
mkdir -p "$CARGO_TARGET_DIR/release"
printf '#!/bin/sh\\necho %s %s\\n' "$name" "$(cat MARK)" > "$CARGO_TARGET_DIR/release/$name"
"""

FAKE_LIGHTBOOTH_BUILD = """set -e
mark="$(cat MARK)"
[ "$mark" != broken ]
stage=dist/lightbooth-0.0.1
mkdir -p "$stage/bin" "$stage/lib"
printf '#!/bin/sh\\necho lightbooth %s\\n' "$mark" > "$stage/bin/lightbooth"
chmod 755 "$stage/bin/lightbooth"
echo '// server' > "$stage/lib/server.mjs"
(cd dist && tar -czf lightbooth-0.0.1.tar.gz lightbooth-0.0.1)
rm -rf "$stage"
"""


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}).stdout.strip()


# Stands in for slimemold's installer: prints how it was started and exits as the test asks.
FAKE_INSTALLER = """import json, pathlib, sys
here = pathlib.Path(__file__).parent
print(json.dumps({"argv": sys.argv, "isolated": sys.flags.isolated, "locked": (here.parents[1] / "slimemold/.lock").exists()}))
sys.exit(int((here / "exit-code").read_text()))
"""


class StudioToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.opt = root / "opt"
        (self.opt / "tools").mkdir(parents=True)
        (self.opt / "bin").mkdir()
        self.sources = root / "sources"
        self.log = root / "npm.log"
        stubs = root / "stubs"
        stubs.mkdir()
        for version in ("1.9.0-fake", "1.10.0-fake"):
            cargo = root / "toolchains" / version / "bin/cargo"
            cargo.parent.mkdir(parents=True)
            cargo.write_text(FAKE_CARGO.format(version=version))
            cargo.chmod(0o755)
        for name, body in [("gpg", FAKE_GPG), ("gpgv", FAKE_GPGV), ("codesign", FAKE_CODESIGN),
                           ("npm", FAKE_NPM), ("node", "#!/bin/sh\n")]:
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.env = {
            "PATH": "/usr/bin:/bin",
            "RC_DEPLOY_ROOT": str(self.opt),
            "STUDIO_TOOL_GITHUB": f"file://{self.sources}/github",
            "STUDIO_TOOL_GITHUB_API": f"file://{self.sources}/api",
            "STUDIO_TOOL_CLAUDE_BASE": f"file://{self.sources}/claude",
            "STUDIO_TOOL_PI_BASE": f"file://{self.sources}/pi",
            "STUDIO_TOOL_PI_RECORDS": f"file://{self.sources}/pi-records",
            "STUDIO_TOOL_DROID_BASE": f"file://{self.sources}/factory",
            "STUDIO_TOOL_DEVIN_BASE": f"file://{self.sources}/devin",
            "STUDIO_TOOL_SLIMEMOLD_REPO": str(self.sources / "slimemold.git"),
            "STUDIO_TOOL_SLIMEMOLD_INSTALLER": str(root / "slimemold-installer"),
            "STUDIO_TOOL_LIGHTBOOTH_REPO": str(self.sources / "lightbooth.git"),
            "STUDIO_TOOL_BELLHOP_REPO": str(self.sources / "bellhop.git"),
            "STUDIO_TOOL_BUILD_REQUIREMENTS": str(self.sources / "build-requirements.txt"),
            "STUDIO_TOOL_PYTHON": sys.executable,
            "STUDIO_TOOL_CADET_REPO": str(self.sources / "cadet.git"),
            "STUDIO_TOOL_RUST_TOOLCHAINS": str(root / "toolchains"),
            "STUDIO_TOOL_NODE_BIN": str(stubs),
            "STUDIO_TOOL_GPG": str(stubs / "gpg"),
            "STUDIO_TOOL_GPGV": str(stubs / "gpgv"),
            "STUDIO_TOOL_CODESIGN": str(stubs / "codesign"),
            "FAKE_SIGNER": CLAUDE_FPR,
            "FAKE_TEAM": "Q6L2SF6YDW",
            "FAKE_LOG": str(self.log),
        }

    def write(self, relative, data):
        path = self.sources / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())

    def release(self, repo, tag, assets):
        digests = [{"name": name, "digest": f"sha256:{sha256(data)}"} for name, data in assets.items()]
        self.write(f"api/repos/{repo}/releases/tags/{tag}", json.dumps({"assets": digests}))
        for name, data in assets.items():
            self.write(f"github/{repo}/releases/download/{tag}/{name}", data)

    def publish_claude(self, version, binary=b"claude binary", checksum=None):
        base = f"claude/claude-code-releases/{version}"
        manifest = {"version": version, "platforms": {"darwin-arm64": {"checksum": checksum or sha256(binary)}}}
        self.write(f"{base}/manifest.json", json.dumps(manifest))
        self.write(f"{base}/manifest.json.sig", "sig")
        self.write(f"{base}/darwin-arm64/claude", binary)
        self.write("claude/keys/claude-code.asc", "key")

    def publish_codex(self, version, package_version=None):
        self.env["FAKE_TEAM"] = "2DC432GLL2"
        package = {"version": package_version or version, "target": "aarch64-apple-darwin", "entrypoint": "bin/codex"}
        archive = tarball({"codex-package.json": json.dumps(package).encode(), "bin/codex": b"#!/bin/sh\n"})
        self.release("openai/codex", f"rust-v{version}", {"codex-package-aarch64-apple-darwin.tar.gz": archive})

    def publish_wheel(self, repo, dist, version, command, lock_dependencies=None, lock_packages=""):
        files = {f"{dist}-{version}/pyproject.toml":
                 f'[project]\nname = "{dist}"\ndependencies = [{"\"x\"" if lock_dependencies else ""}]\n'.encode()}
        if lock_dependencies is not None:
            lock = f'version = 1\n\n[[package]]\nname = "{dist}"\nversion = "{version}"\n'
            lock += f'source = {{ editable = "." }}\ndependencies = [{", ".join(lock_dependencies)}]\n'
            lock += lock_packages
            files[f"{dist}-{version}/uv.lock"] = lock.encode()
        self.release(repo, f"v{version}", {
            f"{dist}-{version}-py3-none-any.whl": python_wheel(dist, version, command),
            f"{dist}-{version}.tar.gz": tarball(files),
        })

    def publish_hooklinesinker(self, version, listed=None):
        self.publish_universal_binary("hooklinesinker", version, listed)

    def publish_universal_binary(self, name, version, listed=None):
        binary = f"#!/bin/sh\necho {name}\n".encode()
        sums = f"{listed or sha256(binary)}  {name}-macos-universal\n".encode()
        self.release(f"nielsmadan/{name}", f"v{version}",
                     {f"{name}-macos-universal": binary, "SHA256SUMS": sums})

    def publish_lightbooth(self, version, listed=None):
        launcher = b"#!/bin/sh\necho lightbooth\n"
        archive = tarball({f"lightbooth-{version}/bin/lightbooth": launcher,
                           f"lightbooth-{version}/lib/server.mjs": b"// server\n"})
        sums = f"{listed or sha256(archive)}  ./lightbooth-{version}.tar.gz\n".encode()
        self.release("nielsmadan/lightbooth", f"v{version}",
                     {f"lightbooth-{version}.tar.gz": archive, "SHA256SUMS": sums})

    def publish_droid(self, version, binary=b"droid binary", checksum=None):
        self.env["FAKE_TEAM"] = "SW6TL4V6Q5"
        self.write(f"factory/{version}/darwin/arm64/droid", binary)
        self.write(f"factory/{version}/darwin/arm64/droid.sha256", f"{checksum or sha256(binary)}\n")

    def publish_opencode(self, version, members=None):
        self.env["FAKE_TEAM"] = "5NZ4Q7NXJ4"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in (members or {"opencode": b"opencode binary"}).items():
                archive.writestr(name, data)
        self.release("anomalyco/opencode", f"v{version}", {"opencode-darwin-arm64.zip": buffer.getvalue()})

    def publish_antigravity(self, version, members=None):
        self.env["FAKE_TEAM"] = "EQHXZ8M8AV"
        archive = tarball(members or {"antigravity": b"antigravity binary"})
        self.release("google-antigravity/antigravity-cli", version, {"agy_cli_mac_arm64.tar.gz": archive})

    def publish_main(self, tool, files, marks, side=None):
        """Commits one MARK per entry on main, plus an optional commit on another branch; returns the shas."""
        work = self.sources / f"{tool}-work"
        work.mkdir(parents=True)
        git("init", "--quiet", "-b", "main", cwd=work)
        for name, text in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
        shas = []
        for mark in marks:
            (work / "MARK").write_text(mark)
            git("add", "-A", cwd=work)
            git("commit", "--quiet", "-m", mark, cwd=work)
            shas.append(git("rev-parse", "HEAD", cwd=work))
        if side:
            git("checkout", "--quiet", "-b", "side", cwd=work)
            (work / "MARK").write_text(side)
            git("commit", "--quiet", "-am", side, cwd=work)
            shas.append(git("rev-parse", "HEAD", cwd=work))
        git("clone", "--quiet", "--bare", str(work), str(self.sources / f"{tool}.git"), cwd=self.sources)
        return shas

    def publish_wheel_repo(self, tool, marks, side=None):
        shas = self.publish_main(tool, {"pyproject.toml": WHEEL_PYPROJECT.format(tool=tool)}, marks, side)
        buffer = io.BytesIO()
        info = "fakebuild-1.0.dist-info"
        with zipfile.ZipFile(buffer, "w") as wheel:
            wheel.writestr("fakebuild/__init__.py", FAKE_BUILD_BACKEND)
            wheel.writestr(f"{info}/METADATA", "Metadata-Version: 2.1\nName: fakebuild\nVersion: 1.0\n")
            wheel.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            wheel.writestr(f"{info}/RECORD", "")
        self.write("fakebuild-1.0-py3-none-any.whl", buffer.getvalue())
        self.write("build-requirements.txt",
                   f"{self.sources / 'fakebuild-1.0-py3-none-any.whl'} --hash=sha256:{sha256(buffer.getvalue())}\n")
        return shas

    def bellhop_says(self):
        return subprocess.run([str(self.opt / "bin/bellhop")], capture_output=True, text=True).stdout.strip()

    def publish_lightbooth_repo(self, marks, side=None):
        return self.publish_main("lightbooth", {"fake-build.sh": FAKE_LIGHTBOOTH_BUILD}, marks, side)

    def lightbooth_says(self):
        return subprocess.run([str(self.opt / "bin/lightbooth")], capture_output=True, text=True).stdout.strip()

    def publish_devin(self, version, files=None, manifest_version=None, checksum=None):
        self.env["FAKE_TEAM"] = "83Z2LHX6XW"
        bundle = tarball(files or {"bin/devin": b"devin binary", "libexec/devin-telemetry": b"telemetry"})
        self.write(f"devin/{version}/devin-{version}-aarch64-apple-darwin.tar.gz", bundle)
        self.write(f"devin/{version}/manifest.json", json.dumps({
            "version": manifest_version or version,
            "platforms": {"aarch64-apple-darwin": {"url": "ignored", "sha256": checksum or sha256(bundle)}},
        }))

    def publish_pi(self, version, resolved="https://registry.npmjs.org/@earendil-works/pi-coding-agent/-/x.tgz"):
        pi = "@earendil-works/pi-coding-agent"
        self.write(f"pi-records/{version}", json.dumps({
            "version": version, "packages": [{"name": pi, "version": version, "integrity": "sha512-pi"}],
        }))
        self.write(f"pi/{version}/package.json", json.dumps({"version": version, "dependencies": {pi: version}}))
        self.write(f"pi/{version}/package-lock.json", json.dumps({
            "lockfileVersion": 3, "version": version,
            "packages": {
                "": {"version": version, "dependencies": {pi: version}},
                f"node_modules/{pi}": {"version": version, "resolved": resolved},
                "node_modules/chalk": {"version": "6.0.0", "integrity": "sha512-chalk",
                                       "resolved": "https://registry.npmjs.org/chalk/-/chalk-6.0.0.tgz"},
            },
        }))

    def publish_slimemold_installer(self, exit_code=0):
        """Publishes an installer and pins it, then a newer one on main that exits 99; returns the pinned one's folder."""
        folder = "src/slimemold/install"
        self.publish_main("slimemold", {f"{folder}/__main__.py": FAKE_INSTALLER, f"{folder}/exit-code": str(exit_code)},
                          ["first"])
        tree = git("rev-parse", f"HEAD:{folder}", cwd=self.sources / "slimemold-work")
        self.push_slimemold_installer("main", exit_code=99)
        return self.pin_slimemold_installer(tree)

    def push_slimemold_installer(self, branch, exit_code):
        work = self.sources / "slimemold-work"
        (work / "src/slimemold/install/exit-code").write_text(str(exit_code))
        git("commit", "--quiet", "-am", f"exit {exit_code}", cwd=work)
        git("push", "--quiet", str(self.sources / "slimemold.git"), f"HEAD:refs/heads/{branch}", cwd=work)
        return git("rev-parse", "HEAD:src/slimemold/install", cwd=work)

    def pin_slimemold_installer(self, tree):
        Path(self.env["STUDIO_TOOL_SLIMEMOLD_INSTALLER"]).write_text(f"{tree}\n")
        return self.opt / "tools/.slimemold-installer" / tree

    def run_tool(self, *args):
        return subprocess.run(["/bin/bash", str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=120)

    def current(self, tool):
        link = self.opt / "tools" / tool / "current"
        return os.readlink(link) if link.is_symlink() else None

    def test_refuses_anything_but_an_exact_version_of_a_known_tool(self):
        for args, message in [
            (("install", "claude", "latest"), "'latest' is not an exact version"),
            (("install", "claude", "../../etc"), "'../../etc' is not an exact version"),
            (("install", "claude", "1.2.3/../x"), "'1.2.3/../x' is not an exact version"),
            (("install", "notes", "1.2.3"), "unknown repo or tool 'notes'"),
            (("install", "claude"), "an exact version"),
        ]:
            with self.subTest(args=args):
                result = self.run_tool(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)

    def test_installs_claude_and_links_its_command(self):
        self.publish_claude("2.1.0")
        result = self.run_tool("install", "claude", "2.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("claude"), "2.1.0")
        self.assertEqual((self.opt / "bin/claude").read_bytes(), b"claude binary")

    def test_refuses_claude_whose_binary_misses_the_manifest_checksum(self):
        self.publish_claude("2.1.0", checksum="0" * 64)
        result = self.run_tool("install", "claude", "2.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected " + "0" * 64, result.stderr)
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/claude").iterdir()), [])

    def test_refuses_a_claude_manifest_signed_by_another_key(self):
        self.publish_claude("2.1.0")
        self.env["FAKE_SIGNER"] = "B" * 40
        result = self.run_tool("install", "claude", "2.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"not signed by {CLAUDE_FPR}", result.stderr)

    def test_refuses_a_binary_from_another_apple_team(self):
        self.publish_claude("2.1.0")
        self.env["FAKE_TEAM"] = "OTHERTEAM1"
        result = self.run_tool("install", "claude", "2.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("signed by team 'OTHERTEAM1', expected Q6L2SF6YDW", result.stderr)

    def test_a_failed_install_keeps_the_running_version(self):
        self.publish_claude("2.1.0")
        self.run_tool("install", "claude", "2.1.0")
        self.publish_claude("2.2.0", checksum="0" * 64)
        result = self.run_tool("install", "claude", "2.2.0")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.current("claude"), "2.1.0")
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/claude").iterdir()),
                         ["2.1.0", "current", "deploy.log"])

    def test_rollback_switches_back_and_forth(self):
        for version in ("2.1.0", "2.2.0"):
            self.publish_claude(version, binary=version.encode())
            self.run_tool("install", "claude", version)
        result = self.run_tool("rollback", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/claude").read_bytes(), b"2.1.0")
        self.assertEqual(self.run_tool("status", "claude").stdout, "claude: 2.1.0 (rollback to 2.2.0)\n")

    def age_deploy_log(self, tool, days):
        log = self.opt / f"tools/{tool}/deploy.log"
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        log.write_text("".join(old + line[20:] + "\n" for line in log.read_text().splitlines()))

    def test_keeps_three_versions_once_the_older_ones_are_no_longer_live(self):
        for version in ("2.1.0", "2.2.0", "2.3.0"):
            self.publish_claude(version)
            self.assertEqual(self.run_tool("install", "claude", version).returncode, 0)
        self.age_deploy_log("claude", 3)
        self.publish_claude("2.4.0")
        self.assertEqual(self.run_tool("install", "claude", "2.4.0").returncode, 0)
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/claude").iterdir()),
                         ["2.2.0", "2.3.0", "2.4.0", "current", "deploy.log", "previous"])

    def test_keeps_every_version_live_in_the_last_two_days(self):
        versions = ("2.1.0", "2.2.0", "2.3.0", "2.4.0", "2.5.0")
        for version in versions:
            self.publish_claude(version)
            self.assertEqual(self.run_tool("install", "claude", version).returncode, 0)
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/claude").iterdir()),
                         [*versions, "current", "deploy.log", "previous"])

    def test_redeploying_an_installed_version_downloads_nothing(self):
        for version in ("2.1.0", "2.2.0"):
            self.publish_claude(version)
            self.run_tool("install", "claude", version)
        (self.sources / "claude").rename(self.sources / "gone")
        result = self.run_tool("install", "claude", "2.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("claude"), "2.1.0")

    def test_installs_the_codex_package(self):
        self.publish_codex("0.166.0")
        result = self.run_tool("install", "codex", "0.166.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/codex").read_bytes(), b"#!/bin/sh\n")

    def test_refuses_a_codex_package_for_another_version(self):
        self.publish_codex("0.166.0", package_version="0.165.0")
        result = self.run_tool("install", "codex", "0.166.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("codex-package.json says {'version': '0.165.0'}", result.stderr)

    def test_refuses_an_asset_whose_digest_does_not_match(self):
        self.publish_codex("0.166.0")
        self.write("github/openai/codex/releases/download/rust-v0.166.0/codex-package-aarch64-apple-darwin.tar.gz",
                   b"tampered")
        result = self.run_tool("install", "codex", "0.166.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"sha256 {sha256(b'tampered')}", result.stderr)

    def test_installs_the_loadout_wheel_into_its_own_venv(self):
        self.publish_wheel("nielsmadan/loadout", "loadout", "1.0.0", "loadout", lock_dependencies=[])
        result = self.run_tool("install", "loadout", "1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run([str(self.opt / "bin/loadout")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "loadout 1.0.0\n")

    def test_skips_a_dependency_whose_marker_does_not_match(self):
        self.publish_wheel("nielsmadan/loadout", "loadout", "1.0.0", "loadout",
                           lock_dependencies=['{ name = "colorama", marker = "sys_platform == \'win32\'" }'])
        result = self.run_tool("install", "loadout", "1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run([str(self.opt / "bin/loadout")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "loadout 1.0.0\n")

    def test_follows_a_dependency_whose_marker_matches(self):
        self.publish_wheel("nielsmadan/loadout", "loadout", "1.0.0", "loadout",
                           lock_dependencies=['{ name = "typing-extensions", marker = "python_full_version >= \'3.0\'" }'],
                           lock_packages='\n[[package]]\nname = "typing-extensions"\nversion = "4.0"\n')
        result = self.run_tool("install", "loadout", "1.0.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("uv.lock has no hashes for typing-extensions", result.stderr)

    def test_refuses_a_marker_it_cannot_read(self):
        self.publish_wheel("nielsmadan/loadout", "loadout", "1.0.0", "loadout",
                           lock_dependencies=['{ name = "colorama", marker = "sys_platform =! \'win32\'" }'])
        result = self.run_tool("install", "loadout", "1.0.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("gives colorama a marker it cannot read", result.stderr)

    def test_installs_pratfall_without_a_lock_and_links_prat(self):
        self.publish_wheel("nielsmadan/pratfall", "pratfall", "1.1.0", "prat")
        result = self.run_tool("install", "pratfall", "1.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run([str(self.opt / "bin/prat")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "prat 1.1.0\n")

    def test_installs_bellhop_and_callboard_from_their_wheels(self):
        for tool, version in (("bellhop", "0.1.1"), ("callboard", "0.1.0")):
            self.publish_wheel(f"nielsmadan/{tool}", tool, version, tool)
            result = self.run_tool("install", tool, version)
            self.assertEqual(result.returncode, 0, result.stderr)
            run = subprocess.run([str(self.opt / f"bin/{tool}")], capture_output=True, text=True)
            self.assertEqual(run.stdout, f"{tool} {version}\n")

    def test_installs_ringleader_and_links_rl(self):
        self.publish_wheel("nielsmadan/ringleader", "ringleader", "0.4.0", "rl")
        result = self.run_tool("install", "ringleader", "0.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run([str(self.opt / "bin/rl")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "rl 0.4.0\n")

    def test_follows_an_extra_to_the_packages_it_adds(self):
        self.publish_wheel("nielsmadan/ringleader", "ringleader", "0.4.0", "rl",
                           lock_dependencies=['{ name = "md", extra = ["linkify"] }'],
                           lock_packages=(
                               '\n[[package]]\nname = "md"\nversion = "1.0"\n'
                               'wheels = [{ hash = "sha256:aa" }]\n'
                               '[package.optional-dependencies]\nlinkify = [{ name = "linkify-it" }]\n'
                               '\n[[package]]\nname = "linkify-it"\nversion = "1.0"\n'))
        result = self.run_tool("install", "ringleader", "0.4.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("uv.lock has no hashes for linkify-it", result.stderr)

    def test_refuses_an_extra_the_lock_does_not_list(self):
        self.publish_wheel("nielsmadan/ringleader", "ringleader", "0.4.0", "rl",
                           lock_dependencies=['{ name = "md", extra = ["linkify"] }'],
                           lock_packages='\n[[package]]\nname = "md"\nversion = "1.0"\n')
        result = self.run_tool("install", "ringleader", "0.4.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("lists no extra 'linkify' for md", result.stderr)

    def test_refuses_dependencies_without_a_lock(self):
        self.publish_wheel("nielsmadan/pratfall", "pratfall", "1.1.0", "prat")
        sdist = tarball({"pratfall-1.1.0/pyproject.toml": b'[project]\nname = "pratfall"\ndependencies = ["x"]\n'})
        self.release("nielsmadan/pratfall", "v1.1.0", {
            "pratfall-1.1.0-py3-none-any.whl": python_wheel("pratfall", "1.1.0", "prat"),
            "pratfall-1.1.0.tar.gz": sdist,
        })
        result = self.run_tool("install", "pratfall", "1.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("pratfall has dependencies but its sdist has no uv.lock", result.stderr)

    def test_installs_stagedoor_from_its_wheel(self):
        self.publish_wheel("nielsmadan/stagedoor", "stagedoor", "0.1.0", "stagedoor")
        result = self.run_tool("install", "stagedoor", "0.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("stagedoor"), "0.1.0")
        self.assertTrue((self.opt / "bin/stagedoor").exists())

    def test_installs_curtaincall_and_links_curtains(self):
        self.publish_wheel("nielsmadan/curtaincall", "curtaincall", "2.4.0", "curtains")
        result = self.run_tool("install", "curtaincall", "2.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("curtaincall"), "2.4.0")
        run = subprocess.run([str(self.opt / "bin/curtains")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "curtains 2.4.0\n")

    def test_installs_lightbooth_from_its_tarball(self):
        self.publish_lightbooth("0.1.0")
        result = self.run_tool("install", "lightbooth", "0.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run([str(self.opt / "bin/lightbooth")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "lightbooth\n")
        self.assertEqual((self.opt / "tools/lightbooth/current/lib/server.mjs").read_text(), "// server\n")

    def test_refuses_lightbooth_when_its_sums_disagree(self):
        self.publish_lightbooth("0.1.0", listed="0" * 64)
        result = self.run_tool("install", "lightbooth", "0.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("SHA256SUMS lists", result.stderr)
        self.assertIsNone(self.current("lightbooth"))

    def test_installs_hooklinesinker(self):
        self.publish_hooklinesinker("1.4.1")
        result = self.run_tool("install", "hooklinesinker", "1.4.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run([str(self.opt / "bin/hooklinesinker")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "hooklinesinker\n")

    def test_installs_slimetrail(self):
        self.publish_universal_binary("slimetrail", "0.3.1")
        result = self.run_tool("install", "slimetrail", "0.3.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("slimetrail"), "0.3.1")
        run = subprocess.run([str(self.opt / "bin/slimetrail")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "slimetrail\n")

    def test_installs_cadet(self):
        self.publish_universal_binary("cadet", "0.1.0")
        result = self.run_tool("install", "cadet", "0.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("cadet"), "0.1.0")
        run = subprocess.run([str(self.opt / "bin/cadet")], capture_output=True, text=True)
        self.assertEqual(run.stdout, "cadet\n")

    def test_refuses_hooklinesinker_when_sha256sums_disagrees_with_the_release(self):
        self.publish_hooklinesinker("1.4.1", listed="f" * 64)
        result = self.run_tool("install", "hooklinesinker", "1.4.1")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"SHA256SUMS lists '{'f' * 64}'", result.stderr)

    def test_installs_pi_from_its_lock_with_pis_own_integrity_filled_in(self):
        self.publish_pi("1.4.0")
        result = self.run_tool("install", "pi", "1.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("npm ci --ignore-scripts --omit=dev", self.log.read_text())
        lock = json.loads(Path(f"{self.log}.lock").read_text())
        self.assertEqual(lock["packages"]["node_modules/@earendil-works/pi-coding-agent"]["integrity"], "sha512-pi")
        launcher = (self.opt / "bin/pi").read_text()
        self.assertIn(f"/node'", launcher)
        self.assertIn("tools/pi/1.4.0/node_modules/@earendil-works/pi-coding-agent/dist/cli.js", launcher)

    def test_refuses_a_pi_lock_that_resolves_outside_npm(self):
        self.publish_pi("1.4.0", resolved="https://example.com/pi.tgz")
        result = self.run_tool("install", "pi", "1.4.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("comes from outside npm's registry", result.stderr)
        self.assertFalse(self.log.exists())

    def test_installs_droid_signed_by_factory(self):
        self.publish_droid("1.1.0")
        result = self.run_tool("install", "droid", "1.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/droid").read_bytes(), b"droid binary")

    def test_refuses_droid_whose_binary_misses_its_sha256(self):
        self.publish_droid("1.1.0", checksum="0" * 64)
        result = self.run_tool("install", "droid", "1.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected " + "0" * 64, result.stderr)
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/droid").iterdir()), [])

    def test_refuses_a_droid_sha256_file_without_a_sha256(self):
        self.publish_droid("1.1.0")
        self.write("factory/1.1.0/darwin/arm64/droid.sha256", "<html>not found</html>\n")
        result = self.run_tool("install", "droid", "1.1.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("droid.sha256 holds no sha256", result.stderr)

    def test_installs_opencode_signed_by_anomaly(self):
        self.publish_opencode("2.2.5")
        result = self.run_tool("install", "opencode", "2.2.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/opencode").read_bytes(), b"opencode binary")
        self.assertEqual((self.opt / "tools/opencode/2.2.5/bin/opencode").stat().st_mode & 0o777, 0o755)

    def test_refuses_an_opencode_zip_whose_digest_does_not_match(self):
        self.publish_opencode("2.2.5")
        self.write("github/anomalyco/opencode/releases/download/v2.2.5/opencode-darwin-arm64.zip", b"tampered")
        result = self.run_tool("install", "opencode", "2.2.5")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"sha256 {sha256(b'tampered')}", result.stderr)

    def test_refuses_an_opencode_zip_without_the_binary(self):
        self.publish_opencode("2.2.5", members={"README.md": b"hi"})
        result = self.run_tool("install", "opencode", "2.2.5")
        self.assertEqual(result.returncode, 1)
        self.assertIn("opencode-darwin-arm64.zip has no opencode binary", result.stderr)

    def test_installs_antigravity_signed_by_google(self):
        self.publish_antigravity("1.6.2")
        result = self.run_tool("install", "antigravity", "1.6.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/agy").read_bytes(), b"antigravity binary")
        self.assertEqual((self.opt / "tools/antigravity/1.6.2/bin/agy").stat().st_mode & 0o777, 0o755)

    def test_refuses_an_antigravity_tarball_whose_digest_does_not_match(self):
        self.publish_antigravity("1.6.2")
        self.write("github/google-antigravity/antigravity-cli/releases/download/1.6.2/agy_cli_mac_arm64.tar.gz", b"tampered")
        result = self.run_tool("install", "antigravity", "1.6.2")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"sha256 {sha256(b'tampered')}", result.stderr)

    def test_refuses_an_antigravity_tarball_without_the_binary(self):
        self.publish_antigravity("1.6.2", members={"README.md": b"hi"})
        result = self.run_tool("install", "antigravity", "1.6.2")
        self.assertEqual(result.returncode, 1)
        self.assertIn("agy_cli_mac_arm64.tar.gz has no antigravity binary", result.stderr)

    def test_installs_devin_signed_by_cognition(self):
        self.publish_devin("3000.17.16")
        result = self.run_tool("install", "devin", "3000.17.16")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/devin").read_bytes(), b"devin binary")
        self.assertEqual((self.opt / "tools/devin/3000.17.16/libexec/devin-telemetry").read_bytes(), b"telemetry")

    def test_refuses_a_devin_bundle_that_misses_its_sha256(self):
        self.publish_devin("3000.17.16", checksum="0" * 64)
        result = self.run_tool("install", "devin", "3000.17.16")
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected " + "0" * 64, result.stderr)

    def test_refuses_a_devin_manifest_for_another_version(self):
        self.publish_devin("3000.17.16", manifest_version="3000.17.15")
        result = self.run_tool("install", "devin", "3000.17.16")
        self.assertEqual(result.returncode, 1)
        self.assertIn("devin's manifest is for '3000.17.15', not 3000.17.16", result.stderr)

    def test_refuses_a_devin_bundle_without_the_binary(self):
        self.publish_devin("3000.17.16", files={"README.md": b"hi"})
        result = self.run_tool("install", "devin", "3000.17.16")
        self.assertEqual(result.returncode, 1)
        self.assertIn("has no bin/devin", result.stderr)

    def test_installs_bellhop_from_the_tip_of_main(self):
        shas = self.publish_wheel_repo("bellhop", ["first", "second"])
        result = self.run_tool("install", "bellhop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("bellhop"), f"main-{shas[1][:12]}")
        self.assertEqual(self.bellhop_says(), "bellhop second")

    def test_installs_bellhop_from_a_given_commit_on_main(self):
        shas = self.publish_wheel_repo("bellhop", ["first", "second"])
        result = self.run_tool("install", "bellhop", shas[0][:7])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("bellhop"), f"main-{shas[0][:12]}")
        self.assertEqual(self.bellhop_says(), "bellhop first")

    def test_installs_cadet_from_a_commit_on_main_with_the_newest_toolchain(self):
        shas = self.publish_main("cadet", {"Cargo.lock": ""}, ["first", "second"])
        result = self.run_tool("install", "cadet", shas[0][:7])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("cadet"), f"main-{shas[0][:12]}")
        says = subprocess.run([str(self.opt / "bin/cadet")], capture_output=True, text=True).stdout.strip()
        self.assertEqual(says, "cadet first")
        self.assertEqual(self.log.read_text().splitlines(), ["cargo 1.10.0-fake build --quiet --release --locked --bin cadet"])

    def test_installs_cadet_server_beside_cadet_when_the_commit_has_it(self):
        server = {"Cargo.lock": "", "crates/server/Cargo.toml": '[[bin]]\nname = "cadet-server"\n'}
        shas = self.publish_main("cadet", server, ["first"])
        result = self.run_tool("install", "cadet", shas[0][:7])
        self.assertEqual(result.returncode, 0, result.stderr)
        says = subprocess.run([str(self.opt / "bin/cadet-server")], capture_output=True, text=True).stdout.strip()
        self.assertEqual(says, "cadet-server first")
        self.assertEqual(self.log.read_text().splitlines(), [
            "cargo 1.10.0-fake build --quiet --release --locked --bin cadet",
            "cargo 1.10.0-fake build --quiet --release --locked --bin cadet-server",
        ])

    def test_a_rollback_to_a_cadet_without_the_server_removes_its_command(self):
        self.publish_universal_binary("cadet", "0.1.0")
        self.assertEqual(self.run_tool("install", "cadet", "0.1.0").returncode, 0)
        server = {"Cargo.lock": "", "crates/server/Cargo.toml": '[[bin]]\nname = "cadet-server"\n'}
        shas = self.publish_main("cadet", server, ["first"])
        self.assertEqual(self.run_tool("install", "cadet", shas[0][:7]).returncode, 0)
        self.assertTrue((self.opt / "bin/cadet-server").is_symlink())
        result = self.run_tool("rollback", "cadet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("cadet"), "0.1.0")
        self.assertFalse((self.opt / "bin/cadet-server").is_symlink())

    def test_refuses_a_commit_for_a_tool_that_is_only_released(self):
        result = self.run_tool("install", "pi", "abc1234")
        self.assertEqual(result.returncode, 1)
        self.assertIn("'abc1234' is not an exact version like 1.2.3", result.stderr)

    def test_refuses_a_bellhop_commit_that_is_not_on_main(self):
        shas = self.publish_wheel_repo("bellhop", ["first"], side="elsewhere")
        cache = self.opt / "tools/bellhop/.src.git"
        git("init", "--quiet", "--bare", str(cache), cwd=self.opt)
        git("fetch", "--quiet", str(self.sources / "bellhop.git"), "side", cwd=cache)
        result = self.run_tool("install", "bellhop", shas[1])
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not on bellhop's main", result.stderr)
        self.assertIsNone(self.current("bellhop"))

    def test_refuses_a_bellhop_commit_main_never_had(self):
        shas = self.publish_wheel_repo("bellhop", ["first"], side="elsewhere")
        result = self.run_tool("install", "bellhop", shas[1])
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"no commit '{shas[1]}' in bellhop", result.stderr)

    def test_refuses_an_option_as_a_bellhop_ref(self):
        self.publish_wheel_repo("bellhop", ["first"])
        result = self.run_tool("install", "bellhop", "--upload-pack=x")
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid ref '--upload-pack=x'", result.stderr)

    def test_rolls_back_from_a_bellhop_commit_to_its_release(self):
        self.publish_wheel("nielsmadan/bellhop", "bellhop", "0.1.0", "bellhop")
        shas = self.publish_wheel_repo("bellhop", ["first"])
        self.run_tool("install", "bellhop", "0.1.0")
        self.run_tool("install", "bellhop")
        self.assertEqual(self.run_tool("status", "bellhop").stdout,
                         f"bellhop: main-{shas[0][:12]} (rollback to 0.1.0)\n")
        result = self.run_tool("rollback", "bellhop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.bellhop_says(), "bellhop 0.1.0")

    def test_activates_an_installed_bellhop_commit_offline(self):
        shas = self.publish_wheel_repo("bellhop", ["first", "second"])
        self.run_tool("install", "bellhop", shas[0][:7])
        self.run_tool("install", "bellhop", shas[1][:7])
        (self.sources / "bellhop.git").rename(self.sources / "gone.git")
        result = self.run_tool("activate", "bellhop", f"main-{shas[0][:12]}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.bellhop_says(), "bellhop first")
        self.assertEqual(self.run_tool("status", "bellhop").stdout,
                         f"bellhop: main-{shas[0][:12]} (rollback to main-{shas[1][:12]})\n")

    def test_hands_slimemold_to_its_pinned_installer(self):
        folder = self.publish_slimemold_installer()
        fixed = [str(folder), "--versions-dir", f"{self.opt}/tools/slimemold", "--bin-dir", f"{self.opt}/bin",
                 "--python", sys.executable, "--complete-marker", ".studio-tool-complete", "--repo", "nielsmadan/slimemold",
                 "--github-url", self.env["STUDIO_TOOL_GITHUB"], "--github-api-url", self.env["STUDIO_TOOL_GITHUB_API"],
                 "--git-url", self.env["STUDIO_TOOL_SLIMEMOLD_REPO"]]
        for args, handed in [
            (("install", "slimemold"), ["install", "--"]),
            (("install", "slimemold", "abc1234", "--keep=0.1.0", "--keep=main-0123456789ab"),
             ["install", "--", "abc1234", "--keep=0.1.0", "--keep=main-0123456789ab"]),
            (("rollback", "slimemold", "--keep=.", "--keep=current", "--keep=-x", "--keep=0.1.0"),
             ["rollback", "--", "--keep=0.1.0"]),
            (("install", "slimemold", "--bin-dir=/x"), ["install", "--", "--bin-dir=/x"]),
            (("restore", "slimemold", "0.2.0"), ["restore", "--", "0.2.0"]),
            (("activate", "slimemold", "0.2.0"), ["activate", "--", "0.2.0"]),
            (("rollback", "slimemold", "--keep=0.1.0"), ["rollback", "--", "--keep=0.1.0"]),
        ]:
            with self.subTest(args):
                result = self.run_tool(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"argv": fixed + handed, "isolated": 1, "locked": False})

    def test_passes_on_the_exit_code_of_slimemolds_installer(self):
        self.publish_slimemold_installer(exit_code=130)
        self.assertEqual(self.run_tool("install", "slimemold").returncode, 130)

    def test_uses_an_unpacked_slimemold_installer_offline(self):
        folder = self.publish_slimemold_installer()
        self.assertEqual(self.run_tool("prepare").returncode, 0)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["__main__.py", "exit-code"])
        self.assertEqual(folder.stat().st_mode & 0o777, 0o755)
        (self.sources / "slimemold.git").rename(self.sources / "gone.git")
        self.assertEqual(self.run_tool("rollback", "slimemold").returncode, 0)

    def test_refuses_a_slimemold_installer_that_is_not_on_main(self):
        self.publish_slimemold_installer()
        folder = self.pin_slimemold_installer(self.push_slimemold_installer("side", exit_code=3))
        result = self.run_tool("install", "slimemold")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"slimemold's main has no installer with the reviewed tree {folder.name}", result.stderr)
        self.assertFalse(folder.exists())
        self.assertFalse((self.opt / "tools/slimemold/.lock").exists())

    def test_refuses_a_slimemold_installer_pin_that_is_no_tree_id(self):
        (self.opt / "tools/.slimemold-installer").mkdir()
        for pin in ("", "main", "0123456789ab"):
            with self.subTest(pin):
                self.pin_slimemold_installer(pin)
                result = self.run_tool("prepare")
                self.assertEqual(result.returncode, 1)
                self.assertIn("names no git tree", result.stderr)

    def test_a_failed_unpack_leaves_no_slimemold_installer(self):
        folder = self.publish_slimemold_installer()
        cache = self.opt / "tools/slimemold/.src.git"
        git("clone", "--quiet", "--bare", "--no-hardlinks", str(self.sources / "slimemold-work"), str(cache), cwd=self.opt)
        blob = git("rev-parse", f"{folder.name}:exit-code", cwd=cache)
        (cache / "objects" / blob[:2] / blob[2:]).unlink()
        result = self.run_tool("prepare")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(blob, result.stderr)
        self.assertEqual(sorted(p.name for p in (self.opt / "tools").iterdir() if p.name.startswith(".work")), [])
        self.assertFalse(folder.exists())
        self.assertFalse((self.opt / "tools/slimemold/.lock").exists())

    def test_installs_lightbooth_from_a_commit_on_main_built_with_ci_set(self):
        shas = self.publish_lightbooth_repo(["first", "second"])
        result = self.run_tool("install", "lightbooth")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.current("lightbooth"), f"main-{shas[1][:12]}")
        self.assertEqual(self.lightbooth_says(), "lightbooth second")
        self.assertEqual((self.opt / "tools/lightbooth/current/lib/server.mjs").read_text(), "// server\n")
        self.assertEqual(self.log.read_text().splitlines(),
                         ["npm ci --no-fund --no-audit --loglevel=error CI=1", "npm run build CI=1"])
        result = self.run_tool("install", "lightbooth", shas[0][:7])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lightbooth_says(), "lightbooth first")

    def test_refuses_a_lightbooth_commit_that_is_not_on_main(self):
        shas = self.publish_lightbooth_repo(["first"], side="elsewhere")
        cache = self.opt / "tools/lightbooth/.src.git"
        git("init", "--quiet", "--bare", str(cache), cwd=self.opt)
        git("fetch", "--quiet", str(self.sources / "lightbooth.git"), "side", cwd=cache)
        result = self.run_tool("install", "lightbooth", shas[1])
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not on lightbooth's main", result.stderr)
        self.assertIsNone(self.current("lightbooth"))

    def test_a_failed_lightbooth_build_keeps_the_running_release(self):
        self.publish_lightbooth("0.1.0")
        self.publish_lightbooth_repo(["broken"])
        self.run_tool("install", "lightbooth", "0.1.0")
        result = self.run_tool("install", "lightbooth")
        self.assertEqual(result.returncode, 1)
        self.assertIn("building lightbooth", result.stderr)
        self.assertEqual(self.current("lightbooth"), "0.1.0")
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/lightbooth").iterdir()),
                         [".src.git", "0.1.0", "current", "deploy.log"])

    def test_rolls_back_from_a_lightbooth_commit_to_its_release_and_activates_it_again(self):
        self.publish_lightbooth("0.1.0")
        shas = self.publish_lightbooth_repo(["first"])
        self.run_tool("install", "lightbooth", "0.1.0")
        self.run_tool("install", "lightbooth")
        result = self.run_tool("rollback", "lightbooth")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lightbooth_says(), "lightbooth")
        result = self.run_tool("activate", "lightbooth", f"main-{shas[0][:12]}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_tool("status", "lightbooth").stdout,
                         f"lightbooth: main-{shas[0][:12]} (rollback to 0.1.0)\n")

    def test_activates_an_installed_release(self):
        for version in ("2.1.0", "2.2.0", "2.3.0"):
            self.publish_claude(version, binary=version.encode())
            self.run_tool("install", "claude", version)
        result = self.run_tool("activate", "claude", "2.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "bin/claude").read_bytes(), b"2.1.0")

    def test_refuses_to_activate_a_version_that_is_not_installed(self):
        shas = self.publish_wheel_repo("bellhop", ["first"])
        self.run_tool("install", "bellhop")
        result = self.run_tool("activate", "bellhop", "main-0123456789ab")
        self.assertEqual(result.returncode, 1)
        self.assertIn("bellhop main-0123456789ab is not installed", result.stderr)
        self.assertEqual(self.current("bellhop"), f"main-{shas[0][:12]}")

    def test_refuses_to_activate_a_name_outside_the_version_forms(self):
        shas = self.publish_wheel_repo("bellhop", ["first"])
        self.run_tool("install", "bellhop")
        for name in ("../current", "current", "main-XYZ", f"main-{shas[0][:7]}"):
            with self.subTest(name):
                result = self.run_tool("activate", "bellhop", name)
                self.assertEqual(result.returncode, 1)
                self.assertIn("is not an installed version name", result.stderr)
        result = self.run_tool("activate", "claude", "main-0123456789ab")
        self.assertIn("is not an installed version name", result.stderr)

    def test_restores_a_pruned_bellhop_commit_without_switching(self):
        shas = self.publish_wheel_repo("bellhop", ["first", "second"])
        self.run_tool("install", "bellhop", shas[0][:7])
        self.run_tool("install", "bellhop", shas[1][:7])
        shutil.rmtree(self.opt / f"tools/bellhop/main-{shas[0][:12]}")
        result = self.run_tool("restore", "bellhop", shas[0][:7])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"main-{shas[0][:12]} restored (current stays main-{shas[1][:12]})", result.stdout)
        self.assertEqual(self.current("bellhop"), f"main-{shas[1][:12]}")
        self.assertTrue((self.opt / f"tools/bellhop/main-{shas[0][:12]}/bin/bellhop").exists())
        self.assertEqual(self.bellhop_says(), "bellhop second")

    def test_never_prunes_a_pinned_version(self):
        for version in ("2.1.0", "2.2.0", "2.3.0"):
            self.publish_claude(version)
            self.run_tool("install", "claude", version)
        self.age_deploy_log("claude", 3)
        self.publish_claude("2.4.0")
        result = self.run_tool("install", "claude", "2.4.0", "--keep=2.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in (self.opt / "tools/claude").iterdir()),
                         ["2.1.0", "2.2.0", "2.3.0", "2.4.0", "current", "deploy.log", "previous"])

    def test_leaves_the_lock_of_another_deploy_alone(self):
        self.publish_claude("2.1.0")
        self.publish_claude("2.2.0")
        self.run_tool("install", "claude", "2.1.0")
        lock = self.opt / "tools/claude/.lock"
        lock.mkdir()
        result = self.run_tool("install", "claude", "2.2.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("another deploy of claude is running", result.stderr)
        self.assertTrue(lock.exists())

    def test_status_lists_every_tool(self):
        self.assertEqual(self.run_tool("status").stdout.splitlines(), [
            f"{tool}: not deployed"
            for tool in ("loadout", "pratfall", "bellhop", "callboard", "slimemold", "ringleader", "hooklinesinker", "claude", "codex", "pi", "droid", "opencode", "devin", "antigravity",
                         "stagedoor", "lightbooth", "curtaincall", "slimetrail", "cadet")])


if __name__ == "__main__":
    unittest.main()
