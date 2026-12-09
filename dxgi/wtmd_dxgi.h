#pragma once
#include <windows.h>
#include <stdint.h>

// x64 C ABI. All coordinates are physical desktop pixels (per-monitor DPI aware caller).
// Keep a session on one thread. The caller verifies foreground ownership before and
// after each capture. DXGI includes other windows drawn over the client.
extern "C" {
__declspec(dllexport) HRESULT __cdecl wtmd_dxgi_open(HWND hwnd, void** session);
// Supply width * height * 4 writable bytes. S_OK: BGRA and QPC presentation time.
// S_FALSE: no fresh desktop presentation. Failed HRESULT: close and reopen.
__declspec(dllexport) HRESULT __cdecl wtmd_dxgi_read(void* session, int32_t x, int32_t y,
    int32_t width, int32_t height, uint8_t* bgra, int64_t* present_qpc);
__declspec(dllexport) void __cdecl wtmd_dxgi_close(void* session);
}
