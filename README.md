# PiPixiv ONNX Runtime

为 [PiPixiv](https://github.com/darriousliu/PiPixiv) 的漫画文字检测和日文 OCR 构建精简版 [ONNX Runtime](https://github.com/microsoft/onnxruntime) Java/Android Maven 制品。仅包含 [visual.config](visual.config) 所需的算子和类型，配套模型由 [PiPixiv-Models](https://github.com/darriousliu/PiPixiv-Models) 单独分发。

Java 绑定直接由上游 `java/src/main/java` 与对应平台源码使用 `javac --release 17` 编译（Android 包不包含 `TelemetryInitializer`），JNI 桥接库通过 [jni/CMakeLists.txt](jni/CMakeLists.txt) 以纯 C11 独立构建，不依赖上游旧版 Android Gradle 插件。

## Maven 坐标

`groupId` 为 `io.github.darriousliu`，版本号由 [runtime.json](runtime.json) 生成（`<ortVersion>.<revision>`，当前为 `1.32.0.1`）。所有坐标均包含主制品、`-sources.jar`、`-javadoc.jar`、`.pom` 以及上游 MIT 许可与第三方声明。

| 坐标 (`artifactId`) | 打包格式 | 说明与构建基线 |
|---|---|---|
| `pipixiv-onnxruntime-android` | `aar` | Android `arm64-v8a`（API 26，NDK 28.2.13676358，16 KiB 页对齐，含 `classes.jar`、`proguard.txt`、`libonnxruntime.so` 与 `libonnxruntime4j_jni.so`，不含遥测初始化器） |
| `pipixiv-onnxruntime-jvm` | `jar` | 桌面端通用 ORT Java 绑定（Java 17 字节码，不含本地库） |
| `pipixiv-onnxruntime-nativelib-macos-arm64` | `jar` | macOS `arm64` 本地库（`ai/onnxruntime/native/osx-aarch64/`，macOS 12+，`@rpath` / `@loader_path`，已 strip 与 ad-hoc 签名） |
| `pipixiv-onnxruntime-nativelib-linux-x86_64` | `jar` | Linux `x86_64` 本地库（`ai/onnxruntime/native/linux-x64/`，Ubuntu 22.04，`$ORIGIN` rpath，已 strip） |
| `pipixiv-onnxruntime-nativelib-windows-x86_64` | `jar` | Windows `x86_64` 本地库（`ai/onnxruntime/native/win-x64/`，Visual Studio x64） |

`manifest.json` 记录 `groupId`、版本号、标签、ORT 版本与精确提交、算子配置 SHA-256 以及 5 个坐标共 20 个文件的大小和 SHA-256。

## 本地构建与 `mavenLocal` 安装

需要 Python 3.12、JDK 17+（推荐 21/25）、Git、CMake、Ninja（或 Windows Visual Studio C++ 工具）。Android 构建另需 Android SDK 与 NDK `28.2.13676358`。

```sh
# 构建当前桌面平台（产出 pipixiv-onnxruntime-jvm 与当前平台 nativelib，并自动执行 check_java.py 校验）
python3 build.py desktop

# 构建 Android arm64-v8a AAR
python3 build.py android --sdk "$ANDROID_HOME" --ndk "$ANDROID_HOME/ndk/28.2.13676358"

# 若指定缓存目录中已存在预编译好的精简 libonnxruntime 与 onnxruntime_config.h，可传 --reuse-ort 跳过 ORT 重编
python3 build.py desktop --cache /path/to/cache --reuse-ort
python3 build.py android --cache /path/to/cache --reuse-ort --sdk "$ANDROID_HOME" --ndk "$ANDROID_HOME/ndk/28.2.13676358"

# 校验并安装已构建的坐标到本地 ~/.m2/repository（mavenLocal）
python3 sdk.py publish-local build/output
```

桌面构建完成后会自动调用 [check_java.py](check_java.py)，同时验证以下两种加载方式均能初始化 `OrtEnvironment`、校验版本并创建/关闭 `OrtSession.SessionOptions`：

1. 类路径模式：`pipixiv-onnxruntime-jvm` + `pipixiv-onnxruntime-nativelib-<target>`；
2. 显式路径模式：仅保留 `pipixiv-onnxruntime-jvm`，通过 `-Donnxruntime.native.path=<目录>` 加载解包后的本地库。

## 版本管理与 Maven Central 发布

- 更新上游 ORT 时，同步修改 [runtime.json](runtime.json) 中的 `ortVersion` 与 `ortCommit`，并将 `revision` 重置为 `1`；同一上游版本调整算子或构建脚本时递增 `revision`。
- 推送前或发版前可在 `main` 手动运行 `Build minimal ONNX Runtime`（`.github/workflows/sdk.yml`），四平台构建通过后由 `verify` 任务执行 `python3 sdk.py verify output` 与 `publish_central.py --dry-run` 校验全部 5 个坐标并产出 `maven-artifacts`；勾选 `draft` 可同时创建草稿 Release。
- 正式发布到 Maven Central 通过 `Publish to Maven Central`（`.github/workflows/publish.yml`）完成：
  - 推送与 [runtime.json](runtime.json) 一致的标签 `v<ortVersion>.<revision>` 会自动执行四平台构建、校验、GPG 签名并通过 Sonatype Central Portal API 上传发布，同时发布对应的 GitHub Release；
  - 也可手动触发 `workflow_dispatch`，填写已通过四平台验证的 `sdk.yml` 运行 ID 直接复核并签名发布，无需重复编译。
  - 所需仓库 Secrets：`MAVEN_CENTRAL_USERNAME`、`MAVEN_CENTRAL_PASSWORD`、`SIGNING_KEY`、`SIGNING_KEY_ID`、`SIGNING_KEY_PASSWORD`。
- 本地可用 `python3 publish_central.py <dir> --dry-run <bundle.zip>` 在无凭据环境下校验 Central Portal bundle 结构。

## 上游版本跟踪

每周通过 `.github/workflows/check-updates.yml` 检查微软官方最新稳定版，发现新版本后创建跟踪 Issue，人工审核后再更新源码锁。运行库采用上游 MIT 许可，第三方声明随各 Maven 制品附带。
