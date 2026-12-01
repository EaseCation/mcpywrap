// Opt-in in-process OpenGL framebuffer capture helper for owned Windows game sessions.
// Hooks gdi32full!SwapBuffers and opengl32!wglSwapBuffers via MinHook (x64) so frames
// can be read directly from the game's OpenGL backbuffer without DWM composition,
// virtual-desktop switching, or foreground activation (including while locked).
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <gl/gl.h>
#include "minhook/include/MinHook.h"

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <sstream>
#include <string>
#include <vector>

#ifndef GL_BGRA_EXT
#define GL_BGRA_EXT 0x80E1
#endif
#ifndef GL_FRAMEBUFFER_BINDING
#define GL_FRAMEBUFFER_BINDING 0x8CA6
#endif
#ifndef GL_READ_FRAMEBUFFER_BINDING
#define GL_READ_FRAMEBUFFER_BINDING 0x8CAA
#endif
#ifndef GL_PIXEL_PACK_BUFFER
#define GL_PIXEL_PACK_BUFFER 0x88EB
#endif
#ifndef GL_PIXEL_PACK_BUFFER_BINDING
#define GL_PIXEL_PACK_BUFFER_BINDING 0x88ED
#endif

static constexpr uint32_t SHM_MAGIC = 0x4D434731u; // 'MCG1'
static constexpr uint32_t SHM_HEADER_BYTES = 32;
static constexpr int PROTOCOL_VERSION = 1;
static constexpr size_t MAX_CAPTURE_PIXELS = 16u * 1024u * 1024u;

typedef BOOL(WINAPI* SwapBuffers_t)(HDC);
typedef void(APIENTRY* PFNGLBINDBUFFERPROC)(GLenum target, GLuint buffer);

struct ShotResult {
    bool ok = false;
    std::string error;
    std::string source;
    uint64_t frame = 0;
    int width = 0;
    int height = 0;
    uint32_t data_size = 0;
    std::string shm_name;
    uint64_t shm_seq = 0;
    GLenum gl_error = GL_NO_ERROR;
    int cur_fbo = 0;
    int read_fbo = 0;
    uint64_t non_black = 0;
    uint64_t non_white = 0;
    bool blank_frame = false;
    double mean_r = 0.0;
    double mean_g = 0.0;
    double mean_b = 0.0;
    int64_t elapsed_ms = 0;
};

struct PendingShot {
    std::mutex mu;
    std::condition_variable cv;
    bool done = false;
    ShotResult result;
};

static HMODULE g_self = nullptr;
static SwapBuffers_t g_orig_gdi32full_swap = nullptr;
static SwapBuffers_t g_orig_wgl_swap = nullptr;
static void* g_target_gdi32full = nullptr;
static void* g_target_wgl = nullptr;
static bool g_mh_initialized = false;

static std::atomic<bool> g_unloading{false};
static std::atomic<bool> g_stop_pipe{false};
static std::atomic<int> g_active_swap_calls{0};
static std::atomic<uint64_t> g_frames_total{0};
static std::atomic<uint64_t> g_frames_window{0};
static std::atomic<int64_t> g_window_start_ms{0};
static std::atomic<int64_t> g_last_swap_ms{0};
static std::atomic<int64_t> g_last_swap_duration_ms{0};
static std::atomic<double> g_fps{0.0};
static std::atomic<int> g_last_w{0};
static std::atomic<int> g_last_h{0};
static std::atomic<int> g_last_fbo{0};
static std::atomic<int> g_last_source{0}; // 1=gdi32full, 2=wgl

static std::mutex g_shot_mu;
static PendingShot* g_pending_shot = nullptr;

static std::mutex g_shm_mu;
static HANDLE g_shm_handle = nullptr;
static uint8_t* g_shm_view = nullptr;
static size_t g_shm_capacity = 0;
static std::string g_shm_name;
static uint64_t g_shm_seq = 0;
static std::vector<uint8_t> g_bgra_scratch;

