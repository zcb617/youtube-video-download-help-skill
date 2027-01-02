#include "update.hpp"
#include "bootstrap.hpp"
#include "generated.hpp"
#include <json-glib/json-glib.h>
#include <algorithm>
#include <cerrno>
#include <ctime>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <memory>
#include <set>
#include <stdexcept>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

namespace {
constexpr auto repo = "zcb617/youtube-video-download-help-skill";
using Error = std::runtime_error;

// Only the fixture build can substitute a local release. No mirror, command or
// download URL is taken from the user's configuration or the release notes.
void fetch(const fs::path &dest, const std::string &version = "", size_t limit = 2 * 1024 * 1024) {
#ifdef YTD_LOCAL_ASSETS
    auto dir = env("YTD_TEST_RELEASE_DIR");
    if (dir.empty()) throw Error("未指定本地测试发布目录");
    std::ofstream(fs::path(dir) / "requests.log", std::ios::app) << dest.filename().string() << '\n';
    fs::copy_file(fs::path(dir) / dest.filename(), dest);
    (void)version;
    if (fs::file_size(dest) > limit) throw Error("下载文件过大");
#else
    auto url = version.empty() ? std::string("https://api.github.com/repos/") + repo + "/releases/latest"
        : std::string("https://github.com/") + repo + "/releases/download/v" + version + "/" + dest.filename().string();
    fetch_https(url, dest, limit, version.empty() ? 20 : 180);
#endif
}

std::string contents(const fs::path &file) {
    std::ifstream in(file);
    if (!in) throw Error("无法读取 " + file.string());
    return {std::istreambuf_iterator<char>(in), {}};
}

struct Document {
    std::unique_ptr<JsonParser, decltype(&g_object_unref)> parser{json_parser_new(), g_object_unref};
    JsonObject *object;
    explicit Document(const std::string &text) {
        if (!json_parser_load_from_data(parser.get(), text.data(), text.size(), nullptr)) throw Error("无法解析版本信息");
        auto root = json_parser_get_root(parser.get());
        if (!root || !JSON_NODE_HOLDS_OBJECT(root)) throw Error("版本信息不是有效的 JSON 对象");
        object = json_node_get_object(root);
    }
};
std::string field(JsonObject *obj, const char *key) {
    return json_object_get_string_member_with_default(obj, key, "");
}
int number(const std::string &s, int max) {
    if (s.empty() || s.size() > 5 || (s.size() > 1 && s.front() == '0') || s.find_first_not_of("0123456789") != s.npos)
        return -1;
    int n = std::stoi(s);
    return n > max ? -1 : n;
}
std::vector<int> version_key(const std::string &version, int revision) {
    std::vector<int> result;
    for (const auto &part : split(version, '.')) result.push_back(number(part, 65535));
    if (result.size() != 3 || *std::min_element(result.begin(), result.end()) < 0)
        throw Error("发布标签必须为 v 加三段数字版本号");
    result.push_back(revision);
    return result;
}

struct Release {
    std::string version, filename;
    int revision = 0;
    size_t size = 0;
};
Release release_for(const Document &doc, const std::string &kind) {
    auto tag = field(doc.object, "tag_name");
    if (tag.empty() || tag.front() != 'v') throw Error("无法识别 GitHub 发布标签");
    Release release;
    release.version = tag.substr(1);
    version_key(release.version, 0);
    auto node = json_object_get_member(doc.object, "assets");
    if (!node || !JSON_NODE_HOLDS_ARRAY(node)) throw Error("GitHub 发布信息缺少安装包列表");
    auto assets = json_node_get_array(node);
    bool deb = kind == "deb", sums = false;
    auto prefix = deb ? "ytd_" + release.version + "-" : "ytd-" + release.version + "-r";
    std::string suffix = deb ? "_amd64.deb" : "-linux-amd64.tar.gz";
    for (guint i = 0; i < json_array_get_length(assets); ++i) {
        auto item = json_array_get_element(assets, i);
        if (!JSON_NODE_HOLDS_OBJECT(item)) throw Error("无效的发布附件");
        auto asset = json_node_get_object(item);
        auto name = field(asset, "name");
        if (name == "SHA256SUMS") sums = true;
        if (name.size() <= prefix.size() + suffix.size() || name.rfind(prefix, 0) != 0 ||
            name.compare(name.size() - suffix.size(), suffix.size(), suffix) != 0) continue;
        int revision = number(name.substr(prefix.size(), name.size() - prefix.size() - suffix.size()), 99);
        if (revision <= release.revision) continue;
        auto size = json_object_get_int_member_with_default(asset, "size", 0);
        if (size <= 0 || size > 64 * 1024 * 1024) throw Error("安装包大小无效");
        release = {release.version, name, revision, static_cast<size_t>(size)};
    }
    if (!release.revision || !sums) throw Error("发布缺少 Linux amd64 的 " + kind + " 包或 SHA256SUMS");
    return release;
}

fs::path download_package(const fs::path &dir, const Release &release) {
    auto sums = dir / "SHA256SUMS";
    fetch(sums, release.version, 256 * 1024);
    std::ifstream in(sums);
    std::string line, expected;
    while (std::getline(in, line)) {
        if (line.size() >= 66 && line.substr(64) == "  " + release.filename) {
            if (!expected.empty()) throw Error("SHA256SUMS 包含重复条目");
            expected = line.substr(0, 64);
        }
    }
    if (expected.empty() || expected.find_first_not_of("0123456789abcdef") != expected.npos)
        throw Error("找不到安装包的 SHA-256 校验值");
    auto package = dir / release.filename;
    fetch(package, release.version, release.size);
    if (fs::file_size(package) != release.size || sha256_file(package) != expected) throw Error("安装包 SHA-256 校验失败");
    return package;
}

void install_deb(const fs::path &package, const Release &release, bool machine) {
    auto verify = [&](const char *key, const std::string &expected) {
        // dpkg-deb itself invokes the system tar utility by name.
        auto result = run("/usr/bin/dpkg-deb", {"-f", package.string(), key}, {{"PATH", "/usr/bin:/bin"}}, true);
        if (result.status || trim(result.output) != expected) throw Error(std::string("DEB 信息不匹配：") + key);
    };
    verify("Package", "ytd");
    verify("Architecture", "amd64");
    verify("Version", release.version + "-" + std::to_string(release.revision));
    Args args{"install", "-y", package.string()};
    fs::path installer = "/usr/bin/apt-get";
    bool use_pkexec = false;
    if (geteuid() != 0) {
        bool terminal = isatty(STDIN_FILENO) != 0;
        use_pkexec = !terminal && (!env("DISPLAY").empty() || !env("WAYLAND_DISPLAY").empty()) &&
                     access("/usr/bin/pkexec", X_OK) == 0;
        args.insert(args.begin(), installer.string());
        if (!use_pkexec && (machine || !terminal)) args.insert(args.begin(), "-n");
        installer = use_pkexec ? "/usr/bin/pkexec" : "/usr/bin/sudo";
    }
#ifdef YTD_LOCAL_ASSETS
    args.insert(args.begin(), installer.string());
    installer = fs::path(env("YTD_TEST_RELEASE_DIR")) / "mock-apt";
#endif
    int status = run_installer(installer, args);
    if (use_pkexec && status == 126) throw Error("已取消安装");
    if (use_pkexec && status == 127) throw Error("未获得安装授权");
    if (status) throw Error("APT 升级失败，请检查安装日志和管理员权限");
}

void verify_portable(const fs::path &root, const Release &release) {
    auto result = run(root / "ytd", {"version", "--json"}, {}, true);
    if (result.status) throw Error("新版启动器无法运行");
    Document report(result.output), metadata(contents(root / "scripts/ytd-build.json"));
    auto data = json_object_get_member(report.object, "data");
    auto obj = metadata.object;
    if (!json_object_get_boolean_member_with_default(report.object, "ok", false) || !data ||
        !json_node_equal(data, json_parser_get_root(metadata.parser.get())) || field(obj, "name") != "ytd" ||
        field(obj, "version") != release.version || field(obj, "filename") != release.filename ||
        field(obj, "platform") != "linux" || field(obj, "arch") != "amd64" || field(obj, "distribution") != "tar.gz" ||
        json_object_get_int_member_with_default(obj, "revision", 0) != release.revision)
        throw Error("新版启动器与发布信息不匹配");
}

// Lock the actual installation directory, not the symlink used to invoke ytd.
struct DirectoryLock {
    int fd;
    explicit DirectoryLock(const fs::path &root) : fd(open(root.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC)) {
        if (fd < 0) throw Error("无法打开安装目录");
        if (flock(fd, LOCK_EX | LOCK_NB)) {
            close(fd);
            throw Error("已有更新正在运行");
        }
    }
    ~DirectoryLock() { close(fd); }
};

void install_portable(const fs::path &package, const Release &release, const fs::path &root) {
    DirectoryLock lock(root);
    if (!fs::equivalent(root / "ytd", "/proc/self/exe")) throw Error("启动器已变更，请重新执行更新");
    if (!fs::is_directory(fs::symlink_status(root / "scripts"))) throw Error("安装目录 scripts 无效或是软链接");
    if (access(root.c_str(), W_OK) || access((root / "scripts").c_str(), W_OK)) throw Error("安装目录没有写权限");
    TempDirectory stage(root);
    auto unpacked = stage.path / "new";
    fs::create_directory(unpacked);
    extract_update(package, unpacked);
    auto next = unpacked / release.filename.substr(0, release.filename.size() - 7);
    const std::set<fs::path> required{"LICENSE", "scripts/ytd-build.json", "scripts/ytd-dependencies.json",
                                      "scripts/ytd_cli.py", "scripts/ytd_version.py", "scripts/ytd_native_setup.py"};
    auto owned = required;
    for (auto name : generated::script_names) owned.insert(fs::path("scripts") / name);
    std::set<fs::path> incoming;
    for (const auto &entry : fs::recursive_directory_iterator(unpacked)) {
        if (entry.path() == next || entry.path() == next / "scripts") continue;
        auto path = entry.path().lexically_relative(next);
        if (!entry.is_regular_file() || (path != "ytd" && !required.count(path) &&
            !(path.parent_path() == "scripts" && path.extension() == ".py"))) throw Error("更新包目录结构无效");
        incoming.insert(path);
    }
    if (!incoming.erase("ytd") || !std::includes(incoming.begin(), incoming.end(), required.begin(), required.end()))
        throw Error("更新包缺少必要文件");
    verify_portable(next, release);

    // Only manage files listed by this build or its replacement. Never replace
    // the scripts directory: it may contain unrelated files belonging to the user.
    auto files = owned;
    files.insert(incoming.begin(), incoming.end());
    std::vector<fs::path> order(files.begin(), files.end());
    order.emplace_back("ytd");  // replace the running executable last
    auto backup = stage.path / "old";
    fs::create_directories(backup / "scripts");
    for (const auto &file : order) {
        auto status = fs::symlink_status(root / file);
        if (!fs::exists(status)) continue;
        if (!fs::is_regular_file(status) || (file != "ytd" && !owned.count(file)))
            throw Error("不覆盖用户文件或链接：" + file.string());
        fs::copy_file(root / file, backup / file);
    }
    size_t done = 0;
    try {
        for (const auto &file : order) {
            if (file == "ytd" || incoming.count(file)) fs::rename(next / file, root / file);
            else fs::remove(root / file);
            ++done;
        }
        verify_portable(root, release);
    } catch (...) {
        bool restored = true;
        while (done) {
            const auto &file = order[--done];
            std::error_code ec;
            if (fs::exists(backup / file, ec)) fs::rename(backup / file, root / file, ec);
            else if (!ec) fs::remove(root / file, ec);
            if (ec) restored = false;
        }
        if (!restored) {
            stage.path.clear();  // retain the backups for manual recovery
            throw Error("无法完整恢复旧版，备份保留在 " + backup.string());
        }
        throw;
    }
}

struct Installation {
    std::string kind = generated::distribution;
    int revision = std::stoi(generated::revision);
#ifdef YTD_LOCAL_ASSETS
    Installation() {
        if (!env("YTD_TEST_RELEASE_DIR").empty()) {
            kind = env("YTD_TEST_DISTRIBUTION");
            revision = 1;
        }
    }
#endif
};

std::string local_date() {
    std::time_t now = std::time(nullptr);
    std::tm local{};
    char date[11];
    if (!localtime_r(&now, &local) || !std::strftime(date, sizeof(date), "%Y-%m-%d", &local))
        throw Error("无法读取本地日期");
    return date;
}

fs::path cache_file() {
    fs::path root = g_get_user_cache_dir();
    if (!root.is_absolute()) throw Error("缓存目录无效");
    return root / "ytd/update.ini";
}

struct UpdateCache {
    std::unique_ptr<GKeyFile, decltype(&g_key_file_free)> ini{g_key_file_new(), g_key_file_free};

