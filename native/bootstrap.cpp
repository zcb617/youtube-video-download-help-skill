#include "bootstrap.hpp"
#include "generated.hpp"
#include <array>
#include <fstream>
#include <memory>
#include <stdexcept>
#ifdef _WIN32
#include <windows.h>
#include <bcrypt.h>
#include <winhttp.h>
#else
#include <archive.h>
#include <archive_entry.h>
#include <curl/curl.h>
#include <openssl/evp.h>
#endif

namespace {
const std::string python_url = generated::python_url;

#ifdef _WIN32
class InternetHandle {
public:
    explicit InternetHandle(HINTERNET handle) : h(handle) {
        if (!h) throw std::runtime_error("Python 下载初始化失败 (WinHTTP " + std::to_string(GetLastError()) + ")");
    }
    ~InternetHandle() { WinHttpCloseHandle(h); }
    HINTERNET h;
};

void download_https(const std::string &url, const fs::path &dest) {
    auto value = wide(url);
    URL_COMPONENTS parts{};
    parts.dwStructSize = sizeof(parts);
    parts.dwHostNameLength = parts.dwUrlPathLength = parts.dwExtraInfoLength = DWORD(-1);
    if (!WinHttpCrackUrl(value.c_str(), 0, 0, &parts) || parts.nScheme != INTERNET_SCHEME_HTTPS)
        throw std::runtime_error("独立 Python 的下载地址必须使用 HTTPS");
    InternetHandle session(WinHttpOpen(L"ytd setup/1", WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
                                       WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
    WinHttpSetTimeouts(session.h, 15000, 15000, 30000, 30000);
    const auto host = std::wstring(parts.lpszHostName, parts.dwHostNameLength);
    auto path = std::wstring(parts.lpszUrlPath, parts.dwUrlPathLength);
    if (parts.dwExtraInfoLength) path.append(parts.lpszExtraInfo, parts.dwExtraInfoLength);
    InternetHandle connection(WinHttpConnect(session.h, host.c_str(), parts.nPort, 0));
    InternetHandle request(WinHttpOpenRequest(connection.h, L"GET", path.c_str(), nullptr, WINHTTP_NO_REFERER,
                                              WINHTTP_DEFAULT_ACCEPT_TYPES, WINHTTP_FLAG_SECURE));
    DWORD redirect = WINHTTP_OPTION_REDIRECT_POLICY_DISALLOW_HTTPS_TO_HTTP;
    if (!WinHttpSetOption(request.h, WINHTTP_OPTION_REDIRECT_POLICY, &redirect, sizeof(redirect)) ||
        !WinHttpSendRequest(request.h, WINHTTP_NO_ADDITIONAL_HEADERS, 0, WINHTTP_NO_REQUEST_DATA, 0, 0, 0) ||
        !WinHttpReceiveResponse(request.h, nullptr))
        throw std::runtime_error("独立 Python 下载失败 (WinHTTP " + std::to_string(GetLastError()) + ")");
    DWORD status = 0, size = sizeof(status);
    if (!WinHttpQueryHeaders(request.h, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                             WINHTTP_HEADER_NAME_BY_INDEX, &status, &size, WINHTTP_NO_HEADER_INDEX) || status != 200)
        throw std::runtime_error("独立 Python 下载失败 (HTTP " + std::to_string(status) + ")");
    std::ofstream out(dest, std::ios::binary);
    out.exceptions(std::ios::badbit | std::ios::failbit);
    char buffer[65536];
    DWORD bytes;
    size_t total = 0;
    do {
        if (!WinHttpReadData(request.h, buffer, sizeof(buffer), &bytes))
            throw std::runtime_error("独立 Python 下载中断 (WinHTTP " + std::to_string(GetLastError()) + ")");
        total += bytes;
        if (total > 256 * 1024 * 1024) throw std::runtime_error("独立 Python 安装文件超出大小限制");
        out.write(buffer, bytes);
    } while (bytes);
    out.close();
}

std::array<unsigned char, 32> hash_file(std::ifstream &source) {
    struct Algorithm {
        BCRYPT_ALG_HANDLE h{};
        ~Algorithm() { if (h) BCryptCloseAlgorithmProvider(h, 0); }
    } algorithm;
    struct Hash {
        BCRYPT_HASH_HANDLE h{};
        ~Hash() { if (h) BCryptDestroyHash(h); }
    } hash;
    std::array<unsigned char, 32> result{};
    if (BCryptOpenAlgorithmProvider(&algorithm.h, BCRYPT_SHA256_ALGORITHM, nullptr, 0) ||
        BCryptCreateHash(algorithm.h, &hash.h, nullptr, 0, nullptr, 0, 0))
        throw std::runtime_error("无法初始化 SHA-256");
    unsigned char buffer[65536];
    while (source.read(reinterpret_cast<char *>(buffer), sizeof(buffer)) || source.gcount())
        if (BCryptHashData(hash.h, buffer, static_cast<ULONG>(source.gcount()), 0))
            throw std::runtime_error("无法计算 SHA-256");
    if (BCryptFinishHash(hash.h, result.data(), result.size(), 0)) throw std::runtime_error("无法完成 SHA-256");
    return result;
}

void extract(const fs::path &input, const fs::path &dest) {
    // Windows 10 (1803+) and Windows 11 ship bsdtar as an OS facility. Do
    // not resolve it from PATH (or the caller's current directory).
    std::wstring system(32768, L'\0');
    auto size = GetSystemDirectoryW(system.data(), static_cast<UINT>(system.size()));
    if (!size || size >= system.size()) throw std::runtime_error("找不到 Windows 系统目录");
    system.resize(size);
    auto tar = fs::path(system) / L"tar.exe";
    if (run(tar, {"-xf", path_text(input), "-C", path_text(dest)}).status != 0)
        throw std::runtime_error("解压独立 Python 失败");
}
#else
struct Download {
    std::ofstream out;
    size_t remaining;
};
size_t curl_write(char *buffer, size_t size, size_t count, void *stream) {
    auto &file = *static_cast<Download *>(stream);
    if (size && count > file.remaining / size) return 0;
    file.remaining -= size * count;
    file.out.write(buffer, static_cast<std::streamsize>(size * count));
    return file.out ? size * count : 0;
}
void download_https(const std::string &url, const fs::path &dest, size_t limit = 256 * 1024 * 1024, long seconds = 900) {
    if (url.rfind("https://", 0) != 0) throw std::runtime_error("下载地址必须使用 HTTPS");
    Download file{std::ofstream(dest, std::ios::binary), limit};
    if (!file.out) throw std::runtime_error("无法写入下载文件");
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> curl(curl_easy_init(), curl_easy_cleanup);
    if (!curl) throw std::runtime_error("无法初始化下载");
    curl_easy_setopt(curl.get(), CURLOPT_URL, url.c_str());
#if LIBCURL_VERSION_NUM >= 0x075500
    curl_easy_setopt(curl.get(), CURLOPT_PROTOCOLS_STR, "https");
    curl_easy_setopt(curl.get(), CURLOPT_REDIR_PROTOCOLS_STR, "https");
#else
    curl_easy_setopt(curl.get(), CURLOPT_PROTOCOLS, CURLPROTO_HTTPS);
    curl_easy_setopt(curl.get(), CURLOPT_REDIR_PROTOCOLS, CURLPROTO_HTTPS);
#endif
    curl_easy_setopt(curl.get(), CURLOPT_FOLLOWLOCATION, 1L);
    curl_easy_setopt(curl.get(), CURLOPT_MAXREDIRS, 8L);
    curl_easy_setopt(curl.get(), CURLOPT_FAILONERROR, 1L);
    curl_easy_setopt(curl.get(), CURLOPT_CONNECTTIMEOUT, 20L);
    curl_easy_setopt(curl.get(), CURLOPT_TIMEOUT, seconds);
    curl_easy_setopt(curl.get(), CURLOPT_MAXFILESIZE_LARGE, static_cast<curl_off_t>(limit));
    curl_easy_setopt(curl.get(), CURLOPT_USERAGENT, generated::version);
    curl_easy_setopt(curl.get(), CURLOPT_WRITEFUNCTION, curl_write);
    curl_easy_setopt(curl.get(), CURLOPT_WRITEDATA, &file);
    auto status = curl_easy_perform(curl.get());
    file.out.close();
    long code = 0;
    curl_easy_getinfo(curl.get(), CURLINFO_RESPONSE_CODE, &code);
    if (code == 404 && url.find("/releases/latest") != std::string::npos)
        throw std::runtime_error("GitHub 暂无可访问的最新发布版本（HTTP 404）");
    if (status != CURLE_OK || code != 200)
        throw std::runtime_error("下载失败 (HTTP " + std::to_string(code) + ")：" + curl_easy_strerror(status));
    if (!file.out) throw std::runtime_error("写入下载文件失败");
}

std::array<unsigned char, 32> hash_file(std::ifstream &source) {
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx(EVP_MD_CTX_new(), EVP_MD_CTX_free);
    std::array<unsigned char, 32> result{};
    if (!ctx || EVP_DigestInit_ex(ctx.get(), EVP_sha256(), nullptr) != 1) throw std::runtime_error("无法初始化 SHA-256");
    char buffer[65536];
    while (source.read(buffer, sizeof(buffer)) || source.gcount())
        if (EVP_DigestUpdate(ctx.get(), buffer, static_cast<size_t>(source.gcount())) != 1)
            throw std::runtime_error("无法计算 SHA-256");
    if (EVP_DigestFinal_ex(ctx.get(), result.data(), nullptr) != 1) throw std::runtime_error("无法完成 SHA-256");
    return result;
}

fs::path safe_relative(const char *name) {
    fs::path path(name);
    auto normalized = path.lexically_normal();
    if (normalized.is_absolute() || normalized.empty() || *normalized.begin() == "..")
        throw std::runtime_error("安装文件包含无效路径");
    return normalized;
}
void extract(const fs::path &input, const fs::path &dest, bool update = false) {
    size_t entries = 0;
    int64_t remaining = 128 * 1024 * 1024;
    std::unique_ptr<archive, decltype(&archive_read_free)> reader(archive_read_new(), archive_read_free);
    std::unique_ptr<archive, decltype(&archive_write_free)> writer(archive_write_disk_new(), archive_write_free);
    archive_read_support_filter_gzip(reader.get());
    archive_read_support_format_tar(reader.get());
    archive_write_disk_set_options(writer.get(), ARCHIVE_EXTRACT_PERM | ARCHIVE_EXTRACT_SECURE_SYMLINKS | ARCHIVE_EXTRACT_SECURE_NODOTDOT);
    auto check = [](int result, archive *handle) {
        if (result != ARCHIVE_OK) {
            auto reason = archive_error_string(handle);
            throw std::runtime_error(std::string("解压安装文件失败") + (reason ? ": " + std::string(reason) : ""));
        }
    };
    check(archive_read_open_filename(reader.get(), input.c_str(), 65536), reader.get());
    for (;;) {
        archive_entry *entry{};
        auto code = archive_read_next_header(reader.get(), &entry);
        if (code == ARCHIVE_EOF) break;
        check(code, reader.get());
        auto relative = safe_relative(archive_entry_pathname(entry));
        auto kind = archive_entry_filetype(entry);
        const auto *hardlink = archive_entry_hardlink(entry);
        if (update) {
            auto size = archive_entry_size(entry);
            if (++entries > 1024 || size < 0 || size > remaining || hardlink || archive_entry_symlink(entry) ||
                (kind != AE_IFREG && kind != AE_IFDIR) || relative == "." || fs::exists(dest / relative))
                throw std::runtime_error("更新包包含非法或重复条目");
            remaining -= size;
        }
        if (!hardlink && kind != AE_IFDIR && kind != AE_IFREG && kind != AE_IFLNK)
            throw std::runtime_error("独立 Python 安装文件包含不支持的条目");
        if (const auto *link = archive_entry_symlink(entry)) safe_relative((relative.parent_path() / link).c_str());
        if (hardlink) archive_entry_set_hardlink(entry, (dest / safe_relative(hardlink)).c_str());
        archive_entry_set_pathname(entry, (dest / relative).c_str());
        archive_entry_set_perm(entry, archive_entry_perm(entry) & (update ? 0755 : 0777));
        check(archive_write_header(writer.get(), entry), writer.get());
        if (kind == AE_IFREG && !hardlink) {
            for (;;) {
                const void *bytes;
                size_t size;
                la_int64_t offset;
                code = archive_read_data_block(reader.get(), &bytes, &size, &offset);
                if (code == ARCHIVE_EOF) break;
                check(code, reader.get());
                check(static_cast<int>(archive_write_data_block(writer.get(), bytes, size, offset)), writer.get());
            }
        }
        check(archive_write_finish_entry(writer.get()), writer.get());
    }
    check(archive_write_close(writer.get()), writer.get());
}
#endif

void download(const fs::path &dest) {
#ifdef YTD_LOCAL_ASSETS
    if (python_url.rfind("file://", 0) == 0) {
        // File URLs for developer fixture builds only; still verify the pinned digest.
        auto path = python_url.substr(7);
        std::string decoded;
        for (size_t i = 0; i < path.size(); ++i) {
            if (path[i] == '%' && i + 2 < path.size()) {
                decoded += static_cast<char>(std::stoul(path.substr(i + 1, 2), nullptr, 16));
                i += 2;
            } else decoded += path[i];
        }
#ifdef _WIN32
        if (decoded.size() > 2 && decoded[0] == '/' && decoded[2] == ':') decoded = decoded.substr(1);
#endif
        fs::copy_file(utf8_path(decoded), dest);
        return;
    }
#endif
    download_https(python_url, dest);
}
}

fs::path managed_python(const fs::path &data) {
    return data / "runtime" / "python" / generated::python_version / generated::python_entry;
}

#ifndef _WIN32
void fetch_https(const std::string &url, const fs::path &dest, size_t limit, long seconds) {
    download_https(url, dest, limit, seconds);
}
void extract_update(const fs::path &input, const fs::path &dest) { extract(input, dest, true); }
#endif

std::string sha256_file(const fs::path &input) {
    std::ifstream source(input, std::ios::binary);
    if (!source) throw std::runtime_error("无法打开安装文件");
    const auto hash = hash_file(source);
    if (source.bad()) throw std::runtime_error("读取安装文件失败");
    source.close();
    std::string hex;
    for (auto byte : hash) {
        hex += "0123456789abcdef"[byte >> 4];
        hex += "0123456789abcdef"[byte & 15];
    }
    return hex;
}

fs::path install_python(const fs::path &data) {
    auto parent = data / "runtime" / "python";
    TempDirectory stage(parent);
    auto input = stage.path / "python.tar.gz";
    print("正在下载并验证独立 Python " + std::string(generated::python_version) + "…\n", true);
    download(input);
    if (sha256_file(input) != generated::python_sha256) throw std::runtime_error("独立 Python SHA-256 校验失败");
    auto unpacked = stage.path / "unpacked";
    fs::create_directory(unpacked);
    extract(input, unpacked);
    auto candidate = unpacked / generated::python_entry;
    if (!fs::is_regular_file(candidate) || !fs::is_regular_file(fs::canonical(candidate)))
        throw std::runtime_error("独立 Python 安装文件没有解释器");
    // Validate staged content before replacing an unusable managed installation.
    if (run(candidate, {"-I", "-B", "-c", "import ssl, venv"}, {}, true).status != 0)
        throw std::runtime_error("独立 Python 无法运行，请检查系统兼容性");
    auto installed = parent / generated::python_version;
    if (fs::exists(installed)) fs::rename(installed, stage.path / "previous");
    try {
        fs::rename(unpacked, installed);
    } catch (...) {
        if (fs::exists(stage.path / "previous")) fs::rename(stage.path / "previous", installed);
        throw;
    }
    return managed_python(data);
}