static HANDLE g_pipe_thread = nullptr;
static thread_local int g_reentry_depth = 0;

static int64_t now_ms() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

static std::string make_pipe_name() {
    char buf[128];
    std::snprintf(buf, sizeof(buf), "\\\\.\\pipe\\mcpy-gl-capture-%lu",
                  static_cast<unsigned long>(GetCurrentProcessId()));
    return buf;
}

static std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (char c : s) {
        if (c == '\\') out += "\\\\";
        else if (c == '"') out += "\\\"";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else out.push_back(c);
    }
    return out;
}

static bool ensure_shm(size_t required_bytes) {
    std::lock_guard<std::mutex> lk(g_shm_mu);
    if (g_shm_view && g_shm_capacity >= required_bytes) {
        return true;
    }
    if (g_shm_view) {
        UnmapViewOfFile(g_shm_view);
        g_shm_view = nullptr;
    }
    if (g_shm_handle) {
        CloseHandle(g_shm_handle);
        g_shm_handle = nullptr;
    }
    g_shm_capacity = 0;

    size_t alloc_size = required_bytes < (4u << 20)
        ? (4u << 20)
        : ((required_bytes + ((1u << 20) - 1)) & ~((1u << 20) - 1));
    ++g_shm_seq;
    char name_buf[128];
    std::snprintf(name_buf, sizeof(name_buf), "Local\\mcpy-gl-frame-%lu-%llu",
                  static_cast<unsigned long>(GetCurrentProcessId()),
                  static_cast<unsigned long long>(g_shm_seq));

    HANDLE h = CreateFileMappingA(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE,
                                  static_cast<DWORD>((alloc_size >> 32) & 0xFFFFFFFFu),
                                  static_cast<DWORD>(alloc_size & 0xFFFFFFFFu),
                                  name_buf);
    if (!h) return false;
    void* view = MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, alloc_size);
    if (!view) {
        CloseHandle(h);
        return false;
    }
    g_shm_handle = h;
    g_shm_view = static_cast<uint8_t*>(view);
    g_shm_capacity = alloc_size;
    g_shm_name = name_buf;
    return true;
}

static void close_shm() {
    std::lock_guard<std::mutex> lk(g_shm_mu);
    if (g_shm_view) {
        UnmapViewOfFile(g_shm_view);
        g_shm_view = nullptr;
    }
    if (g_shm_handle) {
        CloseHandle(g_shm_handle);
        g_shm_handle = nullptr;
    }
    g_shm_capacity = 0;
    g_shm_name.clear();
}

