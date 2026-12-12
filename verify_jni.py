"""从汇总制品编译真实 PiPixiv JNI，并确认链接与动态加载。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from sdk import LIBRARIES, ROOT, TAG, archive_name, verify

target = sys.argv[1]
android = target == "android-arm64-v8a"
windows = target == "windows-x86_64"
app = ROOT / "app/native/manga-vision"
output = ROOT / "output"
sdk = ROOT / "build/sdk"
build = ROOT / "build/jni"
lock = json.loads((output / "manifest.json").read_text())
config = (app / "visual.config").read_bytes().replace(b"\r\n", b"\n")
if lock["tag"] != TAG or lock["runtimeConfigSha256"] != hashlib.sha256(config).hexdigest():
    raise ValueError("版本或精简算子不匹配")
path = output / archive_name(target)
entry = lock["archives"][path.name]
if entry["sizeBytes"] != path.stat().st_size or entry["sha256"] != hashlib.sha256(path.read_bytes()).hexdigest():
    raise ValueError("ZIP 校验失败")
verify(target, path)
with ZipFile(path) as z:
    z.extractall(sdk)
runtime = sdk / "lib" / LIBRARIES[target]
flags = ["-DCMAKE_BUILD_TYPE=MinSizeRel", f"-DORT_LIBRARY={runtime}", f"-DORT_INCLUDE={sdk / 'include'}"]
if android:
    ndk = Path(os.environ["ANDROID_HOME"]) / "ndk/28.2.13676358"
    flags += [f"-DCMAKE_TOOLCHAIN_FILE={ndk}/build/cmake/android.toolchain.cmake",
              "-DANDROID_PLATFORM=android-26", "-DANDROID_ABI=arm64-v8a", "-DANDROID_STL=c++_static"]
if windows:
    flags += ["-A", "x64", f"-DORT_IMPORT_LIB={sdk / 'lib/onnxruntime.lib'}"]
else:
    flags += ["-G", "Ninja"]
subprocess.run(["cmake", "-S", app, "-B", build, *flags], check=True)
subprocess.run(["cmake", "--build", build, "--config", "MinSizeRel"], check=True)
if android:
    readelf = next(ndk.glob("toolchains/llvm/prebuilt/*/bin/llvm-readelf"))
    for lib in (runtime, build / "libpipixiv_vision.so"):
        elf = subprocess.check_output([readelf, "-d", "-lW", lib], text=True)
        align = [int(l.split()[-1], 16) for l in elf.splitlines() if l.strip().startswith("LOAD ")]
        if "libonnxruntime.so" not in elf or not align or min(align) < 16384:
            raise RuntimeError(f"{lib} 链接或页对齐不符合要求")
else:
    import ctypes
    if windows:
        bridge = build / "MinSizeRel/pipixiv_vision.dll"
    elif sys.platform == "darwin":
        bridge = build / "libpipixiv_vision.dylib"
    else:
        bridge = build / "libpipixiv_vision.so"
    if sys.platform == "darwin":
        subprocess.run(["codesign", "--force", "--sign", "-", bridge], check=True)
    loaded = ctypes.CDLL(str(runtime))
    jni = ctypes.CDLL(str(bridge))
    for method in ("nativeOpen", "nativeClose", "nativeDetect", "nativeRecognize"):
        getattr(jni, "Java_com_mrl_pixiv_common_repository_manga_MangaOrt_" + method)
print(target, "JNI verification passed")
