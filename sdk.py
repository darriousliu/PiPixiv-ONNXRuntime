"""打包、校验并安装精简 ONNX Runtime 的 Maven 制品。"""

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
GROUP_ID = "io.github.darriousliu"
REPO_URL = "https://github.com/darriousliu/PiPixiv-ONNXRuntime"
LOCK = json.loads((ROOT / "runtime.json").read_text(encoding="utf-8"))
VERSION = f"{LOCK['ortVersion']}.{LOCK['revision']}"
TAG = f"v{VERSION}"
NOTICES = ("LICENSE", "ThirdPartyNotices.txt")

ARTIFACTS = {
    "pipixiv-onnxruntime-android": {
        "packaging": "aar",
        "name": "PiPixiv ONNX Runtime Android",
        "description": "Minimal ONNX Runtime Android AAR (arm64-v8a) built for PiPixiv.",
    },
    "pipixiv-onnxruntime-jvm": {
        "packaging": "jar",
        "name": "PiPixiv ONNX Runtime JVM",
        "description": "Minimal ONNX Runtime JVM Java bindings built for PiPixiv.",
    },
    "pipixiv-onnxruntime-nativelib-macos-arm64": {
        "packaging": "jar",
        "name": "PiPixiv ONNX Runtime Native Library (macOS arm64)",
        "description": "Minimal ONNX Runtime native libraries for macOS arm64 (osx-aarch64).",
        "target": "macos-arm64",
        "native_dir": "ai/onnxruntime/native/osx-aarch64",
        "ort_lib": "libonnxruntime.dylib",
        "jni_lib": "libonnxruntime4j_jni.dylib",
    },
    "pipixiv-onnxruntime-nativelib-linux-x86_64": {
        "packaging": "jar",
        "name": "PiPixiv ONNX Runtime Native Library (Linux x86_64)",
        "description": "Minimal ONNX Runtime native libraries for Linux x86_64 (linux-x64).",
        "target": "linux-x86_64",
        "native_dir": "ai/onnxruntime/native/linux-x64",
        "ort_lib": "libonnxruntime.so",
        "jni_lib": "libonnxruntime4j_jni.so",
    },
    "pipixiv-onnxruntime-nativelib-windows-x86_64": {
        "packaging": "jar",
        "name": "PiPixiv ONNX Runtime Native Library (Windows x86_64)",
        "description": "Minimal ONNX Runtime native libraries for Windows x86_64 (win-x64).",
        "target": "windows-x86_64",
        "native_dir": "ai/onnxruntime/native/win-x64",
        "ort_lib": "onnxruntime.dll",
        "jni_lib": "onnxruntime4j_jni.dll",
    },
}

TARGET_TO_NATIVELIB = {
    meta["target"]: artifact_id
    for artifact_id, meta in ARTIFACTS.items()
    if "target" in meta
}

ANDROID_MANIFEST = """\
<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="ai.onnxruntime">
    <uses-sdk android:minSdkVersion="26" />
</manifest>
"""

AAR_METADATA = """\
aarFormatVersion=1.0
aarMetadataVersion=1.0
minCompileSdk=1
minCompileSdkExtension=0
minAndroidGradlePluginVersion=7.0.0
"""

PROGUARD_RULES = """\
-keep class ai.onnxruntime.** { *; }
"""


def artifact_filenames(artifact_id):
    packaging = ARTIFACTS[artifact_id]["packaging"]
    base = f"{artifact_id}-{VERSION}"
    return {
        "main": f"{base}.{packaging}",
        "sources": f"{base}-sources.jar",
        "javadoc": f"{base}-javadoc.jar",
        "pom": f"{base}.pom",
    }


