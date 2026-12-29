#pragma once
#include <filesystem>
#include <map>
#include <string>
#include <vector>

namespace fs = std::filesystem;
using Environment = std::map<std::string, std::string>;
using Args = std::vector<std::string>;

struct ProcessResult {
    int status;
    std::string output;
};

std::string env(const char *name);
fs::path executable_path();
fs::path config_path();
fs::path data_path();
void print(const std::string &value, bool error = false);
std::string path_text(const fs::path &path);
fs::path utf8_path(const std::string &text);
std::vector<std::string> split(const std::string &s, char delimiter);
std::string trim(const std::string &s);
std::vector<fs::path> path_directories();
std::string tool_path(const std::vector<fs::path> &tools);
ProcessResult run(const fs::path &program, const Args &args, const Environment &changes = {}, bool capture = false);
#ifndef _WIN32
int run_installer(const fs::path &program, const Args &args);
#endif
int run_business(const fs::path &program, const Args &args, const Environment &changes);
void replace_file(const fs::path &source, const fs::path &dest);

class TempDirectory {
public:
    explicit TempDirectory(const fs::path &parent);
    ~TempDirectory();
    TempDirectory(const TempDirectory &) = delete;
    TempDirectory &operator=(const TempDirectory &) = delete;
    fs::path path;
};

#ifdef _WIN32
std::wstring wide(const std::string &value);
std::string utf8(const std::wstring &value);
#endif