static void execute_capture_on_render_thread(HDC hdc, const char* source_name, uint64_t frame_idx, ShotResult& res) {
    int64_t t0 = now_ms();
    res.source = source_name;
    res.frame = frame_idx;

    HWND hwnd = WindowFromDC(hdc);
    RECT cr = {0, 0, 0, 0};
    if (hwnd) GetClientRect(hwnd, &cr);
    int w = cr.right - cr.left;
    int h = cr.bottom - cr.top;

    GLint vp[4] = {0, 0, 0, 0};
    glGetIntegerv(GL_VIEWPORT, vp);
    if (w <= 0 || h <= 0) {
        w = vp[2];
        h = vp[3];
    }
    res.width = w;
    res.height = h;

    if (w <= 0 || h <= 0 || static_cast<size_t>(w) * static_cast<size_t>(h) > MAX_CAPTURE_PIXELS) {
        res.ok = false;
        res.error = "Invalid OpenGL viewport/client size";
        res.elapsed_ms = now_ms() - t0;
        return;
    }

    // 清空读取前残留的 GL 错误，避免把游戏自身无关状态误报为截图错误。
    while (glGetError() != GL_NO_ERROR) {}

    GLint cur_fbo = 0;
    GLint read_fbo = 0;
    GLint prev_read_buf = GL_BACK;
    GLint prev_pack_align = 4;
    GLint prev_pack_row_len = 0;
    GLint prev_pack_skip_px = 0;
    GLint prev_pack_skip_rows = 0;
    GLint prev_pbo = 0;

    glGetIntegerv(GL_FRAMEBUFFER_BINDING, &cur_fbo);
    glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &read_fbo);
    glGetIntegerv(GL_READ_BUFFER, &prev_read_buf);
    glGetIntegerv(GL_PACK_ALIGNMENT, &prev_pack_align);
    glGetIntegerv(GL_PACK_ROW_LENGTH, &prev_pack_row_len);
    glGetIntegerv(GL_PACK_SKIP_PIXELS, &prev_pack_skip_px);
    glGetIntegerv(GL_PACK_SKIP_ROWS, &prev_pack_skip_rows);
    glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &prev_pbo);

    res.cur_fbo = cur_fbo;
    res.read_fbo = read_fbo;

    PFNGLBINDBUFFERPROC pglBindBuffer = nullptr;
    if (prev_pbo != 0) {
        pglBindBuffer = reinterpret_cast<PFNGLBINDBUFFERPROC>(wglGetProcAddress("glBindBuffer"));
        if (pglBindBuffer) pglBindBuffer(GL_PIXEL_PACK_BUFFER, 0);
    }

    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glPixelStorei(GL_PACK_ROW_LENGTH, 0);
    glPixelStorei(GL_PACK_SKIP_PIXELS, 0);
    glPixelStorei(GL_PACK_SKIP_ROWS, 0);
    if (read_fbo == 0) {
        glReadBuffer(GL_BACK);
    }

    size_t bgra_bytes = static_cast<size_t>(w) * static_cast<size_t>(h) * 4u;
    if (g_bgra_scratch.size() < bgra_bytes) {
        g_bgra_scratch.resize(bgra_bytes);
    }

    glReadPixels(0, 0, w, h, GL_BGRA_EXT, GL_UNSIGNED_BYTE, g_bgra_scratch.data());
    GLenum gl_err = glGetError();
    res.gl_error = gl_err;

    // 立即恢复 GL 像素存储与缓冲绑定状态，不污染游戏渲染管线。
    if (read_fbo == 0) {
        glReadBuffer(prev_read_buf);
    }
    glPixelStorei(GL_PACK_ALIGNMENT, prev_pack_align);
    glPixelStorei(GL_PACK_ROW_LENGTH, prev_pack_row_len);
    glPixelStorei(GL_PACK_SKIP_PIXELS, prev_pack_skip_px);
    glPixelStorei(GL_PACK_SKIP_ROWS, prev_pack_skip_rows);
    if (prev_pbo != 0 && pglBindBuffer) {
        pglBindBuffer(GL_PIXEL_PACK_BUFFER, static_cast<GLuint>(prev_pbo));
    }

    if (gl_err != GL_NO_ERROR) {
        res.ok = false;
        res.error = "glReadPixels failed";
        res.elapsed_ms = now_ms() - t0;
        return;
    }

    // 垂直翻转并直接打包为带 0x00 行过滤字节的顶向下 RGB24 PNG scanlines 写入共享内存。
    uint32_t row_stride = static_cast<uint32_t>(w) * 3u + 1u;
    uint32_t scanline_bytes = row_stride * static_cast<uint32_t>(h);
    if (!ensure_shm(SHM_HEADER_BYTES + scanline_bytes)) {
        res.ok = false;
        res.error = "CreateFileMapping failed";
        res.elapsed_ms = now_ms() - t0;
        return;
    }

    uint64_t non_black = 0;
    uint64_t non_white = 0;
    uint64_t sum_r = 0, sum_g = 0, sum_b = 0;

    {
        std::lock_guard<std::mutex> lk(g_shm_mu);
        // 先将 format 置为 0（writing），写完帧头与像素后再发布 format=1，配合调用方双检防撕裂。
        volatile uint32_t* hdr_words = reinterpret_cast<volatile uint32_t*>(g_shm_view);
        hdr_words[7] = 0u;
        MemoryBarrier();

        uint32_t hdr[8] = {
            SHM_MAGIC,
            static_cast<uint32_t>(w),
            static_cast<uint32_t>(h),
            row_stride,
            scanline_bytes,
            static_cast<uint32_t>(frame_idx & 0xFFFFFFFFu),
            static_cast<uint32_t>((frame_idx >> 32) & 0xFFFFFFFFu),
            0u
        };
        std::memcpy(g_shm_view, hdr, SHM_HEADER_BYTES);
        uint8_t* dst = g_shm_view + SHM_HEADER_BYTES;
        const size_t src_row_bytes = static_cast<size_t>(w) * 4u;

        for (int y = 0; y < h; ++y) {
            const uint8_t* src = g_bgra_scratch.data() + static_cast<size_t>(h - 1 - y) * src_row_bytes;
            uint8_t* out_row = dst + static_cast<size_t>(y) * row_stride;
            out_row[0] = 0;
            uint8_t* p = out_row + 1;
            for (int x = 0; x < w; ++x) {
                uint8_t b = src[0];
                uint8_t g = src[1];
                uint8_t r = src[2];
                p[0] = r;
                p[1] = g;
                p[2] = b;
                if (r | g | b) ++non_black;
                if ((r & g & b) != 255) ++non_white;
                sum_r += r;
                sum_g += g;
                sum_b += b;
                src += 4;
                p += 3;
            }
        }
        MemoryBarrier();
        hdr_words[7] = 1u;
        res.shm_name = g_shm_name;
        res.shm_seq = g_shm_seq;
    }

    size_t total_px = static_cast<size_t>(w) * static_cast<size_t>(h);
    res.data_size = scanline_bytes;
    res.non_black = non_black;
    res.non_white = non_white;
    res.blank_frame = (non_black == 0 || non_white == 0);
    if (total_px > 0) {
        res.mean_r = static_cast<double>(sum_r) / static_cast<double>(total_px);
        res.mean_g = static_cast<double>(sum_g) / static_cast<double>(total_px);
        res.mean_b = static_cast<double>(sum_b) / static_cast<double>(total_px);
    }
    res.ok = true;
    res.elapsed_ms = now_ms() - t0;
}

