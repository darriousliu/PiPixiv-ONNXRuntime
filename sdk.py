"""打包并检查精简 SDK。发布清单只接受同一配置下的四个平台。"""

import argparse
import sys
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
LOCK = json.loads((ROOT / "runtime.json").read_text(encoding="utf-8"))
TAG = f"v{LOCK['ortVersion']}-{LOCK['revision']}"
LIBRARIES = {
    "android-arm64-v8a": "libonnxruntime.so",
    "linux-x86_64": "libonnxruntime.so.1",
    "macos-arm64": "libonnxruntime.dylib",
    "windows-x86_64": "onnxruntime.dll",
}
NOTICES = ("LICENSE", "ThirdPartyNotices.txt")


def archive_name(target):
    return f"ort-{target}.zip"


def verify(target, path):
    required = {"lib/" + LIBRARIES[target], "include/onnxruntime_c_api.h",
                "include/onnxruntime_cxx_api.h", "include/onnxruntime_cxx_inline.h",
                "include/onnxruntime_float16.h", "include/onnxruntime_ep_c_api.h"}
    required.update("notices/onnxruntime-" + n for n in NOTICES)
    if target == "windows-x86_64":
        required.add("lib/onnxruntime.lib")
    with ZipFile(path) as z:
        if z.testzip() or not required.issubset(z.namelist()) or len(set(z.namelist())) != len(z.namelist()):
            raise ValueError(f"{path.name} 缺少必要文件、重复条目或 CRC 不匹配")
        for entry in z.infolist():
            name = entry.filename
            header = name.startswith("include/onnxruntime_") and name.endswith((".h", ".inc")) and name.count("/") == 1
            if entry.file_size == 0 or (name not in required and not header):
                raise ValueError(f"无效 SDK 文件 {name}")


def package(target, src, ort_dir, output, ndk):
    output.mkdir(parents=True, exist_ok=True)
    session = src / "include/onnxruntime/core/session"
    files = {f"include/{p.name}": p for p in session.glob("onnxruntime_*") if p.suffix in (".h", ".inc")}
    files.update({f"notices/onnxruntime-{n}": src / n for n in NOTICES})
    with tempfile.TemporaryDirectory() as tmp:
        lib = Path(tmp) / LIBRARIES[target]
        shutil.copyfile(ort_dir / lib.name.removesuffix(".1"), lib)
        if target == "windows-x86_64":
            files["lib/onnxruntime.lib"] = ort_dir / "onnxruntime.lib"
        elif target == "android-arm64-v8a":
            tools = next((ndk / "toolchains/llvm/prebuilt").glob("*/bin/llvm-strip*")).parent
            subprocess.run([tools / "llvm-strip", "--strip-unneeded", lib], check=True)
            headers = subprocess.check_output([tools / "llvm-readelf", "-h", "-lW", lib], text=True)
            alignments = [int(l.split()[-1], 16) for l in headers.splitlines() if l.strip().startswith("LOAD ")]
            if "AArch64" not in headers or not alignments or min(alignments) < 16384:
                raise ValueError("Android 必须为 arm64-v8a 且满足 16 KiB 对齐")
        elif target == "macos-arm64":
            subprocess.run(["install_name_tool", "-id", "@rpath/" + lib.name, lib], check=True)
            subprocess.run(["strip", "-x", lib], check=True)
            subprocess.run(["codesign", "--force", "--sign", "-", lib], check=True)
        else:
            subprocess.run(["strip", "--strip-unneeded", lib], check=True)
            if f"[{lib.name}]" not in subprocess.check_output(["readelf", "-d", lib], text=True):
                raise ValueError("Linux SONAME 不符合要求")
        if target != "android-arm64-v8a":
            # 在子进程中加载，退出后 Windows 才能释放 DLL 文件锁。
            subprocess.run([sys.executable, str(ROOT / "check_api.py"), lib, LOCK["ortVersion"]], check=True)
        files["lib/" + lib.name] = lib
        path = output / archive_name(target)
        with ZipFile(path, "w") as archive:
            for name, file in sorted(files.items()):
                archive.writestr(ZipInfo(name), file.read_bytes(), compress_type=ZIP_DEFLATED)
        verify(target, path)
        print(path, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())


def manifest(folder):
    archives = {}
    if {p.name for p in folder.glob("*.zip")} != {archive_name(t) for t in LIBRARIES}:
        raise ValueError("制品集合不完整或存在额外 ZIP")
    for target in LIBRARIES:
        path = folder / archive_name(target)
        verify(target, path)
        archives[path.name] = {"sizeBytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    config = (ROOT / "visual.config").read_bytes().replace(b"\r\n", b"\n")
    data = {"schemaVersion": 1, "tag": TAG, "ortVersion": LOCK["ortVersion"],
            "ortCommit": LOCK["ortCommit"], "runtimeConfigSha256": hashlib.sha256(config).hexdigest(),
            "archives": archives}
    (folder / "manifest.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(TAG)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    manifest(parser.parse_args().folder)
