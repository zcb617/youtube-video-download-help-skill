#include "bootstrap.hpp"
#include "generated.hpp"
#include "platform.hpp"
#ifndef _WIN32
#include "update.hpp"
#endif
#include <algorithm>
#include <ctime>
#include <fstream>
#include <iostream>
#include <optional>
#include <regex>
#include <sstream>
#include <stdexcept>
#ifdef _WIN32
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

namespace {
struct InvalidArgument : std::runtime_error { using std::runtime_error::runtime_error; };
constexpr auto setup_hint = "请先执行 ytd setup --yes";

std::string json(const std::string &s) {
    std::string out = "\"";
    for (unsigned char c : s) {
        switch (c) {
            case '"': case '\\': out += '\\'; out += static_cast<char>(c); break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 32) {
                    out += "\\u00";
                    out += "0123456789abcdef"[c >> 4];
                    out += "0123456789abcdef"[c & 15];
                } else out += static_cast<char>(c);
        }
    }
    return out + '"';
}
int failure(bool machine, int code, const std::string &message) {
    if (machine) {
        const char *symbol = code == 3 ? "MISSING_DEPENDENCY" : code == 2 ? "INVALID_ARGUMENT" : "EXECUTION_FAILED";
        print("{\"ok\":false,\"error\":{\"code\":" + json(symbol) + ",\"message\":" + json(message) + "}}\n");
    } else print("错误：" + message + '\n', true);
    return code;
}
int success(bool machine, const std::string &data, const std::string &text) {
    print(machine ? "{\"ok\":true,\"data\":" + data + "}\n" : text);
    return 0;
}
int help_result(bool machine, const std::string &text) {
    auto last = text.find_last_not_of(" \r\n\t");
    return success(machine, "{\"text\":" + json(text.substr(0, last + 1)) + '}', text);
}
std::string load(const fs::path &path, bool required = false) {
    std::ifstream input(path, std::ios::binary);
    if (!input && (required || fs::exists(path))) throw std::runtime_error("无法读取 " + path_text(path));
    if (!input) return {};
    std::string text((std::istreambuf_iterator<char>(input)), std::istreambuf_iterator<char>());
    if (input.bad()) throw std::runtime_error("无法读取 " + path_text(path));
    return text;
}

class Ini {
public:
    explicit Ini(std::string text) : bom_(text.rfind("\xef\xbb\xbf", 0) == 0),
        newline_(text.find("\r\n") != std::string::npos ? "\r\n" : "\n") {
        if (bom_) text.erase(0, 3);
        if (!text.empty()) {
            lines_ = split(text, '\n');
            if (lines_.back().empty()) lines_.pop_back();
        }
    }
    std::string get(const std::string &section, const std::string &key) const {
        std::string active, value;
        for (const auto &line : lines_) {
            auto header = section_name(line);
            if (!header.empty()) { active = header; continue; }
            if (active != section) continue;
            auto item = pair(line);
            if (item.first == key) value = item.second;
        }
        return value;
    }
    void set(const std::string &section, const std::string &key, const std::string &value) {
        if (value.find_first_of("\r\n") != std::string::npos) throw std::runtime_error("配置值不能包含换行");
        auto index = lines_.size(), last = index, insert = index;
        bool active = false, found = false;
        for (size_t i = 0; i < lines_.size(); ++i) {
            auto header = section_name(lines_[i]);
            if (!header.empty()) {
                active = header == section;
                found |= active;
            }
            if (active) {
                insert = i + 1;
                if (pair(lines_[i]).first == key) last = i;
            }
        }
        std::string line = key + '=' + value + (newline_.size() == 2 ? "\r" : "");
        if (last != index) lines_[last] = line;
        else if (found) lines_.insert(lines_.begin() + static_cast<ptrdiff_t>(insert), line);
        else {
            if (!lines_.empty() && !trim(lines_.back()).empty()) lines_.push_back(newline_.size() == 2 ? "\r" : "");
            lines_.push_back('[' + section + ']' + (newline_.size() == 2 ? "\r" : ""));
            lines_.push_back(line);
        }
    }
    std::string text() const {
        std::string result = bom_ ? "\xef\xbb\xbf" : "";
        for (const auto &line : lines_) result += line + '\n';
        return result;
    }
private:
    static std::string section_name(const std::string &line) {
        auto s = trim(line);
        if (s.size() > 2 && s.front() == '[') {
            auto end = s.find(']');
            if (end != std::string::npos) return s.substr(1, end - 1);
        }
        return {};
    }
    static std::pair<std::string, std::string> pair(const std::string &line) {
        auto s = trim(line);
        if (s.empty() || s.front() == ';' || s.front() == '#') return {};
        auto delim = s.find('=');
        if (delim == std::string::npos) return {};
        return {trim(s.substr(0, delim)), trim(s.substr(delim + 1))};
    }
    bool bom_;
    std::string newline_;
    Args lines_;
};

