// Copy only the specified game client from the output owned by its monitor.
#include "wtmd_dxgi.h"
#include <d3d11.h>
#include <dxgi1_2.h>
#include <cstring>
#include <new>

namespace {
template<class T> struct Com {
    T* ptr = nullptr;
    Com() = default;
    Com(const Com&) = delete;
    Com& operator=(const Com&) = delete;
    ~Com() { if (ptr) ptr->Release(); }
    T* operator->() const { return ptr; }
};

struct Session {
    HWND hwnd = nullptr;
    DXGI_OUTPUT_DESC output{};
    Com<ID3D11Device> device;
    Com<ID3D11DeviceContext> context;
    Com<IDXGIOutputDuplication> duplication;
    Com<ID3D11Texture2D> staging;
    int width = 0, height = 0;
    LARGE_INTEGER frequency{}, last{};

    HRESULT open(IDXGIAdapter1* adapter, IDXGIOutput* display) {
        // DuplicateOutput requires a device created on the adapter driving this
        // output, which may differ from the GPU rendering the game.
        HRESULT hr = D3D11CreateDevice(adapter, D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0,
            nullptr, 0, D3D11_SDK_VERSION, &device.ptr, nullptr, &context.ptr);
        if (FAILED(hr)) return hr;
        Com<IDXGIOutput1> newer;
        hr = display->QueryInterface(IID_PPV_ARGS(&newer.ptr));
        if (FAILED(hr)) return hr;
        return newer->DuplicateOutput(device.ptr, &duplication.ptr);
    }

    HRESULT locate(HMONITOR monitor) {
        Com<IDXGIFactory1> factory;
        HRESULT hr = CreateDXGIFactory1(IID_PPV_ARGS(&factory.ptr));
        if (FAILED(hr)) return hr;
        for (UINT a = 0; ; ++a) {
            Com<IDXGIAdapter1> adapter;
            hr = factory->EnumAdapters1(a, &adapter.ptr);
            if (FAILED(hr)) return hr;
            for (UINT i = 0; ; ++i) {
                Com<IDXGIOutput> display;
                hr = adapter->EnumOutputs(i, &display.ptr);
                if (hr == DXGI_ERROR_NOT_FOUND) break;
                if (FAILED(hr)) return hr;
                hr = display->GetDesc(&output);
                if (FAILED(hr)) return hr;
                if (output.AttachedToDesktop && output.Monitor == monitor) {
                    if (output.Rotation != DXGI_MODE_ROTATION_IDENTITY)
                        return DXGI_ERROR_UNSUPPORTED;
                    return open(adapter.ptr, display.ptr);
                }
            }
        }
    }

    bool matches(int x, int y, int w, int h) const {
        RECT rect{};
        POINT origin{};
        const RECT& area = output.DesktopCoordinates;
        return GetClientRect(hwnd, &rect) && ClientToScreen(hwnd, &origin) &&
            origin.x == x && origin.y == y && rect.right == w && rect.bottom == h &&
            MonitorFromWindow(hwnd, MONITOR_DEFAULTTONULL) == output.Monitor &&
            x >= area.left && y >= area.top &&
            int64_t(x) + w <= area.right && int64_t(y) + h <= area.bottom;
    }

    HRESULT copy(IDXGIResource* resource, int x, int y, int w, int h, uint8_t* dst) {
        Com<ID3D11Texture2D> frame;
        HRESULT hr = resource->QueryInterface(IID_PPV_ARGS(&frame.ptr));
        if (FAILED(hr)) return hr;
        D3D11_TEXTURE2D_DESC desc{};
        frame->GetDesc(&desc);
        const RECT& area = output.DesktopCoordinates;
        if (desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM ||
            desc.Width != UINT(area.right - area.left) || desc.Height != UINT(area.bottom - area.top))
            return DXGI_ERROR_UNSUPPORTED;
        if (width != w || height != h) {
            if (staging.ptr) { staging.ptr->Release(); staging.ptr = nullptr; }
            width = height = 0;
            D3D11_TEXTURE2D_DESC crop{};
            crop.Width = w; crop.Height = h;
            crop.MipLevels = crop.ArraySize = crop.SampleDesc.Count = 1;
            crop.Format = desc.Format;
            crop.Usage = D3D11_USAGE_STAGING;
            crop.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            hr = device->CreateTexture2D(&crop, nullptr, &staging.ptr);
            if (FAILED(hr)) return hr;
            width = w; height = h;
        }
        const UINT left = UINT(x - area.left), top = UINT(y - area.top);
        D3D11_BOX box{left, top, 0, left + UINT(w), top + UINT(h), 1};
        context->CopySubresourceRegion(staging.ptr, 0, 0, 0, 0, frame.ptr, 0, &box);
        D3D11_MAPPED_SUBRESOURCE mapped{};
        hr = context->Map(staging.ptr, 0, D3D11_MAP_READ, 0, &mapped);
        if (FAILED(hr)) return hr;
        const auto* src = static_cast<const uint8_t*>(mapped.pData);
        const size_t row = size_t(w) * 4;
        for (int i = 0; i < h; ++i)
            std::memcpy(dst + size_t(i) * row, src + size_t(i) * mapped.RowPitch, row);
        context->Unmap(staging.ptr, 0);
        return S_OK;
    }
};
}

HRESULT __cdecl wtmd_dxgi_open(HWND hwnd, void** result) {
    if (!result) return E_POINTER;
    *result = nullptr;
    if (!hwnd) return E_INVALIDARG;
    HMONITOR monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONULL);
    if (!monitor) return DXGI_ERROR_NOT_FOUND;
    Session* s = new(std::nothrow) Session;
    if (!s) return E_OUTOFMEMORY;
    s->hwnd = hwnd;
    QueryPerformanceFrequency(&s->frequency);
    QueryPerformanceCounter(&s->last);
    HRESULT hr = s->locate(monitor);
    if (FAILED(hr)) { delete s; return hr; }
    *result = s;
    return S_OK;
}

HRESULT __cdecl wtmd_dxgi_read(void* session, int32_t x, int32_t y, int32_t width,
                               int32_t height, uint8_t* bgra, int64_t* present_qpc) {
    if (!session || !bgra || !present_qpc || width <= 0 || height <= 0) return E_INVALIDARG;
    Session& s = *static_cast<Session*>(session);
    if (!s.matches(x, y, width, height)) return DXGI_ERROR_ACCESS_LOST;
    DXGI_OUTDUPL_FRAME_INFO info{};
    Com<IDXGIResource> surface;
    HRESULT hr = s.duplication->AcquireNextFrame(0, &info, &surface.ptr);
    if (hr == DXGI_ERROR_WAIT_TIMEOUT) return S_FALSE;
    if (FAILED(hr)) return hr;
    const int64_t stamp = info.LastPresentTime.QuadPart;
    LARGE_INTEGER now{};
    QueryPerformanceCounter(&now);
    if (stamp <= s.last.QuadPart || stamp > now.QuadPart ||
        now.QuadPart - stamp > s.frequency.QuadPart * 15 / 100) {
        hr = S_FALSE;
    } else {
        s.last.QuadPart = stamp;
        hr = s.copy(surface.ptr, x, y, width, height, bgra);
    }
    HRESULT released = s.duplication->ReleaseFrame();
    if (FAILED(released)) return released;
    if (hr == S_OK) {
        if (!s.matches(x, y, width, height)) return DXGI_ERROR_ACCESS_LOST;
        *present_qpc = stamp;
    }
    return hr;
}

void __cdecl wtmd_dxgi_close(void* session) {
    delete static_cast<Session*>(session);
}
