#include "platform.hpp"
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <system_error>
#include <thread>
#ifdef _WIN32
#include <windows.h>
#else
#include <fcntl.h>
#include <poll.h>
#include <pwd.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
extern char **environ;
#endif

using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;

#ifdef _WIN32
std::wstring wide(const std::string &value) {
    if (value.empty()) return {};
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(), static_cast<int>(value.size()), nullptr, 0);
    if (!count) throw std::runtime_error("无效的 UTF-8 文本");
    std::wstring result(count, L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(), static_cast<int>(value.size()), result.data(), count);
    return result;
}
std::string utf8(const std::wstring &value) {
    if (value.empty()) return {};
    int count = WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    std::string result(count, '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), result.data(), count, nullptr, nullptr);
    return result;
}
std::string env(const char *name) {
    auto key = wide(name);
    auto count = GetEnvironmentVariableW(key.c_str(), nullptr, 0);
    if (!count) return {};
    std::wstring value(count, L'\0');
    value.resize(GetEnvironmentVariableW(key.c_str(), value.data(), count));
    return utf8(value);
}
fs::path executable_path() {
    std::wstring value(32768, L'\0');
    auto size = GetModuleFileNameW(nullptr, value.data(), static_cast<DWORD>(value.size()));
    if (!size || size == value.size()) throw std::runtime_error("无法定位 ytd.exe");
    value.resize(size);
    return fs::path(value);
}
#else
std::string env(const char *name) {
    const auto *p = std::getenv(name);
    return p ? p : "";
}
fs::path executable_path() {
    std::string value(1024, '\0');
    for (;;) {
        auto size = readlink("/proc/self/exe", value.data(), value.size());
        if (size < 0) throw std::system_error(errno, std::generic_category(), "无法定位 ytd");
        if (static_cast<size_t>(size) < value.size()) {
            value.resize(size);
            return fs::path(value);
        }
        value.resize(value.size() * 2);
    }
}
#endif

fs::path utf8_path(const std::string &text) { return fs::u8path(text); }
std::string path_text(const fs::path &path) { return path.u8string(); }

static fs::path user_root(const char *key, const fs::path &fallback) {
    auto path = utf8_path(env(key));
    if (path.is_absolute()) return path / "ytd";
#ifdef _WIN32
    auto home = utf8_path(env("USERPROFILE"));
#else
    auto home = utf8_path(env("HOME"));
    if (!home.is_absolute()) {
        struct passwd user{}, *found = nullptr;
        char buffer[16384];
        if (!getpwuid_r(getuid(), &user, buffer, sizeof(buffer), &found) && found && user.pw_dir)
            home = user.pw_dir;
    }
#endif
    if (!home.is_absolute()) throw std::runtime_error("找不到当前用户目录");
    return home / fallback / "ytd";
}
fs::path config_path() {
#ifdef _WIN32
    return user_root("APPDATA", "AppData/Roaming") / "config.ini";
#else
    return user_root("XDG_CONFIG_HOME", ".config") / "config.ini";
#endif
}
fs::path data_path() {
#ifdef _WIN32
    return user_root("LOCALAPPDATA", "AppData/Local");
#else
    return user_root("XDG_DATA_HOME", ".local/share");
#endif
}

void print(const std::string &value, bool error) {
#ifdef _WIN32
    auto handle = GetStdHandle(error ? STD_ERROR_HANDLE : STD_OUTPUT_HANDLE);
    DWORD mode, written;
    if (GetConsoleMode(handle, &mode)) {
        auto text = wide(value);
        while (!text.empty()) {
            auto chunk = static_cast<DWORD>(std::min<size_t>(text.size(), 8192));
            if (!WriteConsoleW(handle, text.data(), chunk, &written, nullptr) || !written) break;
            text.erase(0, written);
        }
        return;
    }
#endif
    (error ? std::cerr : std::cout) << value << std::flush;
}

std::vector<std::string> split(const std::string &s, char delimiter) {
    std::vector<std::string> values;
    size_t start = 0;
    for (;;) {
        auto end = s.find(delimiter, start);
        values.push_back(s.substr(start, end == std::string::npos ? end : end - start));
        if (end == std::string::npos) return values;
        start = end + 1;
    }
}
std::string trim(const std::string &s) {
    auto first = s.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    return s.substr(first, s.find_last_not_of(" \t\r\n") - first + 1);
}

#ifdef _WIN32
constexpr char path_separator = ';';
#else
constexpr char path_separator = ':';
#endif
std::vector<fs::path> path_directories() {
    std::vector<fs::path> paths;
    for (auto value : split(env("PATH"), path_separator)) {
#ifdef _WIN32
        if (value.size() > 1 && value.front() == '"' && value.back() == '"')
            value = value.substr(1, value.size() - 2);
#endif
        if (value.empty()) continue;
        std::error_code ec;
        auto path = fs::absolute(utf8_path(value), ec);
        if (!ec) paths.push_back(path);
    }
    return paths;
}
std::string tool_path(const std::vector<fs::path> &tools) {
    std::vector<fs::path> visited;
    std::string result;
    for (const auto &tool : tools) {
        auto dir = tool.parent_path().lexically_normal();
        if (!tool.is_absolute() || std::any_of(visited.begin(), visited.end(), [&](const auto &prior) {
#ifdef _WIN32
                return CompareStringOrdinal(dir.c_str(), -1, prior.c_str(), -1, TRUE) == CSTR_EQUAL;
#else
                return dir == prior;
#endif
            })) continue;
        visited.push_back(dir);
        if (!result.empty()) result += path_separator;
        result += path_text(dir);
    }
    auto inherited = env("PATH");
    if (!result.empty() && !inherited.empty()) result += path_separator;
    return result + inherited;
}

#ifdef _WIN32
class Handle {
public:
    explicit Handle(HANDLE h = nullptr) : h(h) {}
    ~Handle() { close(); }
    Handle(const Handle &) = delete;
    Handle &operator=(const Handle &) = delete;
    void close() { if (h && h != INVALID_HANDLE_VALUE) CloseHandle(h); h = nullptr; }
    HANDLE h;
};

static std::runtime_error win_error(const std::string &message, DWORD code = GetLastError()) {
    return std::runtime_error(message + " (Windows " + std::to_string(code) + ")");
}
static HANDLE duplicate(HANDLE source) {
    HANDLE value = nullptr;
    if (source && source != INVALID_HANDLE_VALUE &&
        !DuplicateHandle(GetCurrentProcess(), source, GetCurrentProcess(), &value, 0, TRUE, DUPLICATE_SAME_ACCESS))
        throw win_error("无法传递标准输入输出");
    return value;
}
static std::wstring quote(const std::wstring &arg) {
    // MS C runtime CommandLineToArgv rules, including trailing backslashes.
    std::wstring result = L"\"";
    size_t backslashes = 0;
    for (wchar_t c : arg) {
        if (c == L'\\') { ++backslashes; continue; }
        result.append(backslashes * (c == L'"' ? 2 : 1), L'\\');
        if (c == L'"') result += L'\\';
        result += c;
        backslashes = 0;
    }
    result.append(backslashes * 2, L'\\');
    return result + L'"';
}
struct EnvironmentLess {
    bool operator()(const std::wstring &a, const std::wstring &b) const {
        return CompareStringOrdinal(a.c_str(), -1, b.c_str(), -1, TRUE) == CSTR_LESS_THAN;
    }
};
static std::wstring environment_block(const Environment &changes) {
    std::map<std::wstring, std::wstring, EnvironmentLess> values;
    auto *block = GetEnvironmentStringsW();
    if (!block) throw win_error("无法读取子进程环境");
    for (auto *p = block; *p; p += std::wcslen(p) + 1) {
        std::wstring line(p);
        auto delimiter = line.find(L'=', 1);  // special per-drive variables start with '='
        if (delimiter != std::wstring::npos) values.emplace(line.substr(0, delimiter), line.substr(delimiter + 1));
    }
    FreeEnvironmentStringsW(block);
    for (const auto &[key, value] : changes) values[wide(key)] = wide(value);
    std::wstring result;
    for (const auto &[key, value] : values) result += key + L'=' + value + L'\0';
    if (result.empty()) result += L'\0';
    result += L'\0';
    return result;
}

ProcessResult run(const fs::path &program, const Args &args, const Environment &changes, bool capture) {
    std::wstring command = quote(program.native());
    for (const auto &arg : args) command += L' ' + quote(wide(arg));
    auto environment = environment_block(changes);
    Handle read, write;
    SECURITY_ATTRIBUTES inherit{sizeof(inherit), nullptr, TRUE};
    Handle null(capture ? CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                      &inherit, OPEN_EXISTING, 0, nullptr) : nullptr);
    Handle input(capture ? nullptr : duplicate(GetStdHandle(STD_INPUT_HANDLE)));
    Handle output(capture ? nullptr : duplicate(GetStdHandle(STD_OUTPUT_HANDLE)));
    Handle error(capture ? nullptr : duplicate(GetStdHandle(STD_ERROR_HANDLE)));
    if (capture && (null.h == INVALID_HANDLE_VALUE || !CreatePipe(&read.h, &write.h, &inherit, 0) ||
                    !SetHandleInformation(read.h, HANDLE_FLAG_INHERIT, 0))) throw win_error("无法创建诊断输出管道");
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = capture ? null.h : input.h;
    startup.hStdOutput = capture ? write.h : output.h;
    startup.hStdError = capture ? null.h : error.h;
    PROCESS_INFORMATION info{};
    if (!CreateProcessW(program.c_str(), command.data(), nullptr, nullptr, TRUE, CREATE_UNICODE_ENVIRONMENT,
                        environment.data(), nullptr, &startup, &info))
        throw win_error("无法启动 " + path_text(program));
    Handle process(info.hProcess), thread(info.hThread);
    write.close();
    std::string result;
    if (capture) {
        auto deadline = Clock::now() + 10s;
        char bytes[4096];
        for (;;) {
            DWORD available = 0, count;
            if (PeekNamedPipe(read.h, nullptr, 0, nullptr, &available, nullptr) && available) {
                if (ReadFile(read.h, bytes, std::min<DWORD>(available, sizeof(bytes)), &count, nullptr))
                    result.append(bytes, count);
            } else if (WaitForSingleObject(process.h, 20) == WAIT_OBJECT_0) {
                // Drain anything written while we were waiting for exit.
                if (!PeekNamedPipe(read.h, nullptr, 0, nullptr, &available, nullptr) || !available) break;
            }
            if (Clock::now() >= deadline || result.size() > 1024 * 1024) {
                TerminateProcess(process.h, 1);
                WaitForSingleObject(process.h, INFINITE);
                return {1, {}};
            }
        }
    } else if (WaitForSingleObject(process.h, INFINITE) != WAIT_OBJECT_0) throw win_error("无法等待子进程");
    DWORD status;
    if (!GetExitCodeProcess(process.h, &status)) throw win_error("无法读取子进程退出码");
    return {static_cast<int>(status), result};
}
int run_business(const fs::path &program, const Args &args, const Environment &changes) {
    return run(program, args, changes).status;
}
void replace_file(const fs::path &source, const fs::path &dest) {
    if (!MoveFileExW(source.c_str(), dest.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
        throw win_error("无法保存 " + path_text(dest));
}
#else
class Invocation {
public:
    Invocation(const fs::path &program, const Args &args, const Environment &changes) {
        args_.push_back(path_text(program));
        args_.insert(args_.end(), args.begin(), args.end());
        for (auto *p = environ; *p; ++p) {
            std::string entry(*p);
            if (changes.find(entry.substr(0, entry.find('='))) == changes.end()) env_.push_back(entry);
        }
        for (const auto &[key, value] : changes) env_.push_back(key + '=' + value);
        for (auto &a : args_) argv_.push_back(a.data());
        for (auto &e : env_) envp_.push_back(e.data());
        argv_.push_back(nullptr);
        envp_.push_back(nullptr);
    }
    int exec() { return execve(argv_[0], argv_.data(), envp_.data()); }
private:
    Args args_, env_;
    std::vector<char *> argv_, envp_;
};
static ProcessResult run_process(const fs::path &program, const Args &args, const Environment &changes,
                                 bool capture, bool stdout_to_stderr) {
    Invocation call(program, args, changes);
    int pipefd[2];
    if (pipe(pipefd)) throw std::system_error(errno, std::generic_category(), "pipe");
    auto pid = fork();
    if (pid < 0) {
        auto error = errno;
        close(pipefd[0]); close(pipefd[1]);
        throw std::system_error(error, std::generic_category(), "fork");
    }
    if (pid == 0) {
        close(pipefd[0]);
        if (capture) {
            setpgid(0, 0);
            int null = open("/dev/null", O_RDWR);
            if (null < 0 || dup2(null, STDIN_FILENO) < 0 || dup2(null, STDERR_FILENO) < 0 ||
                dup2(pipefd[1], STDOUT_FILENO) < 0) _exit(126);
            if (null > STDERR_FILENO) close(null);
        } else fcntl(pipefd[1], F_SETFD, FD_CLOEXEC);
        if (capture && pipefd[1] > STDERR_FILENO) close(pipefd[1]);
        if (stdout_to_stderr && dup2(STDERR_FILENO, STDOUT_FILENO) < 0) _exit(126);
        call.exec();
        if (!capture) {
            const int error = errno;
            auto ignored = write(pipefd[1], &error, sizeof(error));
            (void)ignored;
        }
        _exit(126);
    }
    close(pipefd[1]);
    std::string result;
    int exec_error = 0;
    bool timeout = false;
    if (capture) {
        setpgid(pid, pid);
        auto deadline = Clock::now() + 10s;
        while (Clock::now() < deadline && result.size() <= 1024 * 1024) {
            pollfd fd{pipefd[0], POLLIN, 0};
            auto n = poll(&fd, 1, 25);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) continue;
            char bytes[4096];
            auto count = read(pipefd[0], bytes, sizeof(bytes));
            if (count == 0) break;
            if (count > 0) result.append(bytes, static_cast<size_t>(count));
        }
        timeout = Clock::now() >= deadline || result.size() > 1024 * 1024;
        if (timeout) { kill(-pid, SIGKILL); kill(pid, SIGKILL); }
    } else {
        ssize_t count;
        do { count = read(pipefd[0], &exec_error, sizeof(exec_error)); } while (count < 0 && errno == EINTR);
    }
    close(pipefd[0]);
    int status = 0;
    if (capture && !timeout) {
        auto deadline = Clock::now() + 10s;
        for (;;) {
            auto waited = waitpid(pid, &status, WNOHANG);
            if (waited == pid) return {WIFEXITED(status) ? WEXITSTATUS(status) : 1, result};
            if (waited < 0 && errno != EINTR) return {1, {}};
            if (Clock::now() >= deadline) { kill(-pid, SIGKILL); kill(pid, SIGKILL); timeout = true; break; }
            std::this_thread::sleep_for(10ms);
        }
    }
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    if (exec_error) throw std::system_error(exec_error, std::generic_category(), "无法启动 " + path_text(program));
    return {timeout ? 1 : WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status), result};
}
ProcessResult run(const fs::path &program, const Args &args, const Environment &changes, bool capture) {
    return run_process(program, args, changes, capture, false);
}
int run_installer(const fs::path &program, const Args &args) {
    // Keep APT and postinst output out of the CLI's single JSON response.
    return run_process(program, args, {}, false, true).status;
}
int run_business(const fs::path &program, const Args &args, const Environment &changes) {
    Invocation call(program, args, changes);
    call.exec();
    throw std::system_error(errno, std::generic_category(), "无法启动 " + path_text(program));
}
void replace_file(const fs::path &source, const fs::path &dest) { fs::rename(source, dest); }
#endif

TempDirectory::TempDirectory(const fs::path &parent) {
    fs::create_directories(parent);
#ifdef _WIN32
    auto pid = GetCurrentProcessId();
#else
    auto pid = getpid();
#endif
    auto stamp = Clock::now().time_since_epoch().count();
    for (int i = 0; i < 32; ++i) {
        auto candidate = parent / (".ytd-" + std::to_string(pid) + "-" + std::to_string(stamp) + "-" + std::to_string(i));
#ifdef _WIN32
        if (fs::create_directory(candidate)) { path = candidate; return; }
#else
        if (mkdir(candidate.c_str(), 0700) == 0) { path = candidate; return; }
        if (errno != EEXIST) throw std::system_error(errno, std::generic_category(), path_text(candidate));
#endif
    }
    throw std::runtime_error("无法创建 ytd 临时目录");
}
TempDirectory::~TempDirectory() { std::error_code ignored; fs::remove_all(path, ignored); }
