cmake_minimum_required(VERSION 3.16)
project(cz_toolchain_cpp_sample LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

enable_testing()
add_executable(cz_cpp_sample main.cpp)
add_test(NAME cpp_sample_runs COMMAND cz_cpp_sample)