static void record_window_metrics(HDC hdc) {
    HWND hwnd = WindowFromDC(hdc);
    if (hwnd) {
        RECT cr = {0, 0, 0, 0};
        if (GetClientRect(hwnd, &cr)) {
            g_last_w.store(cr.right - cr.left, std::memory_order_relaxed);
            g_last_h.store(cr.bottom - cr.top, std::memory_order_relaxed);
        }
    }
    GLint cur_fbo = 0;
    glGetIntegerv(GL_FRAMEBUFFER_BINDING, &cur_fbo);
    g_last_fbo.store(cur_fbo, std::memory_order_relaxed);
}

static BOOL common_swap_hook(HDC hdc, SwapBuffers_t orig_fn, const char* source_name, int source_id) {
    if (g_unloading.load(std::memory_order_acquire)) {
        return orig_fn(hdc);
    }
    struct ActiveGuard {
        ActiveGuard() { g_active_swap_calls.fetch_add(1, std::memory_order_acq_rel); }
        ~ActiveGuard() { g_active_swap_calls.fetch_sub(1, std::memory_order_acq_rel); }
    } guard;

    if (g_reentry_depth > 0) {
        return orig_fn(hdc);
    }
    g_reentry_depth++;

    uint64_t fidx = g_frames_total.fetch_add(1, std::memory_order_relaxed) + 1;
    g_frames_window.fetch_add(1, std::memory_order_relaxed);
    g_last_source.store(source_id, std::memory_order_relaxed);

    PendingShot* pending = nullptr;
    {
        std::lock_guard<std::mutex> lk(g_shot_mu);
        if (g_pending_shot != nullptr) {
            pending = g_pending_shot;
            g_pending_shot = nullptr;
        }
    }
    if (pending != nullptr) {
        execute_capture_on_render_thread(hdc, source_name, fidx, pending->result);
        {
            std::lock_guard<std::mutex> lk(pending->mu);
            pending->done = true;
        }
        pending->cv.notify_one();
    }

    int64_t st0 = now_ms();
    BOOL ret = orig_fn(hdc);
    int64_t st1 = now_ms();
    g_last_swap_ms.store(st1, std::memory_order_relaxed);
    g_last_swap_duration_ms.store(st1 - st0, std::memory_order_relaxed);

    int64_t win_start = g_window_start_ms.load(std::memory_order_relaxed);
    if (win_start == 0) {
        if (g_window_start_ms.compare_exchange_strong(win_start, st1)) {
            record_window_metrics(hdc);
        }
    } else if (st1 - win_start >= 500) {
        if (g_window_start_ms.compare_exchange_strong(win_start, st1)) {
            uint64_t frames = g_frames_window.exchange(0);
            double dt = static_cast<double>(st1 - win_start) / 1000.0;
            g_fps.store(dt > 0.001 ? static_cast<double>(frames) / dt : 0.0, std::memory_order_relaxed);
            record_window_metrics(hdc);
        }
    }

    g_reentry_depth--;
    return ret;
}