    void load(const fs::path &path) {
        if (fs::is_regular_file(fs::symlink_status(path)) && fs::file_size(path) <= 4096 &&
            !g_key_file_load_from_file(ini.get(), path.c_str(), G_KEY_FILE_NONE, nullptr))
            ini.reset(g_key_file_new());
    }
    std::string get(const char *key) const {
        std::unique_ptr<char, decltype(&g_free)> value(g_key_file_get_string(ini.get(), "update", key, nullptr), g_free);
        return value ? value.get() : "";
    }
    void set(const char *key, const std::string &value) {
        g_key_file_set_string(ini.get(), "update", key, value.c_str());
    }
    void save(const fs::path &path) const {
        if (!g_key_file_save_to_file(ini.get(), path.c_str(), nullptr)) throw Error("无法保存版本缓存");
    }
    void remind(const Installation &installed) const {
        auto version = get("latest_version");
        auto kind = get("distribution");
        auto revision = number(get(kind.empty() || kind == installed.kind ? "latest_revision" : "other_revision"), 99);
        std::string current = generated::product_version;
        if (revision <= 0 || version_key(version, revision) <= version_key(current, installed.revision)) return;
        if (version == current) {
            current += " (r" + std::to_string(installed.revision) + ")";
            version += " (r" + std::to_string(revision) + ")";
        }
        print("发现新版本：" + current + " → " + version + "\n执行 ytd update 即可升级。\n", true);
    }
};

struct DailyAttempt {
    std::string date;
    fs::file_time_type stamp;
};

// Both paths use the same GitHub response. Never use cache data to select an
// installer, and never let a cache failure interfere with a manual update.
Release latest(const fs::path &dir, const std::string &kind, const DailyAttempt *attempt = nullptr) {
    auto input = dir / "release.json";
    fetch(input);
    Document doc(contents(input));
    auto release = release_for(doc, kind);
    try {
        auto path = cache_file();
        fs::create_directories(path.parent_path());
        DirectoryLock lock(path.parent_path());
        // A later manual check, deletion or new day supersedes this request.
        if (attempt && fs::last_write_time(path) != attempt->stamp) return release;
        UpdateCache cache;
        cache.set("last_check_date", attempt ? attempt->date : local_date());
        cache.set("latest_version", release.version);
        cache.set("distribution", kind);
        cache.set("latest_revision", std::to_string(release.revision));
        // DEB and TAR.GZ share one daily request but can have different revisions.
        try {
            auto other = release_for(doc, kind == "deb" ? "tar.gz" : "deb");
            cache.set("other_revision", std::to_string(other.revision));
        } catch (const Error &) { /* No matching package for the other distribution. */ }
        cache.save(path);
    } catch (const std::exception &) {}
    return release;
}

void refresh_async(const std::string &kind, const DailyAttempt &attempt) {
    // The launcher execs Python, so a thread would not survive. Reap only the
    // intermediate process; the one-shot worker must not hold the caller's pipes.
    auto pid = fork();
    if (pid < 0) return;
    if (pid > 0) {
        while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {}
        return;
    }
    if (daemon(0, 0) != 0) _exit(1);
    closefrom(3);
    try {
        TempDirectory temp(fs::absolute(fs::temp_directory_path()));
        latest(temp.path, kind, &attempt);
    } catch (...) { /* Keep the previous result and today's attempt date. */ }
    _exit(0);
}
}