bool check_environment(const Ini &config) { return config.get("setup", "setup_completed") == "1"; }

struct Tool { const char *key, *name, *arg, *minimum, *component, *version, *entry; };
constexpr Tool tools[] = {
    {"yt_dlp", "yt-dlp", "--version", generated::yt_dlp_minimum, "yt_dlp", generated::yt_dlp_version, generated::yt_dlp_entry},
    {"ffmpeg", "ffmpeg", "-version", generated::ffmpeg_minimum, "ffmpeg", generated::ffmpeg_version, generated::ffmpeg_entry},
    {"ffprobe", "ffprobe", "-version", generated::ffprobe_minimum, "ffmpeg", generated::ffmpeg_version, generated::ffprobe_entry},
    {"node", "node", "--version", generated::node_minimum, "node", generated::node_version, generated::node_entry}};

bool under_directory(const fs::path &path, const fs::path &parent) {
    auto relative = path.lexically_normal().lexically_relative(parent.lexically_normal());
    return path.is_absolute() && !relative.empty() && *relative.begin() != "..";
}
std::string file_name(const std::string &name) {
#ifdef _WIN32
    return name + ".exe";
#else
    return name;
#endif
}

void commit(const fs::path &path, const Ini &state, const fs::path &base, const std::string &source) {
    Ini config(load(path));
    config.set("python", "source", source);
    config.set("python", "executable", path_text(base));
    auto save = [&](const char *key) {
        auto value = state.get("runtime", key);
        if (!utf8_path(value).is_absolute()) throw std::runtime_error("安装未返回绝对路径：" + std::string(key));
        config.set("runtime", key, value);
    };
    save("python");
    for (const auto &tool : tools) save(tool.key);
    config.set("setup", "setup_completed", "1");
    TempDirectory staging(path.parent_path());
    auto temp = staging.path / "config.ini";
    std::ofstream file(temp, std::ios::binary);
    file.exceptions(std::ios::badbit | std::ios::failbit);
#ifndef _WIN32
    fs::permissions(temp, fs::perms::owner_read | fs::perms::owner_write);
#endif
    file << config.text();
    file.close();
    replace_file(temp, path);
}

fs::path scripts_path() {
    auto dir = fs::canonical(executable_path()).parent_path();
    auto root = dir / "scripts";
    if (fs::is_regular_file(root / "ytd_cli.py")) return root;
    root = dir.parent_path() / "share" / "ytd" / "scripts";
    if (fs::is_regular_file(root / "ytd_cli.py")) return root;
    throw std::runtime_error("找不到 ytd 自带的 Python CLI 脚本");
}

Args python_args(const std::string &source, const std::string &entry, const Args &args) {
    // System Python must see the same user packages during setup and execution.
    Args result{"-B", "-X", "utf8"};
    if (source == "managed") result.insert(result.end(), {"-E", "-s"});
    result.push_back(entry);
    result.insert(result.end(), args.begin(), args.end());
    return result;
}

