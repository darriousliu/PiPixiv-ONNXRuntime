# PiPixiv ONNX Runtime

为 [PiPixiv](https://github.com/darriousliu/PiPixiv) 的漫画文字检测和日文 OCR 构建精简版 [ONNX Runtime](https://github.com/microsoft/onnxruntime)。仅包含 [visual.config](visual.config) 需要的算子和类型。模型由 [PiPixiv-Models](https://github.com/darriousliu/PiPixiv-Models) 单独分发，应用负责构建 JNI 桥。

## 预编译 SDK

每个 ZIP 都提供 lib/、include/ 和 notices/。Windows 另含链接所需的导入库。manifest.json 记录 ORT 版本、精确提交、算子配置 SHA-256、各包大小和 SHA-256。

| 目标 | 运行库 | 构建基线 |
|---|---|---|
| Android arm64-v8a | libonnxruntime.so | API 26，NDK 28.2.13676358，16 KiB 页对齐 |
| Linux x86_64 | libonnxruntime.so.1 | Ubuntu 22.04 |
| macOS arm64 | libonnxruntime.dylib | macOS 12，@rpath |
| Windows x86_64 | onnxruntime.dll | Visual Studio x64 |

## 构建和发布

使用 Python 3.12、Git、CMake、Ninja 或 Windows 的 Visual Studio C++ 工具。脚本验证源码提交并在 build/ 下安装已锁定的工具依赖。

```sh
python3 build.py desktop
python3 build.py android --sdk "$ANDROID_HOME" --ndk "$ANDROID_HOME/ndk/28.2.13676358"
```

更新上游时同时修改 runtime.json 中的版本和提交，revision 从 1 开始。同一上游版本调整算子或构建选项时递增 revision。算子变动须与模型仓库和应用复核。更换工具链或源版本时使用干净的构建目录。

在 main 手动运行 Build minimal ONNX Runtime，勾选 draft 生成待审核的 Release。验证四个平台的 SDK 和应用集成后发布。已发布版本不覆盖。应用按版本和摘要锁定制品。源码构建脚本来自 PiPixiv，运行库采用上游 MIT 许可，第三方声明随包附带。

## 跟踪与集成验证

每周检查微软官方最新稳定版，发现新版本后创建跟踪 Issue。仅在人工审核后更新源码锁。

发布前手动运行 Verify PiPixiv JNI，填写本仓库 Build minimal ONNX Runtime 的成功运行 ID 和主项目已审核的提交 SHA。它从汇总制品解包，逐平台检查摘要和算子配置，再用项目的真实 CMake 入口编译 JNI。桌面验证动态加载和四个导出符号，Android 验证依赖库和 16 KiB 对齐。使用此步骤时 main 上的 runtime.json 版本须与制品一致。
