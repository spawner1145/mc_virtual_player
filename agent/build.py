"""Compiles UniversalMcAgent.java (zero MC/loader dependencies) into dist/mcvp-agent.jar."""
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src" / "dev" / "mcvp" / "agent" / "UniversalMcAgent.java"
BUILD = ROOT / "build"
CLASSES = BUILD / "classes"
DIST = ROOT / "dist"
AGENT_JAR = DIST / "mcvp-agent.jar"
GROOVY_JAR_OUT = DIST / "groovy-4.0.28.jar"


def find_cached_groovy() -> Path | None:
    gradle_home = Path.home() / ".gradle" / "caches" / "modules-2" / "files-2.1" / "org.apache.groovy" / "groovy"
    if gradle_home.exists():
        for jar in gradle_home.rglob("groovy-*.jar"):
            if not jar.name.endswith(("-sources.jar", "-javadoc.jar")):
                return jar
    return None


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    CLASSES.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    # Compile with Java 17 bytecode compatibility so it runs on MC 1.18~1.21+ JVMs
    cmd = ["javac", "--release", "17", "-encoding", "UTF-8", "-d", str(CLASSES), str(SRC)]
    print("Running:", " ".join(cmd))
    subprocess.check_call(cmd)

    groovy_jar = find_cached_groovy()
    manifest_lines = [
        "Manifest-Version: 1.0",
        "Premain-Class: dev.mcvp.agent.UniversalMcAgent",
        "Agent-Class: dev.mcvp.agent.UniversalMcAgent",
        "Can-Redefine-Classes: false",
        "Can-Retransform-Classes: false",
    ]
    if groovy_jar:
        shutil.copy2(groovy_jar, GROOVY_JAR_OUT)
        manifest_lines.append(f"Class-Path: {GROOVY_JAR_OUT.name}")
        print(f"Copied Groovy runtime: {GROOVY_JAR_OUT}")
    manifest_content = "\r\n".join(manifest_lines) + "\r\n\r\n"

    with zipfile.ZipFile(AGENT_JAR, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/MANIFEST.MF", manifest_content)
        for cls_file in CLASSES.rglob("*.class"):
            arcname = cls_file.relative_to(CLASSES).as_posix()
            zf.write(cls_file, arcname)

    print(f"Built universal agent: {AGENT_JAR} ({AGENT_JAR.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