std::vector<int> version_numbers(const std::string &text) {
    std::vector<int> result;
    for (const auto &p : split(text, '.')) {
        if (p.empty() || p.size() > 8 || p.find_first_not_of("0123456789") != std::string::npos) return {};
        result.push_back(std::stoi(p));
    }
    result.resize(std::max<size_t>(3, result.size()));
    return result;
}

struct Python {
    fs::path path;
    std::string version, source;
};
std::optional<Python> verify_python(const fs::path &path, const std::string &source) {
    try {
        if (!path.is_absolute() || !fs::is_regular_file(path)) return {};
        auto process = run(path, python_args(source, "-c", {
            "import sys; assert sys.maxsize > 2**32; print('.'.join(map(str,sys.version_info[:3]))); print(sys.executable)"}), {}, true);
        if (process.status != 0) return {};
        auto lines = split(process.output, '\n');
        if (lines.size() < 2) return {};
        auto version = trim(lines[0]);
        auto number = version_numbers(version);
        if (number.empty() || number[0] != 3 || number < version_numbers(generated::python_minimum)) return {};
        if (!lines[1].empty() && lines[1].back() == '\r') lines[1].pop_back();
        auto real = utf8_path(lines[1]);
        if (!real.is_absolute() || !fs::is_regular_file(real)) return {};
        return Python{real, version, source};
    } catch (const std::exception &) { return {}; }
}
std::optional<Python> discover_python(const Ini &config, const fs::path &data) {
#ifdef _WIN32
    constexpr const char *names[] = {"python", "python3"};
#else
    constexpr const char *names[] = {"python3", "python"};
#endif
    for (const auto &directory : path_directories())
        for (const auto *name : names)
            if (auto value = verify_python(directory / file_name(name), "system")) return value;
    if (config.get("python", "source") == "managed") {
        auto recorded = utf8_path(config.get("python", "executable"));
        if (under_directory(recorded, data / "runtime" / "python"))
            if (auto value = verify_python(recorded, "managed")) return value;
    }
    return verify_python(managed_python(data), "managed");
}

bool has(const Args &items, const std::string &key) {
    return std::find(items.begin(), items.end(), key) != items.end();
}
struct Options {
    bool yes = false;
    std::string model, model_path, source;
};
Options management_options(const std::string &mode, const Args &args) {
    Options options;
    for (size_t i = 0; i < args.size(); ++i) {
        auto token = args[i];
        if (token == "--json") continue;
        if (token == "--yes" && mode == "setup") { options.yes = true; continue; }
        if (mode == "doctor" && token.size() > 2 && token.rfind("-m", 0) == 0 && token[2] != '=')
            token.insert(2, "=");  // argparse accepts the attached form -mbase
        auto eq = token.find('=');
        auto key = token.substr(0, eq);
        std::string *value = nullptr;
        if ((key == "--model" || (key == "-m" && mode == "doctor")) && mode != "version") value = &options.model;
        if (key == "--source" && mode == "setup") value = &options.source;
        if (key == "--model-path" && mode == "doctor") value = &options.model_path;
        if (!value) throw InvalidArgument("ytd " + mode + ": 不认识参数 " + token);
        if (eq == std::string::npos && (i + 1 == args.size() || args[i + 1].rfind('-', 0) == 0))
            throw InvalidArgument("ytd " + mode + ": " + key + " 缺少值");
        *value = eq == std::string::npos ? args[++i] : token.substr(eq + 1);
        if (value == &options.model && !has(split(generated::models, ' '), *value))
            throw InvalidArgument("无效模型：" + *value);
        if (value == &options.source && !has(split(generated::sources, ' '), *value))
            throw InvalidArgument("无效下载源：" + *value);
    }
    if (!options.source.empty() && options.model.empty()) throw InvalidArgument("--source 需要指定 --model");
    if (!options.model.empty() && !options.model_path.empty()) throw InvalidArgument("--model 与 --model-path 不能同时使用");
    return options;
}