def render_manifest(title=None):
    lines = ["Manifest-Version: 1.0"]
    if title:
        lines.append(f"Implementation-Title: {title}")
        lines.append(f"Implementation-Version: {VERSION}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_pom(artifact_id):
    meta = ARTIFACTS[artifact_id]
    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0"
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>
  <groupId>{GROUP_ID}</groupId>
  <artifactId>{artifact_id}</artifactId>
  <version>{VERSION}</version>
  <packaging>{meta['packaging']}</packaging>
  <name>{meta['name']}</name>
  <description>{meta['description']}</description>
  <url>{REPO_URL}</url>
  <licenses>
    <license>
      <name>MIT License</name>
      <url>https://opensource.org/licenses/MIT</url>
    </license>
  </licenses>
  <developers>
    <developer>
      <id>darriousliu</id>
      <name>darriousliu</name>
      <url>https://github.com/darriousliu</url>
    </developer>
  </developers>
  <scm>
    <url>{REPO_URL}</url>
    <connection>scm:git:{REPO_URL}.git</connection>
    <developerConnection>scm:git:ssh://git@github.com/darriousliu/PiPixiv-ONNXRuntime.git</developerConnection>
  </scm>
</project>
"""


def _write_zip_entries(archive, entries):
    for name in sorted(entries):
        value = entries[name]
        data = value.read_bytes() if isinstance(value, Path) else value
        info = ZipInfo(name)
        info.compress_type = ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        archive.writestr(info, data, compress_type=ZIP_DEFLATED)


def write_archive(path, entries):
    with ZipFile(path, "w") as archive:
        _write_zip_entries(archive, entries)


def build_archive_bytes(entries):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        _write_zip_entries(archive, entries)
    return buf.getvalue()


def _notice_entries(src):
    return {f"META-INF/onnxruntime-{name}": src / name for name in NOTICES}


def _collect_dir_entries(root_dir):
    return {
        file.relative_to(root_dir).as_posix(): file
        for file in sorted(root_dir.rglob("*"))
        if file.is_file()
    }


def _prepare_android_libs(ort_src_lib, jni_src_lib, work_dir, ndk):
    ort_lib = work_dir / "libonnxruntime.so"
    jni_lib = work_dir / "libonnxruntime4j_jni.so"
    shutil.copyfile(ort_src_lib, ort_lib)
    shutil.copyfile(jni_src_lib, jni_lib)

    strip_matches = list((ndk / "toolchains/llvm/prebuilt").glob("*/bin/llvm-strip*"))
    if not strip_matches:
        raise FileNotFoundError(f"未在 NDK 中找到 llvm-strip: {ndk}")
    tools = strip_matches[0].parent
    llvm_strip = tools / ("llvm-strip.exe" if sys.platform == "win32" else "llvm-strip")
    llvm_readelf = tools / ("llvm-readelf.exe" if sys.platform == "win32" else "llvm-readelf")

    for lib in (ort_lib, jni_lib):
        subprocess.run([llvm_strip, "--strip-unneeded", lib], check=True)
        elf = subprocess.check_output([llvm_readelf, "-h", "-d", "-lW", lib], text=True)
        alignments = [
            int(line.split()[-1], 16)
            for line in elf.splitlines()
            if line.strip().startswith("LOAD ")
        ]
        if "AArch64" not in elf or not alignments or min(alignments) < 16384:
            raise ValueError(f"{lib.name} 必须为 arm64-v8a 且满足 16 KiB 页对齐")
        if lib == jni_lib and not re.search(r"\(NEEDED\)\s+Shared library:\s+\[libonnxruntime\.so\]", elf):
            raise ValueError("libonnxruntime4j_jni.so 未正确链接 libonnxruntime.so")

    return ort_lib, jni_lib


def _parse_macos_otool_deps(dylib):
    out = subprocess.check_output(["otool", "-L", dylib], text=True)
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ValueError(f"无法解析 {dylib.name} 的 otool -L 输出")
    install_id = lines[1].split(" (", 1)[0]
    deps = [line.split(" (", 1)[0] for line in lines[2:]]
    return install_id, deps


def _verify_macos_minos(dylib, max_minos=(12, 0)):
    out = subprocess.check_output(["otool", "-l", dylib], text=True)
    minos_match = re.search(r"\bminos\s+(\d+)\.(\d+)", out)
    if not minos_match:
        raise ValueError(f"{dylib.name} 缺少 LC_BUILD_VERSION minos 信息")
    minos = (int(minos_match.group(1)), int(minos_match.group(2)))
    if minos > max_minos:
        raise ValueError(f"{dylib.name} 最低系统版本过高: {minos[0]}.{minos[1]}")
    return out


def _prepare_macos_libs(ort_src_lib, jni_src_lib, work_dir):
    ort_lib = work_dir / "libonnxruntime.dylib"
    jni_lib = work_dir / "libonnxruntime4j_jni.dylib"
    shutil.copyfile(ort_src_lib, ort_lib)
    shutil.copyfile(jni_src_lib, jni_lib)

    subprocess.run(["install_name_tool", "-id", "@rpath/libonnxruntime.dylib", ort_lib], check=True)
    subprocess.run(["strip", "-x", ort_lib], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", ort_lib], check=True)

    subprocess.run(["install_name_tool", "-id", "@rpath/libonnxruntime4j_jni.dylib", jni_lib], check=True)
    _, jni_deps = _parse_macos_otool_deps(jni_lib)
    for dep in jni_deps:
        dep_name = Path(dep).name
        if dep_name.startswith("libonnxruntime") and dep_name.endswith(".dylib") and dep != "@rpath/libonnxruntime.dylib":
            subprocess.run(["install_name_tool", "-change", dep, "@rpath/libonnxruntime.dylib", jni_lib], check=True)

    jni_load_cmds = subprocess.check_output(["otool", "-l", jni_lib], text=True)
    if "path @loader_path " not in jni_load_cmds:
        subprocess.run(["install_name_tool", "-add_rpath", "@loader_path", jni_lib], check=True)
    subprocess.run(["strip", "-x", jni_lib], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", jni_lib], check=True)

    # 严格复核安装名、依赖、rpath、最低 macOS 版本与临时签名。
    ort_id, _ = _parse_macos_otool_deps(ort_lib)
    if ort_id != "@rpath/libonnxruntime.dylib":
        raise ValueError(f"libonnxruntime.dylib install_name 异常: {ort_id}")
    jni_id, jni_deps = _parse_macos_otool_deps(jni_lib)
    if jni_id != "@rpath/libonnxruntime4j_jni.dylib":
        raise ValueError(f"libonnxruntime4j_jni.dylib install_name 异常: {jni_id}")
    ort_refs = [d for d in jni_deps if "libonnxruntime" in Path(d).name]
    if ort_refs != ["@rpath/libonnxruntime.dylib"]:
        raise ValueError(f"libonnxruntime4j_jni.dylib 依赖异常: {ort_refs}")

    _verify_macos_minos(ort_lib)
    jni_load_cmds = _verify_macos_minos(jni_lib)
    if "path @loader_path " not in jni_load_cmds:
        raise ValueError("libonnxruntime4j_jni.dylib 缺少 @loader_path rpath")

    subprocess.run(["codesign", "--verify", "--strict", ort_lib], check=True)
    subprocess.run(["codesign", "--verify", "--strict", jni_lib], check=True)
    subprocess.run([sys.executable, str(ROOT / "check_api.py"), ort_lib, LOCK["ortVersion"]], check=True)
    return ort_lib, jni_lib


def _prepare_linux_libs(ort_src_lib, jni_src_lib, work_dir):
    ort_lib = work_dir / "libonnxruntime.so"
    jni_lib = work_dir / "libonnxruntime4j_jni.so"
    shutil.copyfile(ort_src_lib, ort_lib)
    shutil.copyfile(jni_src_lib, jni_lib)

    subprocess.run(["strip", "--strip-unneeded", ort_lib], check=True)
    subprocess.run(["strip", "--strip-unneeded", jni_lib], check=True)

    ort_dyn = subprocess.check_output(["readelf", "-d", ort_lib], text=True)
    soname_match = re.search(r"\(SONAME\)\s+Library soname:\s+\[(libonnxruntime\.so[^\]]*)\]", ort_dyn)
    if not soname_match:
        raise ValueError("Linux libonnxruntime.so 缺少有效的 SONAME")
    soname = soname_match.group(1)

    jni_dyn = subprocess.check_output(["readelf", "-d", jni_lib], text=True)
    if f"[{soname}]" not in jni_dyn:
        raise ValueError(f"Linux libonnxruntime4j_jni.so 未链接 {soname}")
    if not re.search(r"\((?:RUNPATH|RPATH)\)[^\n]*\[\$ORIGIN\]", jni_dyn):
        raise ValueError("Linux libonnxruntime4j_jni.so 缺少 $ORIGIN rpath")

    subprocess.run([sys.executable, str(ROOT / "check_api.py"), ort_lib, LOCK["ortVersion"]], check=True)
    return ort_lib, jni_lib


def _prepare_windows_libs(ort_src_lib, jni_src_lib, work_dir):
    ort_lib = work_dir / "onnxruntime.dll"
    jni_lib = work_dir / "onnxruntime4j_jni.dll"
    shutil.copyfile(ort_src_lib, ort_lib)
    shutil.copyfile(jni_src_lib, jni_lib)
    # 在子进程中加载，退出后 Windows 才能释放 DLL 文件锁。
    subprocess.run([sys.executable, str(ROOT / "check_api.py"), ort_lib, LOCK["ortVersion"]], check=True)
    return ort_lib, jni_lib


def _write_pom_and_print(artifact_id, output):
    names = artifact_filenames(artifact_id)
    pom_path = output / names["pom"]
    pom_path.write_text(render_pom(artifact_id), encoding="utf-8")
    verify_maven_artifact(artifact_id, output)
    for key in ("main", "sources", "javadoc", "pom"):
        file = output / names[key]
        print(file, file.stat().st_size, hashlib.sha256(file.read_bytes()).hexdigest())


def package_maven(target, src, ort_src_lib, jni_src_lib, classes_dir, java_sources, javadoc_dir, output, ndk=None):
    """按目标平台打包并校验对应的 Maven 制品集合。"""
    output.mkdir(parents=True, exist_ok=True)
    notices = _notice_entries(src)
    javadoc_entries = _collect_dir_entries(javadoc_dir)

    with tempfile.TemporaryDirectory(prefix="pipixiv-ort-pkg-") as tmp:
        work_dir = Path(tmp)

        if target == "android-arm64-v8a":
            ort_lib, jni_lib = _prepare_android_libs(ort_src_lib, jni_src_lib, work_dir, ndk)
            artifact_id = "pipixiv-onnxruntime-android"
            names = artifact_filenames(artifact_id)

            class_entries = _collect_dir_entries(classes_dir)
            class_entries["META-INF/MANIFEST.MF"] = render_manifest(artifact_id)
            classes_jar_bytes = build_archive_bytes(class_entries)

            aar_entries = {
                "AndroidManifest.xml": ANDROID_MANIFEST.encode("utf-8"),
                "META-INF/com/android/build/gradle/aar-metadata.properties": AAR_METADATA.encode("utf-8"),
                "R.txt": b"",
                "proguard.txt": PROGUARD_RULES.encode("utf-8"),
                "classes.jar": classes_jar_bytes,
                "jni/arm64-v8a/libonnxruntime.so": ort_lib,
                "jni/arm64-v8a/libonnxruntime4j_jni.so": jni_lib,
                **notices,
            }
            write_archive(output / names["main"], aar_entries)

            sources_entries = {"META-INF/MANIFEST.MF": render_manifest(), **notices, **java_sources}
            write_archive(output / names["sources"], sources_entries)

            doc_entries = {"META-INF/MANIFEST.MF": render_manifest(), **notices, **javadoc_entries}
            write_archive(output / names["javadoc"], doc_entries)

            _write_pom_and_print(artifact_id, output)
            return

        # 桌面平台同时产出纯 Java 绑定包与当前平台本地库包。
        jvm_id = "pipixiv-onnxruntime-jvm"
        jvm_names = artifact_filenames(jvm_id)
        jvm_entries = {
            "META-INF/MANIFEST.MF": render_manifest(jvm_id),
            **notices,
            **_collect_dir_entries(classes_dir),
        }
        write_archive(output / jvm_names["main"], jvm_entries)

        jvm_sources = {"META-INF/MANIFEST.MF": render_manifest(), **notices, **java_sources}
        write_archive(output / jvm_names["sources"], jvm_sources)

        jvm_javadoc = {"META-INF/MANIFEST.MF": render_manifest(), **notices, **javadoc_entries}
        write_archive(output / jvm_names["javadoc"], jvm_javadoc)
        _write_pom_and_print(jvm_id, output)

        native_id = TARGET_TO_NATIVELIB[target]
        native_meta = ARTIFACTS[native_id]
        native_names = artifact_filenames(native_id)

        if target == "macos-arm64":
            ort_lib, jni_lib = _prepare_macos_libs(ort_src_lib, jni_src_lib, work_dir)
        elif target == "linux-x86_64":
            ort_lib, jni_lib = _prepare_linux_libs(ort_src_lib, jni_src_lib, work_dir)
        elif target == "windows-x86_64":
            ort_lib, jni_lib = _prepare_windows_libs(ort_src_lib, jni_src_lib, work_dir)
        else:
            raise ValueError(f"不支持的目标平台: {target}")

        native_dir = native_meta["native_dir"]
        native_entries = {
            "META-INF/MANIFEST.MF": render_manifest(native_id),
            f"{native_dir}/{native_meta['ort_lib']}": ort_lib,
            f"{native_dir}/{native_meta['jni_lib']}": jni_lib,
            **notices,
        }
        write_archive(output / native_names["main"], native_entries)

        readme_bytes = (
            f"{native_meta['name']} ({VERSION})\n"
            f"Built from ONNX Runtime {LOCK['ortVersion']} ({LOCK['ortCommit']}).\n"
            f"Source repository: {REPO_URL}\n"
        ).encode("utf-8")
        native_doc_html = (
            "<!DOCTYPE html>\n"
            "<html lang=\"en\"><head><meta charset=\"UTF-8\">"
            f"<title>{native_meta['name']} {VERSION}</title></head>\n"
            f"<body><h1>{native_meta['name']}</h1>"
            f"<p>{native_meta['description']}</p>"
            f"<p>See <code>{GROUP_ID}:pipixiv-onnxruntime-jvm:{VERSION}</code> for Java API documentation.</p>"
            "</body></html>\n"
        ).encode("utf-8")

        write_archive(
            output / native_names["sources"],
            {"META-INF/MANIFEST.MF": render_manifest(), "README.txt": readme_bytes, **notices},
        )
        write_archive(
            output / native_names["javadoc"],
            {"META-INF/MANIFEST.MF": render_manifest(), "index.html": native_doc_html, **notices},
        )
        _write_pom_and_print(native_id, output)


def _check_zip_common(path, allow_empty=()):
    with ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError(f"{path.name} CRC 校验失败")
        names = archive.namelist()
        if len(set(names)) != len(names):
            raise ValueError(f"{path.name} 包含重复条目")
        for info in archive.infolist():
            if not info.is_dir() and info.file_size == 0 and info.filename not in allow_empty:
                raise ValueError(f"{path.name} 包含空文件: {info.filename}")
        return set(names)


def _verify_pom(artifact_id, pom_path):
    meta = ARTIFACTS[artifact_id]
    tree = ET.parse(pom_path)
    root = tree.getroot()
    ns = {"m": "http://maven.apache.org/POM/4.0.0"}

    def text_of(tag):
        elem = root.find(f"m:{tag}", ns)
        return elem.text.strip() if elem is not None and elem.text else ""

    if text_of("modelVersion") != "4.0.0":
        raise ValueError(f"{pom_path.name} modelVersion 异常")
    if text_of("groupId") != GROUP_ID:
        raise ValueError(f"{pom_path.name} groupId 异常")
    if text_of("artifactId") != artifact_id:
        raise ValueError(f"{pom_path.name} artifactId 异常")
    if text_of("version") != VERSION:
        raise ValueError(f"{pom_path.name} version 异常")
    if text_of("packaging") != meta["packaging"]:
        raise ValueError(f"{pom_path.name} packaging 异常")
    for required in ("name", "description", "url"):
        if not text_of(required):
            raise ValueError(f"{pom_path.name} 缺少 {required}")
    for section in ("licenses", "developers", "scm"):
        if root.find(f"m:{section}", ns) is None:
            raise ValueError(f"{pom_path.name} 缺少 {section}")
    if root.find("m:dependencies", ns) is not None:
        raise ValueError(f"{pom_path.name} 不应包含额外 dependencies")


def verify_maven_artifact(artifact_id, folder):
    """校验单个 Maven 坐标的 4 个文件及其内部内容。"""
    if artifact_id not in ARTIFACTS:
        raise ValueError(f"未知制品坐标: {artifact_id}")
    meta = ARTIFACTS[artifact_id]
    names = artifact_filenames(artifact_id)
    for key, filename in names.items():
        file = folder / filename
        if not file.is_file() or file.stat().st_size == 0:
            raise ValueError(f"缺少或为空的制品文件: {filename}")

    _verify_pom(artifact_id, folder / names["pom"])

    notice_paths = {f"META-INF/onnxruntime-{n}" for n in NOTICES}
    sources_entries = _check_zip_common(folder / names["sources"])
    javadoc_entries = _check_zip_common(folder / names["javadoc"])
    for archive_name, entries in ((names["sources"], sources_entries), (names["javadoc"], javadoc_entries)):
        if not ({"META-INF/MANIFEST.MF"} | notice_paths).issubset(entries):
            raise ValueError(f"{archive_name} 缺少 MANIFEST 或许可声明")

    main_path = folder / names["main"]
    if artifact_id == "pipixiv-onnxruntime-android":
        expected = {
            "AndroidManifest.xml",
            "META-INF/com/android/build/gradle/aar-metadata.properties",
            "R.txt",
            "proguard.txt",
            "classes.jar",
            "jni/arm64-v8a/libonnxruntime.so",
            "jni/arm64-v8a/libonnxruntime4j_jni.so",
            *notice_paths,
        }
        entries = _check_zip_common(main_path, allow_empty=("R.txt",))
        if entries != expected:
            raise ValueError(f"{main_path.name} 文件集合异常: 多余={entries - expected}, 缺少={expected - entries}")
        with ZipFile(main_path) as aar:
            manifest_xml = aar.read("AndroidManifest.xml").decode("utf-8")
            if 'package="ai.onnxruntime"' not in manifest_xml or 'android:minSdkVersion="26"' not in manifest_xml:
                raise ValueError("AndroidManifest.xml 缺少包名或 minSdkVersion=26")
            if "TelemetryInitializer" in manifest_xml:
                raise ValueError("AndroidManifest.xml 不应包含 TelemetryInitializer")
            proguard = aar.read("proguard.txt").decode("utf-8")
            if "-keep class ai.onnxruntime.**" not in proguard:
                raise ValueError("proguard.txt 规则不符合要求")
            classes_bytes = aar.read("classes.jar")
            with ZipFile(io.BytesIO(classes_bytes)) as classes_jar:
                if classes_jar.testzip() is not None:
                    raise ValueError("AAR 内 classes.jar CRC 校验失败")
                class_names = set(classes_jar.namelist())
                required_classes = {
                    "ai/onnxruntime/OnnxRuntime.class",
                    "ai/onnxruntime/OrtEnvironment.class",
                    "ai/onnxruntime/OrtSession.class",
                    "ai/onnxruntime/platform/Fp16Conversions.class",
                }
                if not required_classes.issubset(class_names):
                    raise ValueError("AAR 内 classes.jar 缺少核心类文件")
                if any("TelemetryInitializer" in n for n in class_names):
                    raise ValueError("AAR 内 classes.jar 不应包含 TelemetryInitializer")
        if "ai/onnxruntime/OrtEnvironment.java" not in sources_entries:
            raise ValueError(f"{names['sources']} 缺少 Java 源码")
        if any("TelemetryInitializer" in n for n in sources_entries):
            raise ValueError(f"{names['sources']} 不应包含 TelemetryInitializer")
        if "index.html" not in javadoc_entries:
            raise ValueError(f"{names['javadoc']} 缺少 index.html")
        return

    if artifact_id == "pipixiv-onnxruntime-jvm":
        entries = _check_zip_common(main_path)
        required_entries = {
            "META-INF/MANIFEST.MF",
            "ai/onnxruntime/OnnxRuntime.class",
            "ai/onnxruntime/OrtEnvironment.class",
            "ai/onnxruntime/OrtSession.class",
            "ai/onnxruntime/platform/Fp16Conversions.class",
            *notice_paths,
        }
        if not required_entries.issubset(entries):
            raise ValueError(f"{main_path.name} 缺少核心类文件或声明文件")
        if any(n.startswith("ai/onnxruntime/native/") for n in entries):
            raise ValueError(f"{main_path.name} 不应内嵌本地库")
        if any("TelemetryInitializer" in n for n in entries):
            raise ValueError(f"{main_path.name} 不应包含 TelemetryInitializer")
        with ZipFile(main_path) as jar:
            manifest_text = jar.read("META-INF/MANIFEST.MF").decode("utf-8")
            if f"Implementation-Title: {artifact_id}" not in manifest_text:
                raise ValueError(f"{main_path.name} MANIFEST 缺少 Implementation-Title")
            if f"Implementation-Version: {VERSION}" not in manifest_text:
                raise ValueError(f"{main_path.name} MANIFEST 缺少 Implementation-Version")
        if "ai/onnxruntime/OrtEnvironment.java" not in sources_entries:
            raise ValueError(f"{names['sources']} 缺少 Java 源码")
        if "index.html" not in javadoc_entries:
            raise ValueError(f"{names['javadoc']} 缺少 index.html")
        return

    # 平台 nativelib JAR
    native_dir = meta["native_dir"]
    expected = {
        "META-INF/MANIFEST.MF",
        f"{native_dir}/{meta['ort_lib']}",
        f"{native_dir}/{meta['jni_lib']}",
        *notice_paths,
    }
    entries = _check_zip_common(main_path)
    if entries != expected:
        raise ValueError(f"{main_path.name} 文件集合异常: 多余={entries - expected}, 缺少={expected - entries}")


def verify_all(folder, write_manifest=True):
    """校验 5 个 Maven 坐标全部齐全且无多余制品，并生成 manifest.json。"""
    folder = Path(folder).resolve()
    expected_files = set()
    artifacts_manifest = {}

    for artifact_id, meta in ARTIFACTS.items():
        verify_maven_artifact(artifact_id, folder)
        names = artifact_filenames(artifact_id)
        files_info = {}
        for filename in names.values():
            expected_files.add(filename)
            path = folder / filename
            files_info[filename] = {
                "sizeBytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        artifacts_manifest[artifact_id] = {
            "packaging": meta["packaging"],
            "files": files_info,
        }

    actual_files = {
        p.name for p in folder.iterdir()
        if p.is_file() and p.suffix in (".aar", ".jar", ".pom")
    }
    if actual_files != expected_files:
        raise ValueError(
            f"制品集合不完整或存在多余文件: 多余={actual_files - expected_files}, 缺少={expected_files - actual_files}"
        )

    config = (ROOT / "visual.config").read_bytes().replace(b"\r\n", b"\n")
    data = {
        "schemaVersion": 2,
        "groupId": GROUP_ID,
        "version": VERSION,
        "tag": TAG,
        "ortVersion": LOCK["ortVersion"],
        "ortCommit": LOCK["ortCommit"],
        "runtimeConfigSha256": hashlib.sha256(config).hexdigest(),
        "artifacts": artifacts_manifest,
    }
    if write_manifest:
        (folder / "manifest.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(TAG)
    return data


def _write_local_metadata(artifact_dir, artifact_id):
    metadata_path = artifact_dir / "maven-metadata-local.xml"
    versions = []
    if metadata_path.is_file():
        try:
            tree = ET.parse(metadata_path)
            for elem in tree.findall("./versioning/versions/version"):
                if elem.text and elem.text.strip() not in versions:
                    versions.append(elem.text.strip())
        except ET.ParseError:
            versions = []
    if VERSION not in versions:
        versions.append(VERSION)
    updated = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    version_lines = "\n".join(f"      <version>{v}</version>" for v in versions)
    xml = f"""\
<?xml version="1.0" encoding="UTF-8"?>
<metadata>
  <groupId>{GROUP_ID}</groupId>
  <artifactId>{artifact_id}</artifactId>
  <versioning>
    <release>{VERSION}</release>
    <versions>
{version_lines}
    </versions>
    <lastUpdated>{updated}</lastUpdated>
  </versioning>
</metadata>
"""
    metadata_path.write_text(xml, encoding="utf-8")


def publish_local(folder, repo=None):
    """校验并将目录中已构建的 Maven 制品安装到本地 mavenLocal (~/.m2/repository)。"""
    folder = Path(folder).resolve()
    repo_root = (Path(repo) if repo else Path.home() / ".m2/repository").resolve()
    group_path = Path(*GROUP_ID.split("."))

    present = [
        artifact_id
        for artifact_id in ARTIFACTS
        if (folder / artifact_filenames(artifact_id)["pom"]).is_file()
    ]
    if not present:
        raise ValueError(f"在 {folder} 中未找到可安装的 Maven 制品")

    for artifact_id in present:
        verify_maven_artifact(artifact_id, folder)
        artifact_dir = repo_root / group_path / artifact_id
        version_dir = artifact_dir / VERSION
        version_dir.mkdir(parents=True, exist_ok=True)
        names = artifact_filenames(artifact_id)
        for filename in names.values():
            shutil.copyfile(folder / filename, version_dir / filename)
        _write_local_metadata(artifact_dir, artifact_id)
        print(f"已安装 {GROUP_ID}:{artifact_id}:{VERSION} -> {version_dir}")

    return present


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser("verify", help="校验 5 个 Maven 坐标并生成 manifest.json")
    verify_parser.add_argument("folder", type=Path, help="包含全部 5 个坐标制品的目录")

    local_parser = subparsers.add_parser("publish-local", help="将已构建的制品安装到 ~/.m2/repository")
    local_parser.add_argument("folder", type=Path, help="包含已构建制品的目录")
    local_parser.add_argument("--repo", type=Path, default=None, help="自定义 Maven 本地仓库路径（默认 ~/.m2/repository）")

    args = parser.parse_args()
    if args.command == "verify":
        verify_all(args.folder)
    elif args.command == "publish-local":
        publish_local(args.folder, args.repo)


if __name__ == "__main__":
    main()