static BOOL WINAPI hook_gdi32full_SwapBuffers(HDC hdc) {
    return common_swap_hook(hdc, g_orig_gdi32full_swap, "gdi32full", 1);
}

static BOOL WINAPI hook_wglSwapBuffers(HDC hdc) {
    return common_swap_hook(hdc, g_orig_wgl_swap, "wgl", 2);
}

static bool install_hooks() {
    if (MH_Initialize() != MH_OK) {
        return false;
    }
    g_mh_initialized = true;

    bool any_ok = false;
    HMODULE mod_gdi = GetModuleHandleA("gdi32full.dll");
    if (!mod_gdi) mod_gdi = LoadLibraryA("gdi32full.dll");
    if (mod_gdi) {
        void* fn = reinterpret_cast<void*>(GetProcAddress(mod_gdi, "SwapBuffers"));
        if (fn && MH_CreateHook(fn, reinterpret_cast<void*>(&hook_gdi32full_SwapBuffers),
                                reinterpret_cast<void**>(&g_orig_gdi32full_swap)) == MH_OK) {
            if (MH_EnableHook(fn) == MH_OK) {
                g_target_gdi32full = fn;
                any_ok = true;
            }
        }
    }

    HMODULE mod_gl = GetModuleHandleA("opengl32.dll");
    if (!mod_gl) mod_gl = LoadLibraryA("opengl32.dll");
    if (mod_gl) {
        void* fn = reinterpret_cast<void*>(GetProcAddress(mod_gl, "wglSwapBuffers"));
        if (fn && MH_CreateHook(fn, reinterpret_cast<void*>(&hook_wglSwapBuffers),
                                reinterpret_cast<void**>(&g_orig_wgl_swap)) == MH_OK) {
            if (MH_EnableHook(fn) == MH_OK) {
                g_target_wgl = fn;
                any_ok = true;
            }
        }
    }

    if (!any_ok) {
        MH_Uninitialize();
        g_mh_initialized = false;
    }
    return any_ok;
}

