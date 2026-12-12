"""验证桌面端 pipixiv-onnxruntime-jvm 与 nativelib JAR 的类路径加载和显式路径加载。"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

CHECK_SOURCE = """\
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtSession;

public final class CheckOrt {
  public static void main(String[] args) throws Exception {
    if (args.length < 2) {
      throw new IllegalArgumentException("用法: CheckOrt <expectedVersion> <mode>");
    }
    String expectedVersion = args[0];
    String mode = args[1];
    OrtEnvironment env = OrtEnvironment.getEnvironment();
    String actualVersion = env.getVersion();
    if (!expectedVersion.equals(actualVersion)) {
      throw new AssertionError(
          "[" + mode + "] ORT 版本不匹配: 期望 " + expectedVersion + "，实际 " + actualVersion);
    }
    try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
      options.setIntraOpNumThreads(1);
    }
    System.out.println(
        "ORT Java check passed ("
            + mode
            + "): version="
            + actualVersion
            + ", providers="
            + OrtEnvironment.getAvailableProviders());
  }
}
"""


def jdk_tool(name):
    """优先使用 JAVA_HOME 下的 JDK 工具，确保与 JNI 编译环境一致。"""
    suffix = ".exe" if os.name == "nt" else ""
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidate = Path(java_home) / "bin" / (name + suffix)
        if candidate.exists():
            return str(candidate)
    resolved = shutil.which(name)
    if not resolved:
        raise FileNotFoundError(f"未找到 JDK 工具: {name}")
    return resolved


def run_check(jvm_jar, nativelib_jar, expected_version):
    jvm_jar = Path(jvm_jar).resolve()
    nativelib_jar = Path(nativelib_jar).resolve()
    javac = jdk_tool("javac")
    java = jdk_tool("java")

    with tempfile.TemporaryDirectory(prefix="pipixiv-ort-check-") as tmp:
        tmp_dir = Path(tmp)
        src_file = tmp_dir / "CheckOrt.java"
        classes_dir = tmp_dir / "classes"
        extracted_dir = tmp_dir / "native"
        classes_dir.mkdir()
        extracted_dir.mkdir()

        src_file.write_text(CHECK_SOURCE, encoding="utf-8")
        subprocess.run(
            [javac, "--release", "17", "-encoding", "UTF-8", "-cp", str(jvm_jar), "-d", str(classes_dir), str(src_file)],
            check=True,
        )

        # 验证一：通过 classpath 上的 nativelib JAR 自动解包并加载本地库。
        cp_with_native = os.pathsep.join([str(classes_dir), str(jvm_jar), str(nativelib_jar)])
        subprocess.run(
            [java, "-cp", cp_with_native, "CheckOrt", expected_version, "classpath"],
            check=True,
        )

        # 验证二：仅保留 jvm JAR，通过 -Donnxruntime.native.path 从显式目录加载本地库。
        extracted_count = 0
        with ZipFile(nativelib_jar) as archive:
            for info in archive.infolist():
                if info.filename.startswith("ai/onnxruntime/native/") and not info.is_dir():
                    target_file = extracted_dir / Path(info.filename).name
                    target_file.write_bytes(archive.read(info.filename))
                    extracted_count += 1
        if extracted_count != 2:
            raise RuntimeError(f"nativelib JAR 中的本地库数量异常: {extracted_count}")

        cp_jvm_only = os.pathsep.join([str(classes_dir), str(jvm_jar)])
        subprocess.run(
            [
                java,
                f"-Donnxruntime.native.path={extracted_dir}",
                "-cp",
                cp_jvm_only,
                "CheckOrt",
                expected_version,
                "native-path",
            ],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jvm_jar", type=Path, help="pipixiv-onnxruntime-jvm JAR 路径")
    parser.add_argument("nativelib_jar", type=Path, help="平台 nativelib JAR 路径")
    parser.add_argument("expected_version", help="期望的 ONNX Runtime 版本号")
    args = parser.parse_args()
    run_check(args.jvm_jar, args.nativelib_jar, args.expected_version)


if __name__ == "__main__":
    main()