std::string probe_tool(const Tool &tool, const fs::path &path, bool need_filter, bool &filter,
                       std::string *reported = nullptr) {
    try {
        if (!path.is_absolute() || !fs::is_regular_file(path)) return {};
        auto result = run(path, {tool.arg}, {}, true);
        if (result.status != 0) return {};
        auto line = trim(split(result.output, '\n')[0]);
        if (reported) *reported = line;
        auto version = line;
        if (tool.arg == std::string("-version")) {
            const std::string prefix = std::string(tool.name) + " version ";
            if (line.rfind(prefix, 0) != 0) return {};
            version = line.substr(prefix.size());
        }
        if (!version.empty() && (version.front() == 'v' || version.front() == 'n')) version.erase(0, 1);
        version = version.substr(0, version.find_first_not_of("0123456789."));
        if (version_numbers(version) < version_numbers(tool.minimum)) return {};
        if (need_filter) {
            auto filters = run(path, {"-filters"}, {}, true);
            filter = filters.status == 0 && std::regex_search(filters.output, std::regex(R"((^|\n)[ \t]*\S+[ \t]+subtitles[ \t])"));
        }
        return line;
    } catch (const std::exception &) { return {}; }
}

// Keep doctor useful when Python is unavailable. Compare civil dates, not
// elapsed seconds, so daylight-saving changes do not affect the 90-day limit.
std::optional<int> downloader_age(const std::string &version) {
    static const std::regex pattern(R"(([0-9]{4})\.([0-9]{2})\.([0-9]{2}))");
    std::smatch chunks;
    if (!std::regex_match(version, chunks, pattern)) return {};
    auto number = [](int year, int month, int day) -> std::optional<int> {
        if (year < 1 || month < 1 || month > 12 || day < 1) return {};
        int months[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
        if (!(year % 4) && (year % 100 || !(year % 400))) ++months[1];
        if (day > months[month - 1]) return {};
        int prior = year - 1;
        int days = 365 * prior + prior / 4 - prior / 100 + prior / 400 + day;
        for (int m = 0; m < month - 1; ++m) days += months[m];
        return days;
    };
    auto release = number(std::stoi(chunks[1]), std::stoi(chunks[2]), std::stoi(chunks[3]));
    auto now = std::time(nullptr);
    auto *local = std::localtime(&now);
    if (!local || !release) return {};
    auto today = number(local->tm_year + 1900, local->tm_mon + 1, local->tm_mday);
    if (!today) return {};
    return *today - *release;
}

int no_python_report(const std::string &mode, const Options &options, const Ini &config,
                     const fs::path &data_dir, bool configured, bool machine) {
    const std::string hint = "未找到兼容的 Python（需要 " + std::string(generated::python_minimum) + "+）；请运行 ytd setup --yes";
    std::string text, checks = "{";
    auto add = [&](const std::string &name, const std::string &version, bool available,
                   const std::string &message, const std::string &path = "") {
        if (checks.size() > 1) checks += ',';
        checks += json(name) + ":{\"available\":" + (available ? "true" : "false") +
                  ",\"version\":" + (version.empty() ? "null" : json(version)) + ",\"hint\":" +
                  json(available ? "" : message) + (path.empty() ? "" : ",\"path\":" + json(path));
        text += name + (available ? ": 可用 " : ": 不可用 ") +
                (available ? version : (version.empty() ? "" : version + " ") + message) + '\n';
        if (mode == "doctor" && name == "yt-dlp") {
            auto age = downloader_age(version);
            bool old = age && *age > 90;
            checks += ",\"age_days\":" + (age ? std::to_string(*age) : "null") +
                      ",\"outdated\":" + (old ? "true" : "false");
            if (old) {
                auto warning = "版本已超过 90 天（" + std::to_string(*age) + " 天）；请运行 ytd upgrade-ytdlp 查看维护方式。";
                checks += ",\"warning\":" + json(warning);
                text += "  提醒：" + warning + '\n';
            }
        }
        checks += '}';
    };
    auto path = configured ? config.get("runtime", "python") : "";
    add("python", "", false, path.empty() ? hint : "已配置的解释器不可用：" + path, path);
    add("python-dotenv", "", false, "解释器可用后检查");
    add("yt-dlp-ejs", "", false, "解释器可用后检查");
    bool ffmpeg = false, filter = false;
    std::string packages = "[\"python\",\"python-dotenv\",\"yt-dlp-ejs\"";
    for (const auto &tool : tools) {
        bool burn = std::string(tool.name) == "ffmpeg";
        auto stored = configured ? config.get("runtime", tool.key) : "";
        std::string version, reported;
        bool show_old = mode == "doctor" && std::string(tool.key) == "yt_dlp";
        if (configured) version = probe_tool(tool, utf8_path(stored), burn, filter, show_old ? &reported : nullptr);
        else {
            std::vector<fs::path> candidates;
            for (const auto &directory : path_directories()) candidates.push_back(directory / file_name(tool.name));
            auto root = data_dir / "runtime" / tool.component;
            auto saved = utf8_path(config.get("runtime", tool.key));
            if (under_directory(saved, root)) candidates.push_back(saved);
            candidates.push_back(root / tool.version / tool.entry);
            for (const auto &candidate : candidates) {
                bool current_filter = false;
                std::string raw;
                auto candidate_version = probe_tool(tool, candidate, burn, current_filter, show_old ? &raw : nullptr);
                if (candidate_version.empty()) {
                    if (reported.empty() && !raw.empty()) { reported = raw; stored = path_text(candidate); }
                    continue;
                }
                if (burn && !current_filter) { version = candidate_version; stored = path_text(candidate); continue; }
                version = candidate_version;
                stored = path_text(candidate);
                if (burn) filter = current_filter;
                break;
            }
        }
        add(tool.name, version.empty() ? reported : version, !version.empty(), configured ? "已配置的路径不可用，请运行 ytd setup --yes" : "PATH 和自管目录中没有兼容版本", stored);
        if (version.empty() || (burn && !filter)) packages += ',' + json(tool.name);
        if (burn) {
            ffmpeg = !version.empty();
            add("subtitles", "", filter, "需要带 subtitles 滤镜的 FFmpeg（libass）");
        }
    }
    add("bgutil-ytdlp-pot-provider", "", false, "可选：解释器可用后检查");
    add("po-token", "", false, "可选：解释器可用后检查");
    add("faster-whisper", "", false, "可选：解释器可用后检查");
    add("modelscope", "", false, "仅从魔搭下载新模型时需要");
    auto model = options.model.empty() ? (options.model_path.empty() ? env("WHISPER_MODEL") : options.model_path) : options.model;
    add("model", model.empty() ? "large" : model, false, "解释器可用后检查共享模型缓存");
    if (!options.model.empty()) packages += ",\"faster-whisper\"";
    std::string data = "{\"checks\":" + checks + "},\"features\":{\"info\":false,\"list\":false,\"download\":false,\"download-x\":false,\"clip\":" +
                       (ffmpeg ? "true" : "false") + ",\"subtitle extract\":true,\"subtitle merge\":true,\"subtitle burn\":" +
                       (filter ? "true" : "false") + ",\"transcribe\":false,\"subtitle analyze\":false,"
                       "\"subtitle prepare-translation\":false,\"subtitle bilingual\":false,\"summary-template\":false}";
    if (mode == "setup") {
        data += ",\"plan\":{\"packages\":" + packages + "],\"model\":" + (options.model.empty() ? "null" : json(options.model));
        if (!options.model.empty()) data += ",\"source\":" + json(options.source.empty() ? "huggingface" : options.source);
        data += "},\"confirmed\":false";
        text += "安装预览：先准备 Python，再检查其余依赖。加 --yes 确认；本次不安装、不写配置。\n";
    }
    return success(machine, data + '}', text);
}

class SetupLock {
public:
    explicit SetupLock(const fs::path &data) {
        fs::create_directories(data);
        auto lock = data / ".setup.lock";
#ifdef _WIN32
        handle_ = CreateFileW(lock.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (handle_ == INVALID_HANDLE_VALUE) {
            auto error = GetLastError();
            throw std::runtime_error("不能锁定安装目录（可能已有 setup 在运行，Windows " + std::to_string(error) + ")");
        }
#else
        handle_ = open(lock.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0600);
        if (handle_ < 0) throw std::system_error(errno, std::generic_category(), "无法打开 ytd 安装锁");
        if (flock(handle_, LOCK_EX | LOCK_NB) != 0) {
            auto error = errno;
            close(handle_);
            throw std::system_error(error, std::generic_category(), "无法加锁，可能已有 ytd setup 在运行");
        }
#endif
    }
    SetupLock(const SetupLock &) = delete;
    SetupLock &operator=(const SetupLock &) = delete;
    ~SetupLock() {
#ifdef _WIN32
        CloseHandle(handle_);
#else
        close(handle_);
#endif
    }
private:
#ifdef _WIN32
    HANDLE handle_;
#else
    int handle_;
#endif
};

int setup(const Args &args, const Options &options, const fs::path &path, bool machine) {
    try {
        auto data = data_path();
        std::optional<SetupLock> lock;
        if (options.yes) lock.emplace(data);
        Ini config(load(path));
        auto python = discover_python(config, data);
        if (!options.yes) {
            if (!python) return no_python_report("setup", options, config, data, false, machine);
            Args invocation{path_text(path), path_text(data), python->source, ""};
            invocation.insert(invocation.end(), args.begin(), args.end());
            return run(python->path, python_args(python->source, path_text(scripts_path() / "ytd_native_setup.py"), invocation)).status;
        }
        if (!python) python = verify_python(install_python(data), "managed");
        if (!python) throw std::runtime_error("独立 Python 安装后仍不可用");
        TempDirectory transaction(data);
        Args invocation{path_text(path), path_text(data), python->source, path_text(transaction.path)};
        invocation.insert(invocation.end(), args.begin(), args.end());
        auto result = run(python->path, python_args(python->source, path_text(scripts_path() / "ytd_native_setup.py"), invocation));
        if (result.status != 0) return result.status;
        Ini state(load(transaction.path / "runtime.ini", true));
        auto report = load(transaction.path / "report", true);
        commit(path, state, python->path, python->source);
        print(report);
        return 0;
    } catch (const std::exception &e) {
        return failure(machine, 1, std::string(e.what()) + "；可重新执行 ytd setup --yes");
    }
}

int doctor(const Args &args, const Options &options, const fs::path &path, const Ini &config, bool machine) {
    auto data = data_path();
    const bool configured = check_environment(config);
    auto python = configured ? verify_python(utf8_path(config.get("runtime", "python")), config.get("python", "source"))
                             : discover_python(config, data);
    if (!python) return no_python_report("doctor", options, config, data, configured, machine);
    Args invocation{path_text(path), path_text(data), python->source, ""};
    invocation.insert(invocation.end(), args.begin(), args.end());
    return run(python->path, python_args(python->source, path_text(scripts_path() / "ytd_native_setup.py"), invocation)).status;
}

int main_impl(const Args &args) {
    const bool machine = has(args, "--json");
    try {
        Args effective = args;
        while (!effective.empty() && effective.front() == "--json") effective.erase(effective.begin());
        std::string mode = effective.empty() ? "" : effective[0];
        if (mode == "--version") return help_result(machine, std::string(generated::version) + '\n');
        // Resolve prebuilt help through the parser-generated tree. Never
        // interpret anything after a literal '--' as a launcher option.
        Args command;
        bool help = false, only_commands = true;
        const char *fallback_help = nullptr;
        for (const auto &arg : effective) {
            if (arg == "--") break;
            if (arg == "-h" || arg == "--help") { help = true; break; }
            if (arg == "--json") continue;
            if (arg.rfind('-', 0) != 0) command.push_back(arg);
            else only_commands = false;
        }
        if (help) {
            for (size_t count = command.size();; --count) {
                std::string key;
                for (size_t i = 0; i < count; ++i) key += (i ? " " : "") + command[i];
                for (const auto &item : generated::help) {
                    if (key != item.key || (!count && !command.empty())) continue;
                    if (only_commands && count == command.size()) return help_result(machine, item.text);
                    fallback_help = item.text;
                    break;
                }
                if (!count || fallback_help) break;
            }
        }
        Args tail = effective.empty() ? Args{} : Args(effective.begin() + 1, effective.end());
        if (mode == "version") {
            if (fallback_help) return help_result(machine, fallback_help);
            management_options(mode, tail);
            return success(machine, generated::version_json, generated::version_text);
        }
        if (mode == "update") {
            if (fallback_help) return help_result(machine, fallback_help);
            for (const auto &arg : tail)
                if (arg != "--check" && arg != "--yes" && arg != "--json")
                    throw InvalidArgument("ytd update: 不认识参数 " + arg);
            if (has(tail, "--check") && has(tail, "--yes"))
                throw InvalidArgument("--check 和 --yes 不能同时使用");
#ifndef _WIN32
            auto result = update_ytd(has(tail, "--check"), has(tail, "--yes"), machine);
            return success(machine, result.data, result.text);
#else
            throw std::runtime_error("Windows 暂不支持在线更新，请使用 Git 更新源码");
#endif
        }
        auto path = config_path();
        if (mode == "setup" || mode == "doctor") {
            if (fallback_help) return help_result(machine, fallback_help);
            auto options = management_options(mode, tail);
            if (mode == "setup") return setup(args, options, path, machine);
            return doctor(args, options, path, Ini(load(path)), machine);
        }
        // No PATH discovery, version probes, model checks or Python execution
        // before this gate. Even an invalid business command passes through it.
        std::string config_text;
        try { config_text = load(path); } catch (const std::exception &) { /* no readable marker */ }
        const Ini config(config_text);
        if (!check_environment(config)) {
            if (fallback_help) return help_result(machine, fallback_help);
            return failure(machine, 3, setup_hint);
        }
        if (mode == "upgrade-ytdlp") {
            if (fallback_help) return help_result(machine, fallback_help);
            auto python = utf8_path(config.get("runtime", "python"));
            if (!python.is_absolute()) return failure(machine, 1, "配置中的 runtime.python 不是绝对路径");
            const auto source = config.get("python", "source");
            Args invocation{path_text(path), path_text(data_path()), source, ""};
            invocation.insert(invocation.end(), args.begin(), args.end());
            return run_business(python, python_args(source, path_text(scripts_path() / "ytd_native_setup.py"), invocation), {});
        }
#ifndef _WIN32
        if (!help && !mode.empty()) check_update(machine);
#endif
        auto python = utf8_path(config.get("runtime", "python"));
        if (!python.is_absolute()) return failure(machine, 1, "配置中的 runtime.python 不是绝对路径");
        Environment changes{{"YTD_NATIVE_RUNTIME", "1"}, {"YTD_DATA_DIR", path_text(data_path())}};
        std::vector<fs::path> selected;
        const char *variables[] = {"YTD_RUNTIME_YT_DLP", "YTD_RUNTIME_FFMPEG", "YTD_RUNTIME_FFPROBE", "YTD_RUNTIME_NODE"};
        for (size_t i = 0; i < sizeof(tools) / sizeof(*tools); ++i) {
            auto value = config.get("runtime", tools[i].key);
            auto tool = utf8_path(value);
            changes[variables[i]] = tool.is_absolute() ? value : "";
            selected.push_back(tool);
        }
        changes["PATH"] = tool_path(selected);
        return run_business(python, python_args(config.get("python", "source"),
                                                path_text(scripts_path() / "ytd_cli.py"), args), changes);
    } catch (const InvalidArgument &e) {
        return failure(machine, 2, e.what());
    } catch (const std::exception &e) {
        return failure(machine, 1, e.what());
    }
}
}

#ifdef _WIN32
int wmain(int argc, wchar_t **argv) {
    Args args;
    for (int i = 1; i < argc; ++i) args.push_back(utf8(argv[i]));
    return main_impl(args);
}
#else
int main(int argc, char **argv) { return main_impl(Args(argv + 1, argv + argc)); }
#endif