static DWORD WINAPI unload_worker(LPVOID) {
    g_unloading.store(true, std::memory_order_release);
    g_stop_pipe.store(true, std::memory_order_release);

    std::string pname = make_pipe_name();
    HANDLE wake = CreateFileA(pname.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_EXISTING, 0, nullptr);
    if (wake != INVALID_HANDLE_VALUE) {
        CloseHandle(wake);
    }

    if (g_pipe_thread) {
        WaitForSingleObject(g_pipe_thread, 3000);
        CloseHandle(g_pipe_thread);
        g_pipe_thread = nullptr;
    }

    if (g_mh_initialized) {
        MH_DisableHook(MH_ALL_HOOKS);
        for (int i = 0; i < 100 && g_active_swap_calls.load(std::memory_order_acquire) > 0; ++i) {
            Sleep(10);
        }
        Sleep(50);
        MH_Uninitialize();
        g_mh_initialized = false;
    }

    close_shm();
    FreeLibraryAndExitThread(g_self, 0);
    return 0;
}

static std::string handle_command(const std::string& line, bool& trigger_unload) {
    std::istringstream iss(line);
    std::string cmd;
    iss >> cmd;

    if (cmd == "PING") {
        int64_t last_ms = g_last_swap_ms.load(std::memory_order_relaxed);
        int64_t age_ms = last_ms > 0 ? (now_ms() - last_ms) : -1;
        int src = g_last_source.load(std::memory_order_relaxed);
        const char* src_str = src == 1 ? "gdi32full" : (src == 2 ? "wgl" : "none");
        std::ostringstream oss;
        oss << "{"
            << "\"ok\":true,"
            << "\"protocol\":" << PROTOCOL_VERSION << ","
            << "\"pid\":" << GetCurrentProcessId() << ","
            << "\"gdi32full_hook\":" << (g_target_gdi32full != nullptr ? "true" : "false") << ","
            << "\"wgl_hook\":" << (g_target_wgl != nullptr ? "true" : "false") << ","
            << "\"frames_total\":" << g_frames_total.load(std::memory_order_relaxed) << ","
            << "\"fps\":" << g_fps.load(std::memory_order_relaxed) << ","
            << "\"source\":\"" << src_str << "\","
            << "\"client_rect\":[" << g_last_w.load() << "," << g_last_h.load() << "],"
            << "\"cur_fbo\":" << g_last_fbo.load() << ","
            << "\"last_swap_age_ms\":" << age_ms << ","
            << "\"last_swap_ms\":" << g_last_swap_duration_ms.load(std::memory_order_relaxed)
            << "}";
        return oss.str();
    }

    if (cmd == "SHOT") {
        int timeout_ms = 3000;
        if (iss >> timeout_ms) {
            if (timeout_ms < 200) timeout_ms = 200;
            if (timeout_ms > 15000) timeout_ms = 15000;
        }
        PendingShot req;
        {
            std::lock_guard<std::mutex> lk(g_shot_mu);
            if (g_pending_shot != nullptr) {
                return "{\"ok\":false,\"error\":\"Another capture is already pending\"}";
            }
            g_pending_shot = &req;
        }
        bool completed = false;
        {
            std::unique_lock<std::mutex> lk(req.mu);
            completed = req.cv.wait_for(lk, std::chrono::milliseconds(timeout_ms), [&] { return req.done; });
        }
        if (!completed) {
            bool removed = false;
            {
                std::lock_guard<std::mutex> lk(g_shot_mu);
                if (g_pending_shot == &req) {
                    g_pending_shot = nullptr;
                    removed = true;
                }
            }
            if (!removed) {
                std::unique_lock<std::mutex> lk(req.mu);
                req.cv.wait(lk, [&] { return req.done; });
                completed = true;
            }
        }
        if (!completed) {
            std::ostringstream oss;
            oss << "{\"ok\":false,\"error\":\"Timed out waiting for SwapBuffers frame\",\"frames_total\":"
                << g_frames_total.load() << "}";
            return oss.str();
        }
        const ShotResult& r = req.result;
        std::ostringstream oss;
        oss << "{"
            << "\"ok\":" << (r.ok ? "true" : "false") << ","
            << "\"source\":\"" << json_escape(r.source) << "\","
            << "\"frame\":" << r.frame << ","
            << "\"width\":" << r.width << ","
            << "\"height\":" << r.height << ","
            << "\"shm_name\":\"" << json_escape(r.shm_name) << "\","
            << "\"shm_seq\":" << r.shm_seq << ","
            << "\"data_size\":" << r.data_size << ","
            << "\"header_bytes\":" << SHM_HEADER_BYTES << ","
            << "\"cur_fbo\":" << r.cur_fbo << ","
            << "\"read_fbo\":" << r.read_fbo << ","
            << "\"gl_error\":" << static_cast<unsigned int>(r.gl_error) << ","
            << "\"non_black_pixels\":" << r.non_black << ","
            << "\"non_white_pixels\":" << r.non_white << ","
            << "\"blank_frame\":" << (r.blank_frame ? "true" : "false") << ","
            << "\"mean_rgb\":[" << r.mean_r << "," << r.mean_g << "," << r.mean_b << "],"
            << "\"elapsed_ms\":" << r.elapsed_ms;
        if (!r.error.empty()) {
            oss << ",\"error\":\"" << json_escape(r.error) << "\"";
        }
        oss << "}";
        return oss.str();
    }

    if (cmd == "UNLOAD") {
        trigger_unload = true;
        return "{\"ok\":true,\"unloading\":true}";
    }

    return "{\"ok\":false,\"error\":\"Unknown command\"}";
}

