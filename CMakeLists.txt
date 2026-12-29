cmake_minimum_required(VERSION 3.18)
project(ytd_native LANGUAGES CXX)

if(NOT CMAKE_SIZEOF_VOID_P EQUAL 8 OR NOT CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|AMD64|amd64)$")
  message(FATAL_ERROR "The native launcher currently targets amd64 only")
endif()
if(WIN32)
  set(ytd_platform windows)
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  set(ytd_platform linux)
else()
  message(FATAL_ERROR "The native launcher currently targets Linux and Windows")
endif()

find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
set(YTD_DEPENDENCIES_MANIFEST "${CMAKE_CURRENT_SOURCE_DIR}/native/dependencies.json" CACHE FILEPATH "Pinned runtime dependencies manifest")
set(YTD_BUILD_INFO "" CACHE FILEPATH "Optional ytd-build.json produced by tools/release.py metadata")
set(ytd_layout "${CMAKE_CURRENT_BINARY_DIR}/runtime")
# Only the CLI and its runtime imports belong in the installed application.
set(ytd_scripts
  ytd_cli.py ytd_version.py ytd_deps.py ytd_native_setup.py utils.py
  download_video.py clip_video.py extract_subtitle_clip.py merge_bilingual_subtitles.py
  burn_subtitles.py whisper_cache.py whisper_gpu.py)
list(TRANSFORM ytd_scripts PREPEND "${CMAKE_CURRENT_SOURCE_DIR}/scripts/")
file(MAKE_DIRECTORY "${ytd_layout}/scripts")
foreach(script IN LISTS ytd_scripts)
  get_filename_component(name "${script}" NAME)
  configure_file("${script}" "${ytd_layout}/scripts/${name}" COPYONLY)
endforeach()
configure_file("${YTD_DEPENDENCIES_MANIFEST}" "${ytd_layout}/scripts/ytd-dependencies.json" COPYONLY)
if(YTD_BUILD_INFO)
  file(REMOVE "${ytd_layout}/VERSION")
  configure_file("${YTD_BUILD_INFO}" "${ytd_layout}/scripts/ytd-build.json" COPYONLY)
else()
  file(REMOVE "${ytd_layout}/scripts/ytd-build.json")
  configure_file(VERSION "${ytd_layout}/VERSION" COPYONLY)
endif()

add_custom_command(OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/generated.hpp"
  COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/tools/generate_native.py"
          "${CMAKE_CURRENT_BINARY_DIR}/generated.hpp" "${YTD_DEPENDENCIES_MANIFEST}" "${ytd_platform}" "${YTD_BUILD_INFO}" ${ytd_scripts}
  DEPENDS tools/generate_native.py VERSION ${ytd_scripts} "${YTD_DEPENDENCIES_MANIFEST}" ${YTD_BUILD_INFO}
  VERBATIM)
add_executable(ytd native/main.cpp native/platform.cpp native/bootstrap.cpp "${CMAKE_CURRENT_BINARY_DIR}/generated.hpp")
target_include_directories(ytd PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_features(ytd PRIVATE cxx_std_17)
option(YTD_LOCAL_ASSETS "Allow file:// bootstrap assets in test builds" OFF)
if(YTD_LOCAL_ASSETS)
  if(YTD_BUILD_INFO)
    message(FATAL_ERROR "Packaged builds cannot use local fixture assets")
  endif()
  target_compile_definitions(ytd PRIVATE YTD_LOCAL_ASSETS)
endif()
set_target_properties(ytd PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${ytd_layout}/$<0:>")
if(WIN32)
  target_compile_definitions(ytd PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX _WIN32_WINNT=0x0A00)
  target_link_libraries(ytd PRIVATE winhttp bcrypt)
  if(MINGW)
    target_link_options(ytd PRIVATE -municode -static)
  elseif(MSVC)
    target_compile_options(ytd PRIVATE /utf-8 /W4)
    set_property(TARGET ytd PROPERTY MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
  endif()
else()
  target_sources(ytd PRIVATE native/update.cpp)
  find_package(PkgConfig REQUIRED)
  pkg_check_modules(JSON_GLIB REQUIRED IMPORTED_TARGET json-glib-1.0>=1.6)
  find_package(CURL REQUIRED)
  find_package(LibArchive REQUIRED)
  find_package(OpenSSL REQUIRED COMPONENTS Crypto)
  target_link_libraries(ytd PRIVATE CURL::libcurl LibArchive::LibArchive OpenSSL::Crypto PkgConfig::JSON_GLIB)
endif()
if(NOT MSVC)
  target_compile_options(ytd PRIVATE -Wall -Wextra -Wpedantic)
endif()

option(YTD_PORTABLE "Install launcher and scripts side by side" OFF)
if(WIN32 OR YTD_PORTABLE)
  install(TARGETS ytd RUNTIME DESTINATION .)
  set(ytd_data_destination .)
  install(FILES LICENSE DESTINATION .)
else()
  include(GNUInstallDirs)
  install(TARGETS ytd RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")
  set(ytd_data_destination "${CMAKE_INSTALL_DATADIR}/ytd")
  install(FILES LICENSE DESTINATION "${CMAKE_INSTALL_DATADIR}/doc/ytd" RENAME copyright)
endif()
install(FILES ${ytd_scripts} "${ytd_layout}/scripts/ytd-dependencies.json"
        DESTINATION "${ytd_data_destination}/scripts")
if(YTD_BUILD_INFO)
  install(FILES "${ytd_layout}/scripts/ytd-build.json" DESTINATION "${ytd_data_destination}/scripts")
else()
  install(FILES VERSION DESTINATION "${ytd_data_destination}")
endif()

include(CTest)
if(BUILD_TESTING AND ytd_platform STREQUAL "linux" AND NOT CMAKE_CROSSCOMPILING)
  add_test(NAME ytd_native_integration
    COMMAND "${CMAKE_COMMAND}" -E env
      "YTD_NATIVE_TEST=1" "YTD_TEST_CMAKE=${CMAKE_COMMAND}"
      "YTD_TEST_CMAKE_CXX_COMPILER=${CMAKE_CXX_COMPILER}"
      "YTD_TEST_CURL_INCLUDE_DIR=${CURL_INCLUDE_DIR}"
      "YTD_TEST_CURL_LIBRARY=${CURL_LIBRARY}"
      "YTD_TEST_LibArchive_INCLUDE_DIR=${LibArchive_INCLUDE_DIR}"
      "YTD_TEST_LibArchive_LIBRARY=${LibArchive_LIBRARY}"
      "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_ytd_native.py")
  set_tests_properties(ytd_native_integration PROPERTIES TIMEOUT 300)
endif()
