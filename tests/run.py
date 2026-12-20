"""Run the CLI checks with isolated configuration and a disposable project."""
import os
import subprocess
import tempfile
from pathlib import Path


with tempfile.TemporaryDirectory(prefix="mnrh-tests-") as directory:
    home = Path(directory).resolve()
    sdk = home / "Library/Android/sdk"
    dev = home / "Developer"
    project = dev / "sample"
    for folder in (sdk / "build-tools/36.0.0", home / ".gradle", project / "gradle/wrapper"):
        folder.mkdir(parents=True)
    env = dict(os.environ, HOME=str(home), MNRH_PROJECTS=str(dev), ANDROID_HOME=str(sdk),
               ANDROID_SDK_ROOT=str(sdk), HOMEBREW_NO_AUTO_UPDATE="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPYCACHEPREFIX=str(home / "pycache"), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_CACHE_HOME=str(home / ".cache"), XDG_STATE_HOME=str(home / ".state"),
               MNRH_AGENTMEISTER="/nonexistent")
    subprocess.run(["git", "init", "-q", str(project)], env=env, check=True)
    (project / "gradle/libs.versions.toml").write_text('kotlin = "1.9.0"\n')
    (project / "gradle/wrapper/gradle-wrapper.properties").write_text(
        "distributionUrl=https://services.gradle.org/distributions/gradle-8.0-bin.zip\n")
    raise SystemExit(subprocess.run(["make", "test-local"], env=env, stdin=subprocess.DEVNULL).returncode)