static DWORD WINAPI pipe_server_thread(LPVOID) {
    std::string pname = make_pipe_name();
    HANDLE pipe = CreateNamedPipeA(
        pname.c_str(),
        PIPE_ACCESS_DUPLEX,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
        1,
        8192,
        8192,
        1000,
        nullptr);
    if (pipe == INVALID_HANDLE_VALUE) {
        return 1;
    }

    while (!g_stop_pipe.load(std::memory_order_acquire)) {
        BOOL connected = ConnectNamedPipe(pipe, nullptr) ? TRUE : (GetLastError() == ERROR_PIPE_CONNECTED);
        if (!connected) {
            Sleep(10);
            continue;
        }
        if (g_stop_pipe.load(std::memory_order_acquire)) {
            DisconnectNamedPipe(pipe);
            break;
        }

        char buf[1024];
        DWORD bytes_read = 0;
        std::string line;
        while (ReadFile(pipe, buf, sizeof(buf) - 1, &bytes_read, nullptr) && bytes_read > 0) {
            line.append(buf, bytes_read);
            auto pos = line.find('\n');
            if (pos != std::string::npos) {
                line.resize(pos);
                break;
            }
            if (line.size() > 4096) break;
        }
        while (!line.empty() && (line.back() == '\r' || line.back() == '\n')) line.pop_back();

        bool trigger_unload = false;
        if (!line.empty()) {
            std::string reply = handle_command(line, trigger_unload) + "\n";
            DWORD written = 0;
            WriteFile(pipe, reply.data(), static_cast<DWORD>(reply.size()), &written, nullptr);
            FlushFileBuffers(pipe);
        }
        DisconnectNamedPipe(pipe);

        if (trigger_unload) {
            HANDLE th = CreateThread(nullptr, 0, unload_worker, nullptr, 0, nullptr);
            if (th) CloseHandle(th);
            break;
        }
    }

    CloseHandle(pipe);
    return 0;
}

static DWORD WINAPI init_thread(LPVOID) {
    if (!install_hooks()) {
        return 1;
    }
    g_pipe_thread = CreateThread(nullptr, 0, pipe_server_thread, nullptr, 0, nullptr);
    return 0;
}

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_self = hModule;
        DisableThreadLibraryCalls(hModule);
        HANDLE th = CreateThread(nullptr, 0, init_thread, nullptr, 0, nullptr);
        if (th) CloseHandle(th);
    }
    return TRUE;
}
