"""Compile the exported adapter against the locally cached Forge 1.20.1 API."""
from __future__ import annotations

import shutil
import subprocess
import sys
import json
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(root))
from ctm_painter.exporter import forge_package_name
cache = Path.home() / ".gradle" / "caches"
mapped = list((cache / "forge_gradle" / "minecraft_user_repo").rglob("forge-1.20.1-*_mapped_official_1.20.1.jar"))
if not mapped:
    raise SystemExit("Local Forge 1.20.1 mapped jar not found")
target = root / "验证" / "forge"
java_package = forge_package_name("examplemod")
source = target / "src" / Path(*java_package.split(".")) / "ConnectedTextureModels.java"
source.parent.mkdir(parents=True, exist_ok=True)
source.write_text((root / "ctm_painter" / "forge" / "ConnectedTextureModels.java.template")
                  .read_text(encoding="utf-8").replace("__MOD_ID__", "examplemod")
                  .replace("__JAVA_PACKAGE__", java_package), encoding="utf-8")
jars = [mapped[0], *(cache / "modules-2" / "files-2.1").rglob("*.jar")]
classpath = ";".join(str(path).replace("\\", "/") for path in jars)
arguments = ["--release", "17", "-encoding", "UTF-8", "-proc:none", "-classpath", classpath,
             "-d", str(target / "classes"), str(source), str(root / "tests" / "forge" / "SpatialBlockingCheck.java")]
argfile = target / "javac.args"
argfile.write_text("\n".join('"' + argument.replace("\\", "/") + '"' for argument in arguments), encoding="utf-8")
result = subprocess.run([shutil.which("javac") or "javac", "-J-Dfile.encoding=UTF-8", "@" + str(argfile)], capture_output=True)
log = result.stdout.decode("utf-8", errors="replace") + result.stderr.decode("utf-8", errors="replace")
(target / "compile.log").write_text(log, encoding="utf-8")
print(log)
print("Forge adapter compilation", "PASS" if result.returncode == 0 else "FAIL")
if result.returncode == 0:
    # Pin Minecraft's runtime library versions ahead of other cached tool jars.
    version = json.loads((cache / "forge_gradle" / "minecraft_repo" / "versions" / "1.20.1" / "version.json").read_text())
    runtime_jars = [mapped[0], cache / "forge_gradle" / "minecraft_repo" / "versions" / "1.20.1" / "client-extra.jar"]
    for library in version["libraries"]:
        group, artifact, release = library["name"].split(":")[:3]
        library_cache = cache / "modules-2" / "files-2.1" / group / artifact / release
        runtime_jars.extend(library_cache.rglob(f"{artifact}-{release}.jar"))
    runtime_classpath = ";".join(str(path).replace("\\", "/") for path in dict.fromkeys([*runtime_jars, *jars]))
    runtime_arguments = ["-Dfile.encoding=UTF-8", "-cp", "classes;" + runtime_classpath,
                         "SpatialBlockingCheck", java_package + ".ConnectedTextureModels"]
    runtime_argfile = target / "java.args"
    runtime_argfile.write_text("\n".join('"' + argument.replace("\\", "/") + '"' for argument in runtime_arguments), encoding="utf-8")
    runtime = subprocess.run([shutil.which("java") or "java", "@java.args"], cwd=target, capture_output=True)
    runtime_log = runtime.stdout.decode("utf-8", errors="replace") + runtime.stderr.decode("utf-8", errors="replace")
    (target / "runtime.log").write_text(runtime_log, encoding="utf-8")
    print(runtime_log)
    raise SystemExit(runtime.returncode)
raise SystemExit(result.returncode)