void check_update(bool machine) noexcept {
    try {
        Installation installed;
        if (installed.kind != "deb" && installed.kind != "tar.gz") return;
        auto path = cache_file();
        UpdateCache cache;
        cache.load(path);
        if (!machine) {
            try { cache.remind(installed); }
            catch (const Error &) { /* Ignore malformed cached versions. */ }
        }
        DailyAttempt attempt{local_date(), {}};
        if (cache.get("last_check_date") == attempt.date) return;
        fs::create_directories(path.parent_path());
        {
            // Reserve today's request before launching it, even if the network is down.
            DirectoryLock lock(path.parent_path());
            UpdateCache pending;
            pending.load(path);
            if (pending.get("last_check_date") == attempt.date) return;
            pending.set("last_check_date", attempt.date);
            pending.save(path);
            attempt.stamp = fs::last_write_time(path);
        }
        refresh_async(installed.kind, attempt);
    } catch (...) { /* Version reminders are never a business prerequisite. */ }
}

UpdateResult update_ytd(bool check, bool yes, bool machine) {
    Installation installed;
    std::string kind = installed.kind, current = generated::product_version;
    int revision = installed.revision;
    if (kind == "source") return {R"({"distribution":"source","updated":false,"message":"源码版请在项目目录执行 git pull 更新。"})",
                                  "源码版请在项目目录执行 git pull 更新。\n"};
    if (kind != "deb" && kind != "tar.gz") throw Error("不支持此分发类型");
    TempDirectory temp(fs::absolute(fs::temp_directory_path()));
    auto release = latest(temp.path, kind);
    bool newer = version_key(release.version, release.revision) > version_key(current, revision);
    auto summary = "当前版本：" + current + " (r" + std::to_string(revision) + ")\n最新版本：" + release.version +
                   " (r" + std::to_string(release.revision) + ")\n安装包：" + release.filename +
                   " (" + std::to_string(release.size) + " 字节)\n";
    auto result = [&](const std::string &message, bool updated = false) -> UpdateResult {
        std::string data = "{\"current\":\"" + current + "\",\"current_revision\":" + std::to_string(revision) +
            ",\"latest\":\"" + release.version + "\",\"latest_revision\":" + std::to_string(release.revision) +
            ",\"distribution\":\"" + kind + "\",\"filename\":\"" + release.filename + "\",\"size\":" + std::to_string(release.size) +
            ",\"available\":" + (newer ? "true" : "false") + ",\"updated\":" + (updated ? "true" : "false") + "}";
        return {data, message + "\n"};
    };
    if (!newer) return result(summary + "无需更新。");
    if (check || (machine && !yes)) return result(summary + "有可用更新，请执行 ytd update。");
    if (!machine) print(summary, true);
    if (!yes) {
        print("是否立即更新？[Y/n] ", true);
        std::string answer;
        if (!std::getline(std::cin, answer)) return result("已取消更新。");
        answer = trim(answer);
        if (!answer.empty() && answer != "y" && answer != "Y" && answer != "yes" && answer != "YES")
            return result("已取消更新。");
    }
    auto package = download_package(temp.path, release);
    if (kind == "deb") install_deb(package, release, machine);
    else install_portable(package, release, executable_path().parent_path());
    return result("已更新到 " + release.version + " (r" + std::to_string(release.revision) + ")。", true);
}
