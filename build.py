"""从锁定的 ORT 源码构建精简运行库、Java 绑定和 JNI 桥接，并打包为 Maven 制品。"""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from check_java import jdk_tool, run_check
from sdk import (
    LOCK,
    TARGET_TO_NATIVELIB,
    VERSION,
    artifact_filenames,
    package_maven,
)

ROOT = Path(__file__).resolve().parent
COMMIT = LOCK["ortCommit"]
TAG = "v" + LOCK["ortVersion"]
WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
CONFIG = "MinSizeRel"


def run(*args, cwd=None):
    subprocess.run([str(arg) for arg in args], cwd=cwd, check=True)


def source(cache):
    checkout = cache / ("ort-" + COMMIT[:8])
    if not checkout.exists():
        run(
            "git",
            "clone",
            "--depth",
            "1",
            "--branch",
            TAG,
            "--single-branch",
            "https://github.com/microsoft/onnxruntime.git",
            checkout,
        )
    revision = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip()
    if revision != COMMIT:
        raise ValueError("ONNX Runtime 源码版本不匹配")
    return checkout


def toolchain(cache):
    env = cache / "python"
    exe = env / ("Scripts/python.exe" if WINDOWS else "bin/python")
    if not exe.exists():
        run(sys.executable, "-m", "venv", env)
    requirements = ROOT / "requirements.txt"
    marker = env / "vision-requirements.txt"
    if not marker.exists() or marker.read_bytes() != requirements.read_bytes():
        run(exe, "-m", "pip", "install", "--disable-pip-version-check", "--require-hashes", "-r", requirements)
        shutil.copyfile(requirements, marker)
    os.environ["PATH"] = str(exe.parent) + os.pathsep + os.environ["PATH"]
    return exe


def detect_vs_generator():
    # 使用当前运行器实际安装的 Visual Studio，兼容 2022 与 2026。
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    vs = subprocess.check_output(
        [
            vswhere,
            "-latest",
            "-products",
            "*",
            "-requires",
            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
            "-property",
            "installationVersion",
        ],
        text=True,
    ).strip()
    return "Visual Studio 18 2026" if vs.startswith("18.") else "Visual Studio 17 2022"


def collect_java_sources(src, android):
    """收集上游 ORT 的公共 Java 源码与对应平台实现，严格排除 android-telemetry。"""
    common_root = src / "java/src/main/java"
    platform_root = src / ("java/src/main/android" if android else "java/src/main/jvm")
    sources = {}
    for root in (common_root, platform_root):
        base = root / "ai/onnxruntime"
        if not base.is_dir():
            raise FileNotFoundError(f"未找到 ORT Java 源码目录: {base}")
        for java_file in sorted(base.rglob("*.java")):
            rel = java_file.relative_to(root).as_posix()
            if "TelemetryInitializer" in rel:
                raise ValueError(f"不应包含遥测源码: {rel}")
            if rel in sources:
                raise ValueError(f"Java 源码路径重复: {rel}")
            sources[rel] = java_file
    if not sources:
        raise ValueError("未收集到任何 ORT Java 源码")
    return sources


def compile_java_and_javadoc(java_sources, work_dir, artifact_label):
    classes_dir = work_dir / "classes"
    jni_headers_dir = work_dir / "headers"
    javadoc_dir = work_dir / "javadoc"
    classes_dir.mkdir(parents=True, exist_ok=True)
    jni_headers_dir.mkdir(parents=True, exist_ok=True)
    javadoc_dir.mkdir(parents=True, exist_ok=True)

    argfile = work_dir / "java-sources.txt"
    argfile.write_text(
        "\n".join(f'"{path.as_posix()}"' for _, path in sorted(java_sources.items())) + "\n",
        encoding="utf-8",
    )

    javac = jdk_tool("javac")
    run(
        javac,
        "--release",
        "17",
        "-encoding",
        "UTF-8",
        "-h",
        jni_headers_dir,
        "-d",
        classes_dir,
        f"@{argfile}",
    )
    if not (jni_headers_dir / "ai_onnxruntime_OnnxRuntime.h").is_file():
        raise RuntimeError("javac 未生成预期的 JNI 头文件 ai_onnxruntime_OnnxRuntime.h")

    javadoc = jdk_tool("javadoc")
    doc_proc = subprocess.run(
        [
            javadoc,
            "--release",
            "17",
            "-encoding",
            "UTF-8",
            "-charset",
            "UTF-8",
            "-docencoding",
            "UTF-8",
            "-Xdoclint:none",
            "-quiet",
            "-d",
            str(javadoc_dir),
            f"@{argfile}",
        ],
        check=False,
    )
    if doc_proc.returncode != 0 or not (javadoc_dir / "index.html").is_file():
        # 若上游文档在个别 JDK 上触发非致命文档错误，保底生成有效 HTML 以满足 Maven Central 要求。
        print(f"警告: javadoc 返回码 {doc_proc.returncode}，使用保底说明页", file=sys.stderr)
        shutil.rmtree(javadoc_dir, ignore_errors=True)
        javadoc_dir.mkdir(parents=True, exist_ok=True)
        (javadoc_dir / "index.html").write_text(
            "<!DOCTYPE html>\n"
            "<html lang=\"en\"><head><meta charset=\"UTF-8\">"
            f"<title>{artifact_label} {VERSION}</title></head>\n"
            f"<body><h1>{artifact_label} {VERSION}</h1>"
            f"<p>ONNX Runtime {LOCK['ortVersion']} Java bindings for PiPixiv.</p>"
            "</body></html>\n",
            encoding="utf-8",
        )

    return classes_dir, jni_headers_dir, javadoc_dir


