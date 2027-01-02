cmake_minimum_required(VERSION 3.22)
project(czai_native_poc LANGUAGES C CXX)

if(NOT ANDROID)
    message(FATAL_ERROR "CZ G6 native proof of concept must be cross-compiled with the Android NDK")
endif()
if(NOT ANDROID_ABI STREQUAL "arm64-v8a")
    message(FATAL_ERROR "The first G6 inference proof supports only arm64-v8a; got ${ANDROID_ABI}")
endif()
if(NOT DEFINED LLAMA_CPP_SOURCE_DIR OR NOT EXISTS "${LLAMA_CPP_SOURCE_DIR}/CMakeLists.txt")
    message(FATAL_ERROR "Set LLAMA_CPP_SOURCE_DIR to the pinned llama.cpp checkout")
endif()
if(NOT DEFINED CZAI_JNI_OUTPUT_DIR)
    message(FATAL_ERROR "Set CZAI_JNI_OUTPUT_DIR to the generated jniLibs ABI directory")
endif()

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

# Small, portable CPU baseline. Do not inherit host CPU flags or optional backends.
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_LLAMAFILE OFF CACHE BOOL "" FORCE)
set(GGML_CPU_KLEIDIAI OFF CACHE BOOL "" FORCE)
set(GGML_CPU_ALL_VARIANTS OFF CACHE BOOL "" FORCE)
set(GGML_VULKAN OFF CACHE BOOL "" FORCE)
set(GGML_OPENCL OFF CACHE BOOL "" FORCE)
set(GGML_CUDA OFF CACHE BOOL "" FORCE)
set(GGML_SYCL OFF CACHE BOOL "" FORCE)
set(GGML_RPC OFF CACHE BOOL "" FORCE)
set(LLAMA_OPENSSL OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_COMMON OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_APP OFF CACHE BOOL "" FORCE)

add_subdirectory("${LLAMA_CPP_SOURCE_DIR}" "${CMAKE_CURRENT_BINARY_DIR}/llama.cpp")

target_compile_options(llama PRIVATE
    -include "${CMAKE_CURRENT_SOURCE_DIR}/include/czai_android_posix_madvise_compat.h"
)

add_library(czai-poc SHARED src/czai_jni.cpp)
target_include_directories(czai-poc PRIVATE "${LLAMA_CPP_SOURCE_DIR}/include")
target_compile_options(czai-poc PRIVATE -Wall -Wextra -Werror=return-type)
target_link_libraries(czai-poc PRIVATE llama android log)

set_target_properties(czai-poc PROPERTIES
    LIBRARY_OUTPUT_DIRECTORY "${CZAI_JNI_OUTPUT_DIR}"
    RUNTIME_OUTPUT_DIRECTORY "${CZAI_JNI_OUTPUT_DIR}"
)
