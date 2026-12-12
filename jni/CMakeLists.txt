# 独立编译 ONNX Runtime 官方 Java JNI 桥接库（纯 C11），避免依赖上游旧版 Android Gradle 插件。
cmake_minimum_required(VERSION 3.22)
project(onnxruntime4j_jni LANGUAGES C)

foreach(required_var IN ITEMS ORT_SRC ORT_BUILD_CONFIG_DIR JNI_HEADERS_DIR)
  if(NOT DEFINED ${required_var} OR "${${required_var}}" STREQUAL "")
    message(FATAL_ERROR "缺少必需参数: ${required_var}")
  endif()
  file(TO_CMAKE_PATH "${${required_var}}" ${required_var})
endforeach()

file(GLOB JNI_SOURCES "${ORT_SRC}/java/src/main/native/*.c")
if(NOT JNI_SOURCES)
  message(FATAL_ERROR "未在 ${ORT_SRC}/java/src/main/native 下找到 JNI C 源文件")
endif()

add_library(onnxruntime4j_jni SHARED ${JNI_SOURCES})

# 与上游保持一致启用 C11，并保留默认扩展以确保 glibc 等环境下 reallocarray 声明可见。
set_target_properties(onnxruntime4j_jni PROPERTIES
  C_STANDARD 11
  C_STANDARD_REQUIRED ON
)

target_include_directories(onnxruntime4j_jni PRIVATE
  "${ORT_SRC}/include"
  "${ORT_SRC}/include/onnxruntime/core/session"
  "${ORT_SRC}/orttraining/orttraining/training_api/include"
  "${ORT_SRC}/java/src/main/native"
  "${ORT_BUILD_CONFIG_DIR}"
  "${JNI_HEADERS_DIR}"
)

if(NOT ANDROID)
  find_package(JNI REQUIRED)
  target_include_directories(onnxruntime4j_jni PRIVATE ${JNI_INCLUDE_DIRS})
endif()

if(WIN32)
  if(DEFINED ORT_IMPORT_LIB)
    file(TO_CMAKE_PATH "${ORT_IMPORT_LIB}" ORT_IMPORT_LIB)
  endif()
  if(NOT DEFINED ORT_IMPORT_LIB OR NOT EXISTS "${ORT_IMPORT_LIB}")
    message(FATAL_ERROR "Windows 构建需要有效的 ORT_IMPORT_LIB: ${ORT_IMPORT_LIB}")
  endif()
  target_compile_definitions(onnxruntime4j_jni PRIVATE ORT_DLL_IMPORT)
  target_link_libraries(onnxruntime4j_jni PRIVATE "${ORT_IMPORT_LIB}")
else()
  if(DEFINED ORT_LIBRARY)
    file(TO_CMAKE_PATH "${ORT_LIBRARY}" ORT_LIBRARY)
  endif()
  if(NOT DEFINED ORT_LIBRARY OR NOT EXISTS "${ORT_LIBRARY}")
    message(FATAL_ERROR "需要有效的 ORT_LIBRARY: ${ORT_LIBRARY}")
  endif()
  target_link_libraries(onnxruntime4j_jni PRIVATE "${ORT_LIBRARY}")
endif()

if(ANDROID)
  # Android 要求 16 KiB 页对齐，并在链接期直接拦截未定义符号。
  target_link_options(onnxruntime4j_jni PRIVATE
    "-Wl,-z,max-page-size=16384"
    "-Wl,--no-undefined"
  )
elseif(APPLE)
  set_target_properties(onnxruntime4j_jni PROPERTIES
    MACOSX_RPATH TRUE
    BUILD_WITH_INSTALL_NAME_DIR TRUE
    INSTALL_NAME_DIR "@rpath"
    BUILD_WITH_INSTALL_RPATH TRUE
    INSTALL_RPATH "@loader_path"
    INSTALL_RPATH_USE_LINK_PATH FALSE
  )
elseif(UNIX)
  set_target_properties(onnxruntime4j_jni PROPERTIES
    BUILD_WITH_INSTALL_RPATH TRUE
    INSTALL_RPATH "$ORIGIN"
    INSTALL_RPATH_USE_LINK_PATH FALSE
  )
  target_link_options(onnxruntime4j_jni PRIVATE "-Wl,--no-undefined")
endif()
