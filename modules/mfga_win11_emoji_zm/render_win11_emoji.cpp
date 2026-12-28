#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d2d1.h>
#include <dwrite.h>
#include <wincodec.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include <sstream>

static void append_utf16(std::wstring &ws, unsigned int cp) {
    if (cp <= 0xFFFF) {
        ws.push_back(static_cast<wchar_t>(cp));
    } else {
        cp -= 0x10000;
        ws.push_back(static_cast<wchar_t>(0xD800 + (cp >> 10)));
        ws.push_back(static_cast<wchar_t>(0xDC00 + (cp & 0x3FF)));
    }
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "Usage: %s <job_list.tsv> <out_rgba_dir>\n", argv[0]);
        return 1;
    }
    const char *list_path = argv[1];
    const char *out_dir = argv[2];

    if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED))) return 2;

    IWICImagingFactory *wic = nullptr;
    ID2D1Factory *d2d = nullptr;
    IDWriteFactory *dw = nullptr;
    if (FAILED(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&wic)))) return 3;
    if (FAILED(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, &d2d))) return 4;
    if (FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED, __uuidof(IDWriteFactory), reinterpret_cast<IUnknown **>(&dw)))) return 5;

    const UINT SIZE = 256;
    IWICBitmap *bmp = nullptr;
    if (FAILED(wic->CreateBitmap(SIZE, SIZE, GUID_WICPixelFormat32bppPBGRA, WICBitmapCacheOnDemand, &bmp))) return 6;

    D2D1_RENDER_TARGET_PROPERTIES props = D2D1::RenderTargetProperties(
        D2D1_RENDER_TARGET_TYPE_SOFTWARE,
        D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED),
        96.0f, 96.0f
    );
    ID2D1RenderTarget *rt = nullptr;
    if (FAILED(d2d->CreateWicBitmapRenderTarget(bmp, props, &rt))) return 7;

    ID2D1SolidColorBrush *brush = nullptr;
    if (FAILED(rt->CreateSolidColorBrush(D2D1::ColorF(0.0f, 0.0f, 0.0f, 1.0f), &brush))) return 8;

    IDWriteTextFormat *fmt = nullptr;
    if (FAILED(dw->CreateTextFormat(
        L"Segoe UI Emoji", nullptr,
        DWRITE_FONT_WEIGHT_NORMAL, DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_STRETCH_NORMAL,
        150.0f, L"en-us", &fmt
    ))) return 9;
    fmt->SetTextAlignment(DWRITE_TEXT_ALIGNMENT_CENTER);
    fmt->SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER);
    fmt->SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);

    FILE *fp = fopen(list_path, "r");
    if (!fp) return 10;

    std::vector<BYTE> buf(SIZE * SIZE * 4);
    std::vector<BYTE> rgba(SIZE * SIZE * 4);
    char line[1024];
    int ok = 0, fail = 0;

    while (fgets(line, sizeof(line), fp)) {
        char *tab = strchr(line, '\t');
        if (!tab) continue;
        *tab = '\0';
        std::string id(line);
        char *hex_s = tab + 1;
        char *nl = strpbrk(hex_s, "\r\n");
        if (nl) *nl = '\0';

        std::wstring text;
        std::stringstream ss(hex_s);
        std::string tok;
        while (std::getline(ss, tok, '_')) {
            if (tok.empty()) continue;
            unsigned int cp = static_cast<unsigned int>(strtoul(tok.c_str(), nullptr, 16));
            if (cp > 0) append_utf16(text, cp);
        }
        if (text.empty()) { fail++; continue; }

        rt->BeginDraw();
        rt->Clear(D2D1::ColorF(0.0f, 0.0f, 0.0f, 0.0f));
        D2D1_RECT_F rect = D2D1::RectF(0.0f, 0.0f, static_cast<FLOAT>(SIZE), static_cast<FLOAT>(SIZE));
        rt->DrawText(
            text.c_str(), static_cast<UINT32>(text.size()), fmt, rect, brush,
            D2D1_DRAW_TEXT_OPTIONS_ENABLE_COLOR_FONT
        );
        if (FAILED(rt->EndDraw())) { fail++; continue; }

        WICRect wrect = {0, 0, static_cast<INT>(SIZE), static_cast<INT>(SIZE)};
        if (FAILED(bmp->CopyPixels(&wrect, SIZE * 4, static_cast<UINT>(buf.size()), buf.data()))) { fail++; continue; }

        for (size_t i = 0; i < buf.size(); i += 4) {
            BYTE b = buf[i], g = buf[i + 1], r = buf[i + 2], a = buf[i + 3];
            if (a == 0) {
                rgba[i] = rgba[i + 1] = rgba[i + 2] = rgba[i + 3] = 0;
            } else if (a == 255) {
                rgba[i] = r; rgba[i + 1] = g; rgba[i + 2] = b; rgba[i + 3] = 255;
            } else {
                int rr = (r * 255 + a / 2) / a; if (rr > 255) rr = 255;
                int gg = (g * 255 + a / 2) / a; if (gg > 255) gg = 255;
                int bb = (b * 255 + a / 2) / a; if (bb > 255) bb = 255;
                rgba[i] = static_cast<BYTE>(rr);
                rgba[i + 1] = static_cast<BYTE>(gg);
                rgba[i + 2] = static_cast<BYTE>(bb);
                rgba[i + 3] = a;
            }
        }

        std::string out_path = std::string(out_dir) + "\\" + id + ".rgba";
        FILE *of = fopen(out_path.c_str(), "wb");
        if (!of) { fail++; continue; }
        fwrite(rgba.data(), 1, rgba.size(), of);
        fclose(of);
        ok++;
    }
    fclose(fp);
    printf("RENDER_DONE ok=%d fail=%d\n", ok, fail);

    fmt->Release();
    brush->Release();
    rt->Release();
    bmp->Release();
    dw->Release();
    d2d->Release();
    wic->Release();
    CoUninitialize();
    return 0;
}
