#pragma once
#include "platform.hpp"

std::string sha256_file(const fs::path &input);
#ifndef _WIN32
void fetch_https(const std::string &url, const fs::path &dest, size_t limit, long seconds);
void extract_update(const fs::path &input, const fs::path &dest);
#endif

fs::path managed_python(const fs::path &data);
fs::path install_python(const fs::path &data);