def build_jni(target, src, ort_config_dir, raw_ort_lib, ort_bin_dir, jni_headers_dir, work_dir, generator, jobs, ndk, arch):
    jni_build_dir = work_dir / "jni"
    android = target == "android-arm64-v8a"
    win = target == "windows-x86_64"
    mac = target == "macos-arm64"

    cmake_args = [
        "cmake",
        "-S",
        (ROOT / "jni").as_posix(),
        "-B",
        jni_build_dir.as_posix(),
        f"-DORT_SRC={src.as_posix()}",
        f"-DORT_BUILD_CONFIG_DIR={ort_config_dir.as_posix()}",
        f"-DJNI_HEADERS_DIR={jni_headers_dir.as_posix()}",
    ]
    if win:
        cmake_args += [
            "-G",
            generator,
            "-A",
            "x64",
            f"-DORT_IMPORT_LIB={(ort_bin_dir / 'onnxruntime.lib').as_posix()}",
        ]
    else:
        cmake_args += [
            "-G",
            "Ninja",
            f"-DCMAKE_BUILD_TYPE={CONFIG}",
            f"-DORT_LIBRARY={raw_ort_lib.as_posix()}",
        ]
        if android:
            cmake_args += [
                f"-DCMAKE_TOOLCHAIN_FILE={(ndk / 'build/cmake/android.toolchain.cmake').as_posix()}",
                "-DANDROID_PLATFORM=android-26",
                f"-DANDROID_ABI={arch}",
                "-DANDROID_STL=none",
            ]
        elif mac:
            os.environ["MACOSX_DEPLOYMENT_TARGET"] = "12.0"
            cmake_args += [
                "-DCMAKE_OSX_DEPLOYMENT_TARGET=12.0",
                f"-DCMAKE_OSX_ARCHITECTURES={arch}",
            ]

    run(*cmake_args)
    run("cmake", "--build", jni_build_dir, "--config", CONFIG, "--parallel", jobs)

    if win:
        jni_lib = jni_build_dir / CONFIG / "onnxruntime4j_jni.dll"
    elif mac:
        jni_lib = jni_build_dir / "libonnxruntime4j_jni.dylib"
    else:
        jni_lib = jni_build_dir / "libonnxruntime4j_jni.so"
    if not jni_lib.is_file():
        raise FileNotFoundError(f"JNI 构建未产出预期库文件: {jni_lib}")
    return jni_lib


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["android", "desktop"])
    parser.add_argument("--cache", type=Path, default=ROOT / "build")
    parser.add_argument("--output", type=Path, default=ROOT / "build/output")
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--ndk", type=Path)
    parser.add_argument(
        "--reuse-ort",
        action="store_true",
        help="若缓存中已存在对应平台的 libonnxruntime 与 onnxruntime_config.h，则复用它们跳过 ORT 重编",
    )
    args = parser.parse_args()

    android = args.target == "android"
    win = WINDOWS and not android
    mac = MAC and not android
    if android and (not args.ndk or not args.sdk):
        parser.error("Android 构建需要 --sdk 和 --ndk")

    cache = args.cache.resolve()
    output = args.output.resolve()
    arch = "arm64-v8a" if android else platform.machine().lower()
    if not android and arch not in (("arm64",) if mac else ("amd64", "x86_64")):
        raise ValueError(f"不支持的桌面架构 {arch}")
    target = (
        "android-arm64-v8a"
        if android
        else ("windows-x86_64" if win else "macos-arm64" if mac else "linux-x86_64")
    )

    build = cache / (args.target + "-" + arch)
    ort_build_dir = build / "ort"
    ort_config_dir = ort_build_dir / CONFIG
    ort_bin_dir = (ort_config_dir / CONFIG) if win else ort_config_dir
    raw_ort_name = (
        "onnxruntime.dll"
        if win
        else ("libonnxruntime.dylib" if mac else "libonnxruntime.so")
    )
    raw_ort_lib = ort_bin_dir / raw_ort_name

    reusable = (
        args.reuse_ort
        and raw_ort_lib.is_file()
        and (ort_config_dir / "onnxruntime_config.h").is_file()
        and (not win or (ort_bin_dir / "onnxruntime.lib").is_file())
    )

    if not reusable:
        cache.mkdir(exist_ok=True, parents=True)
    src = source(cache)
    if (src / "VERSION_NUMBER").read_text(encoding="utf-8").strip() != LOCK["ortVersion"]:
        raise ValueError("ORT 源码版本号与锁定版本不一致")

    generator = detect_vs_generator() if win else "Ninja"
    jobs = os.environ.get("PIPIXIV_VISION_JOBS", str(min(os.cpu_count() or 2, 8)))

    if reusable:
        print(f"复用缓存中的精简 ORT 运行库: {raw_ort_lib}")
        venv_bin = cache / "python" / ("Scripts" if WINDOWS else "bin")
        if venv_bin.is_dir():
            os.environ["PATH"] = str(venv_bin) + os.pathsep + os.environ["PATH"]
    else:
        python = toolchain(cache)
        flags = [
            "--config",
            CONFIG,
            "--update",
            "--build",
            "--parallel",
            jobs,
            "--targets",
            "onnxruntime",
            "--skip_tests",
            "--skip_submodule_sync",
            "--skip_pip_install",
            "--cmake_generator",
            generator,
            "--build_shared_lib",
            "--minimal_build",
            "--include_ops_by_config",
            ROOT / "visual.config",
            "--enable_reduced_operator_type_support",
            "--disable_ml_ops",
            "--disable_generation_ops",
            "--disable_rtti",
            "--no_telemetry",
            "--build_dir",
            ort_build_dir,
        ]
        defines = [
            "onnxruntime_BUILD_UNIT_TESTS=OFF",
            "CMAKE_POLICY_VERSION_MINIMUM=3.5",
            "onnxruntime_USE_KLEIDIAI=OFF",
        ]
        if android:
            flags += [
                "--android",
                "--android_abi",
                arch,
                "--android_api",
                "26",
                "--android_sdk_path",
                args.sdk,
                "--android_ndk_path",
                args.ndk,
            ]
            defines += ["CMAKE_SHARED_LINKER_FLAGS=-Wl,-z,max-page-size=16384"]
        elif mac:
            os.environ["MACOSX_DEPLOYMENT_TARGET"] = "12.0"
            defines += ["CMAKE_OSX_DEPLOYMENT_TARGET=12.0", f"CMAKE_OSX_ARCHITECTURES={arch}"]
        run(python, src / "tools/ci_build/build.py", *flags, "--cmake_extra_defines", *defines, cwd=src)

    # 中间编译目录放在输出目录旁，避免复用外部缓存时污染缓存目录。
    work_dir = output.parent / f"work-{target}"
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    java_sources = collect_java_sources(src, android)
    artifact_label = "pipixiv-onnxruntime-android" if android else "pipixiv-onnxruntime-jvm"
    classes_dir, jni_headers_dir, javadoc_dir = compile_java_and_javadoc(java_sources, work_dir, artifact_label)

    jni_lib = build_jni(
        target=target,
        src=src,
        ort_config_dir=ort_config_dir,
        raw_ort_lib=raw_ort_lib,
        ort_bin_dir=ort_bin_dir,
        jni_headers_dir=jni_headers_dir,
        work_dir=work_dir,
        generator=generator,
        jobs=jobs,
        ndk=args.ndk.resolve() if args.ndk else None,
        arch=arch,
    )

    package_maven(
        target=target,
        src=src,
        ort_src_lib=raw_ort_lib,
        jni_src_lib=jni_lib,
        classes_dir=classes_dir,
        java_sources=java_sources,
        javadoc_dir=javadoc_dir,
        output=output,
        ndk=args.ndk.resolve() if args.ndk else None,
    )

    if not android:
        jvm_jar = output / artifact_filenames("pipixiv-onnxruntime-jvm")["main"]
        native_jar = output / artifact_filenames(TARGET_TO_NATIVELIB[target])["main"]
        run_check(jvm_jar, native_jar, LOCK["ortVersion"])


if __name__ == "__main__":
    main()
