// One-shot x64 injector for the opt-in OpenGL capture DLL.
// Verifies process executable path (and optional creation time) before injecting.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <tlhelp32.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

static bool is_module_loaded(DWORD pid, const std::wstring& dll_norm) {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid);
    if (snap == INVALID_HANDLE_VALUE) return false;
    MODULEENTRY32W me;
    me.dwSize = sizeof(me);
    bool found = false;
    const wchar_t* target_base = wcsrchr(dll_norm.c_str(), L'\\');
    target_base = target_base ? (target_base + 1) : dll_norm.c_str();
    if (Module32FirstW(snap, &me)) {
        do {
            if (_wcsicmp(me.szExePath, dll_norm.c_str()) == 0 ||
                _wcsicmp(me.szModule, target_base) == 0) {
                found = true;
                break;
            }
        } while (Module32NextW(snap, &me));
    }
    CloseHandle(snap);
    return found;
}

static bool ping_pipe(DWORD pid, std::string& out_reply) {
    char pname[128];
    std::snprintf(pname, sizeof(pname), "\\\\.\\pipe\\mcpy-gl-capture-%lu", static_cast<unsigned long>(pid));
    if (!WaitNamedPipeA(pname, 200)) return false;
    HANDLE h = CreateFileA(pname, GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_EXISTING, 0, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    const char* req = "PING\n";
    DWORD written = 0;
    BOOL wok = WriteFile(h, req, 5, &written, nullptr);
    char buf[2048];
    DWORD read = 0;
    BOOL rok = wok ? ReadFile(h, buf, sizeof(buf) - 1, &read, nullptr) : FALSE;
    CloseHandle(h);
    if (!rok || read == 0) return false;
    buf[read] = '\0';
    while (read > 0 && (buf[read - 1] == '\n' || buf[read - 1] == '\r')) buf[--read] = '\0';
    out_reply = buf;
    return true;
}

static bool normalize_path(const wchar_t* input, std::wstring& out) {
    wchar_t full[32768];
    DWORD len = GetFullPathNameW(input, 32768, full, nullptr);
    if (len == 0 || len >= 32768) return false;
    out.assign(full, len);
    return true;
}

int wmain(int argc, wchar_t** argv) {
    DWORD pid = 0;
    const wchar_t* dll_path = nullptr;
    const wchar_t* expected_exe = nullptr;
    double expected_created = -1.0;

    for (int i = 1; i < argc; ++i) {
        if (wcscmp(argv[i], L"--pid") == 0 && i + 1 < argc) {
            pid = static_cast<DWORD>(_wtoi(argv[++i]));
        } else if (wcscmp(argv[i], L"--dll") == 0 && i + 1 < argc) {
            dll_path = argv[++i];
        } else if (wcscmp(argv[i], L"--expected-exe") == 0 && i + 1 < argc) {
            expected_exe = argv[++i];
        } else if (wcscmp(argv[i], L"--expected-created") == 0 && i + 1 < argc) {
            expected_created = _wtof(argv[++i]);
        } else {
            std::fwprintf(stderr, L"Unknown or incomplete argument: %ls\n", argv[i]);
            return 2;
        }
    }
    if (pid == 0 || !dll_path || !expected_exe) {
        std::fwprintf(stderr, L"Usage: mcpy-gl-injector.exe --pid <pid> --dll <dll_path> --expected-exe <exe_path> [--expected-created <unix_ts>]\n");
        return 2;
    }
    if (GetFileAttributesW(dll_path) == INVALID_FILE_ATTRIBUTES) {
        std::fwprintf(stderr, L"DLL not found: %ls\n", dll_path);
        return 2;
    }

    HANDLE hProc = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid);
    if (!hProc) {
        std::fwprintf(stderr, L"OpenProcess(%lu) failed: %lu\n", pid, GetLastError());
        return 1;
    }

    // 校验目标进程身份（镜像路径与创建时间），拒绝向复用 PID 或无关进程注入。
    wchar_t actual_buf[32768] = {0};
    DWORD actual_len = 32768;
    if (!QueryFullProcessImageNameW(hProc, 0, actual_buf, &actual_len)) {
        std::fwprintf(stderr, L"QueryFullProcessImageNameW failed: %lu\n", GetLastError());
        CloseHandle(hProc);
        return 1;
    }
    std::wstring actual_norm, expected_norm;
    if (!normalize_path(actual_buf, actual_norm) || !normalize_path(expected_exe, expected_norm) ||
        _wcsicmp(actual_norm.c_str(), expected_norm.c_str()) != 0) {
        std::fwprintf(stderr, L"Target executable mismatch; refusing injection\n");
        CloseHandle(hProc);
        return 3;
    }

    if (expected_created > 0.0) {
        FILETIME ft_create, ft_exit, ft_kernel, ft_user;
        if (!GetProcessTimes(hProc, &ft_create, &ft_exit, &ft_kernel, &ft_user)) {
            std::fwprintf(stderr, L"GetProcessTimes failed: %lu\n", GetLastError());
            CloseHandle(hProc);
            return 1;
        }
        ULARGE_INTEGER ui;
        ui.LowPart = ft_create.dwLowDateTime;
        ui.HighPart = ft_create.dwHighDateTime;
        double actual_created = static_cast<double>(ui.QuadPart) / 1e7 - 11644473600.0;
        if (std::fabs(actual_created - expected_created) > 0.05) {
            std::fwprintf(stderr, L"Target process creation time mismatch; refusing injection\n");
            CloseHandle(hProc);
            return 3;
        }
    }

    std::wstring dll_norm;
    if (!normalize_path(dll_path, dll_norm)) {
        std::fwprintf(stderr, L"Failed to normalize DLL path\n");
        CloseHandle(hProc);
        return 2;
    }

    // 按目标 PID 加跨进程命名互斥，防止多个 CLI 进程并发首次挂载重复调用 LoadLibraryW。
    wchar_t mutex_name[128];
    std::swprintf(mutex_name, 128, L"Local\\mcpy-gl-inject-lock-%lu", static_cast<unsigned long>(pid));
    HANDLE hMutex = CreateMutexW(nullptr, FALSE, mutex_name);
    if (!hMutex) {
        std::fwprintf(stderr, L"CreateMutexW failed: %lu\n", GetLastError());
        CloseHandle(hProc);
        return 1;
    }
    DWORD lock_wait = WaitForSingleObject(hMutex, 10000);
    if (lock_wait != WAIT_OBJECT_0 && lock_wait != WAIT_ABANDONED) {
        std::fwprintf(stderr, L"Timed out waiting for injection lock on PID %lu\n", pid);
        CloseHandle(hMutex);
        CloseHandle(hProc);
        return 1;
    }
    struct MutexGuard {
        HANDLE h;
        ~MutexGuard() {
            if (h) {
                ReleaseMutex(h);
                CloseHandle(h);
            }
        }
    } lock_guard{hMutex};

    // 幂等检查：管道已就绪或 DLL 已加载时不再重复 LoadLibraryW，保证模块引用计数恒为 1。
    std::string ping_reply;
    if (ping_pipe(pid, ping_reply)) {
        CloseHandle(hProc);
        std::printf("{\"ok\":true,\"pid\":%lu,\"already_attached\":true,\"ping\":%s}\n",
                    static_cast<unsigned long>(pid), ping_reply.c_str());
        return 0;
    }
    if (is_module_loaded(pid, dll_norm)) {
        for (int i = 0; i < 30; ++i) {
            if (ping_pipe(pid, ping_reply)) {
                CloseHandle(hProc);
                std::printf("{\"ok\":true,\"pid\":%lu,\"already_attached\":true,\"ping\":%s}\n",
                            static_cast<unsigned long>(pid), ping_reply.c_str());
                return 0;
            }
            if (!is_module_loaded(pid, dll_norm)) {
                // 旧实例刚刚完成热卸载，允许继续执行全新的 LoadLibraryW。
                break;
            }
            Sleep(100);
        }
        if (is_module_loaded(pid, dll_norm)) {
            CloseHandle(hProc);
            std::fwprintf(stderr, L"OpenGL capture DLL is already loaded in PID %lu but pipe is unavailable\n", pid);
            return 1;
        }
    }

    size_t bytes = (dll_norm.size() + 1) * sizeof(wchar_t);
    LPVOID remote_mem = VirtualAllocEx(hProc, nullptr, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!remote_mem) {
        std::fwprintf(stderr, L"VirtualAllocEx failed: %lu\n", GetLastError());
        CloseHandle(hProc);
        return 1;
    }
    if (!WriteProcessMemory(hProc, remote_mem, dll_norm.c_str(), bytes, nullptr)) {
        std::fwprintf(stderr, L"WriteProcessMemory failed: %lu\n", GetLastError());
        VirtualFreeEx(hProc, remote_mem, 0, MEM_RELEASE);
        CloseHandle(hProc);
        return 1;
    }

    HMODULE k32 = GetModuleHandleW(L"kernel32.dll");
    LPTHREAD_START_ROUTINE load_lib = reinterpret_cast<LPTHREAD_START_ROUTINE>(GetProcAddress(k32, "LoadLibraryW"));
    HANDLE hThread = CreateRemoteThread(hProc, nullptr, 0, load_lib, remote_mem, 0, nullptr);
    if (!hThread) {
        std::fwprintf(stderr, L"CreateRemoteThread failed: %lu\n", GetLastError());
        VirtualFreeEx(hProc, remote_mem, 0, MEM_RELEASE);
        CloseHandle(hProc);
        return 1;
    }
    DWORD wait_res = WaitForSingleObject(hThread, 10000);
    DWORD exit_code = 0;
    GetExitCodeThread(hThread, &exit_code);
    CloseHandle(hThread);
    VirtualFreeEx(hProc, remote_mem, 0, MEM_RELEASE);
    CloseHandle(hProc);

    if (wait_res != WAIT_OBJECT_0 || exit_code == 0) {
        std::fwprintf(stderr, L"LoadLibraryW failed in remote process (wait=%lu, exit=%lu)\n", wait_res, exit_code);
        return 1;
    }

    for (int i = 0; i < 50; ++i) {
        if (ping_pipe(pid, ping_reply)) {
            std::printf("{\"ok\":true,\"pid\":%lu,\"already_attached\":false,\"ping\":%s}\n",
                        static_cast<unsigned long>(pid), ping_reply.c_str());
            return 0;
        }
        Sleep(100);
    }

    std::fwprintf(stderr, L"DLL loaded but capture pipe did not become ready\n");
    return 1;
}
