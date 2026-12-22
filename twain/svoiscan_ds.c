/*
 * SvoiScan TWAIN 1.9 data source for the Mustek ScanExpress A3 USB.
 *
 * The source itself is deliberately tiny: it accepts the TWAIN setup from
 * PaperPort (300 dpi colour by default), asks the installed SvoiScan.exe to
 * perform the actual scan (the same high-quality calibration engine as in
 * the main application) and hands the resulting Windows DIB back via the
 * standard native transfer mechanism.
 *
 * Build with the 32-bit TCC compiler (see build_twain.cmd); PaperPort 14 is
 * a 32-bit application and loads 32-bit data sources only.
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <stddef.h>
#include <stdlib.h>
#include "twain.h"

#define DS_TITLE    "SvoiScan TWAIN"
#define DS_DEFAULT_EXE "C:\\Program Files\\\xD1\xE2\xEE\xE9\xD1\xEA\xE0\xED\\\xD1\xE2\xEE\xE9\xD1\xEA\xE0\xED.exe"

static HINSTANCE g_hinst = NULL;
static TW_IDENTITY g_me;
static TW_IDENTITY g_app;
static int g_state = 1;             /* TWAIN states: 1, 3=open, 4=enabled, 5=xferready, 6=xferring */
static TW_UINT16 g_cc = TWCC_SUCCESS;

static int g_dpi = 300;
static int g_pixeltype = TWPT_RGB;
static int g_bitdepth = 8;
static int g_xfercount = 1;
static int g_xfermech = TWSX_NATIVE;
static int g_feeder = 0;
static int g_autofeed = 0;
static int g_units = TWUN_INCHES;
static int g_compression = TWCP_NONE;
static int g_pixelflavor = TWPF_CHOCOLATE;
static int g_planarchy = TWPC_CHUNKY;
static int g_bitorder = TWBO_LSBFIRST;
static int g_orientation = TWOR_PORTRAIT;

static char g_exe[MAX_PATH];
static char g_log[MAX_PATH];
static char g_out[MAX_PATH];
static int g_have_bmp = 0;
static int g_have_dims = 0;
static int g_img_w = 0;
static int g_img_h = 0;
static int g_img_bpp = 0;
static int g_img_samples = 0;
static int g_img_pixeltype = TWPT_RGB;
static int g_img_dpi = 300;
static int g_img_dib_ready = 0;
static int g_close_notified = 0;
/* Helper остаётся жив, пока паркует каретку/гасит лампу.  BMP уже отдан
   приложению по ready-маркеру; перед следующим сканом дожидаемся helper. */
static HANDLE g_helper_proc = NULL;


/* ------------------------------------------------------------------ */
/* small helpers                                                      */

static void set_cc(TW_UINT16 cc)
{
    g_cc = cc;
}

static TW_UINT16 fail(TW_UINT16 cc)
{
    g_cc = cc;
    return TWRC_FAILURE;
}

static void log_msg(const char *fmt, ...)
{
    FILE *f;
    va_list ap;
    if (!g_log[0])
        return;
    f = fopen(g_log, "a");
    if (!f)
        return;
    fprintf(f, "[%lu] ", (unsigned long)GetTickCount());
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fputc('\n', f);
    fclose(f);
}

static void trim_line(char *s)
{
    int n;
    if (!s)
        return;
    n = (int)strlen(s);
    while (n > 0 && (s[n - 1] == '\r' || s[n - 1] == '\n' ||
                     s[n - 1] == ' ' || s[n - 1] == '\t'))
        s[--n] = 0;
    if (n >= 3 && (unsigned char)s[0] == 0xEF &&
        (unsigned char)s[1] == 0xBB && (unsigned char)s[2] == 0xBF)
        memmove(s, s + 3, strlen(s + 3) + 1);
}

static void init_globals(void)
{
    char self[MAX_PATH];
    char cfg[MAX_PATH];
    FILE *f;
    TW_VERSION *v;

    memset(&g_me, 0, sizeof(g_me));
    v = &g_me.Version;
    v->MajorNum = 1;
    v->MinorNum = 0;
    v->Language = 0x0409;
    v->Country = 1;
    strncpy((char *)v->Info, "SvoiScan TWAIN 1.0", sizeof(v->Info) - 1);
    g_me.ProtocolMajor = 1;
    g_me.ProtocolMinor = 9;
    g_me.SupportedGroups = DG_CONTROL | DG_IMAGE;
    strncpy((char *)g_me.Manufacturer, "SvoiScan", sizeof(g_me.Manufacturer) - 1);
    strncpy((char *)g_me.ProductFamily, "SvoiScan", sizeof(g_me.ProductFamily) - 1);
    /* Keep the historical model name so PaperPort's saved scanner choice
       continues to work after upgrading the TWAIN source. */
    strncpy((char *)g_me.ProductName, "ScanExpress A3 USB", sizeof(g_me.ProductName) - 1);

    if (g_hinst) {
        GetModuleFileNameA(g_hinst, self, MAX_PATH);
        self[MAX_PATH - 1] = 0;
        {
            char *bs = strrchr(self, '\\');
            if (bs) {
                *bs = 0;
                strncpy(cfg, self, sizeof(cfg) - 1);
                cfg[sizeof(cfg) - 1] = 0;
                strcat(cfg, "\\svoiscan_exe.txt");
                f = fopen(cfg, "rb");
                if (f) {
                    if (fgets(g_exe, MAX_PATH, f))
                        trim_line(g_exe);
                    fclose(f);
                }
            }
        }
    }
    if (!g_exe[0])
        strncpy(g_exe, DS_DEFAULT_EXE, MAX_PATH - 1);
    g_exe[MAX_PATH - 1] = 0;

    {
        char tmp[MAX_PATH];
        if (GetTempPathA(MAX_PATH, tmp)) {
            strncpy(g_log, tmp, MAX_PATH - 1);
            g_log[MAX_PATH - 1] = 0;
            strcat(g_log, "svoiscan-twain.log");
        } else {
            strcpy(g_log, "svoiscan-twain.log");
        }
    }
}

static TW_UINT32 fix32_u(double v)
{
    union { TW_FIX32 f; TW_UINT32 u; } x;
    int whole = (int)v;
    int frac = (int)((v - (double)whole) * 65536.0 + 0.5);
    if (frac >= 65536) { frac -= 65536; whole++; }
    memset(&x, 0, sizeof(x));
    x.f.Whole = (TW_INT16)whole;
    x.f.Frac = (TW_UINT16)frac;
    return x.u;
}

static TW_FIX32 make_fix32(double v)
{
    union { TW_FIX32 f; TW_UINT32 u; } x;
    x.u = fix32_u(v);
    return x.f;
}

static double read_number(const void *ptr, TW_UINT16 typ)
{
    switch (typ) {
    case TWTY_INT8:   return (double)(*(const TW_INT8 *)ptr);
    case TWTY_UINT8:  return (double)(*(const TW_UINT8 *)ptr);
    case TWTY_INT16:  return (double)(*(const TW_INT16 *)ptr);
    case TWTY_UINT16: return (double)(*(const TW_UINT16 *)ptr);
    case TWTY_BOOL:   return (double)(*(const TW_UINT16 *)ptr);
    case TWTY_INT32:  return (double)(*(const TW_INT32 *)ptr);
    case TWTY_UINT32: return (double)(*(const TW_UINT32 *)ptr);
    case TWTY_FIX32: {
        union { TW_FIX32 f; TW_UINT32 u; } x;
        memcpy(&x, ptr, sizeof(x));
        return (double)x.f.Whole + (double)x.f.Frac / 65536.0;
    }
    default: return 0.0;
    }
}

/* Read the numeric value from a capability container supplied by the app. */
static int cap_get_number(TW_CAPABILITY *cap, double *out)
{
    void *p;
    double v = 0.0;
    if (!cap || !cap->hContainer)
        return 0;
    p = GlobalLock((HGLOBAL)cap->hContainer);
    if (!p)
        return 0;
    switch (cap->ConType) {
    case TWON_ONEVALUE: {
        TW_ONEVALUE *o = (TW_ONEVALUE *)p;
        v = read_number(&o->Item, o->ItemType);
        break;
    }
    case TWON_RANGE: {
        TW_RANGE *r = (TW_RANGE *)p;
        v = read_number(&r->CurrentValue, r->ItemType);
        break;
    }
    case TWON_ENUMERATION: {
        TW_ENUMERATION *e = (TW_ENUMERATION *)p;
        unsigned int i;
        unsigned int sz = 0;
        const unsigned char *base = (const unsigned char *)&e->ItemList[0];
        if (e->ItemType == TWTY_INT8 || e->ItemType == TWTY_UINT8) sz = 1;
        else if (e->ItemType == TWTY_INT16 || e->ItemType == TWTY_UINT16 ||
                 e->ItemType == TWTY_BOOL) sz = 2;
        else if (e->ItemType == TWTY_INT32 || e->ItemType == TWTY_UINT32 ||
                 e->ItemType == TWTY_FIX32) sz = 4;
        if (sz == 0 || e->NumItems == 0) { GlobalUnlock((HGLOBAL)cap->hContainer); return 0; }
        i = e->CurrentIndex;
        if (i >= e->NumItems)
            i = 0;
        v = read_number(base + i * sz, e->ItemType);
        break;
    }
    default:
        GlobalUnlock((HGLOBAL)cap->hContainer);
        return 0;
    }
    GlobalUnlock((HGLOBAL)cap->hContainer);
    *out = v;
    return 1;
}

static TW_HANDLE cap_alloc(TW_UINT32 size)
{
    return (TW_HANDLE)GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, (SIZE_T)size);
}

static TW_UINT16 cap_one(TW_CAPABILITY *cap, TW_UINT16 typ, TW_UINT32 item)
{
    TW_HANDLE h = cap_alloc(sizeof(TW_ONEVALUE));
    TW_ONEVALUE *o;
    if (!h) return fail(TWCC_LOWMEMORY);
    o = (TW_ONEVALUE *)GlobalLock((HGLOBAL)h);
    if (!o) { GlobalFree((HGLOBAL)h); return fail(TWCC_LOWMEMORY); }
    o->ItemType = typ;
    o->Item = item;
    GlobalUnlock((HGLOBAL)h);
    if (cap->hContainer)
        GlobalFree((HGLOBAL)cap->hContainer);
    cap->ConType = TWON_ONEVALUE;
    cap->hContainer = h;
    return TWRC_SUCCESS;
}

static TW_UINT16 cap_range(TW_CAPABILITY *cap, double mn, double mx,
                           double step, double df, double cur)
{
    TW_HANDLE h = cap_alloc(sizeof(TW_RANGE));
    TW_RANGE *r;
    if (!h) return fail(TWCC_LOWMEMORY);
    r = (TW_RANGE *)GlobalLock((HGLOBAL)h);
    if (!r) { GlobalFree((HGLOBAL)h); return fail(TWCC_LOWMEMORY); }
    r->ItemType = TWTY_FIX32;
    r->MinValue = fix32_u(mn);
    r->MaxValue = fix32_u(mx);
    r->StepSize = fix32_u(step);
    r->DefaultValue = fix32_u(df);
    r->CurrentValue = fix32_u(cur);
    GlobalUnlock((HGLOBAL)h);
    if (cap->hContainer)
        GlobalFree((HGLOBAL)cap->hContainer);
    cap->ConType = TWON_RANGE;
    cap->hContainer = h;
    return TWRC_SUCCESS;
}

static TW_UINT16 cap_enum(TW_CAPABILITY *cap, TW_UINT16 typ,
                          const void *items, int n, int cur)
{
    TW_HANDLE h;
    TW_ENUMERATION *e;
    unsigned int item_size;
    unsigned int base_off;
    if (n < 1) return fail(TWCC_BADVALUE);
    if (typ == TWTY_UINT16 || typ == TWTY_INT16 || typ == TWTY_BOOL) item_size = 2;
    else if (typ == TWTY_UINT32 || typ == TWTY_INT32 || typ == TWTY_FIX32) item_size = 4;
    else if (typ == TWTY_UINT8 || typ == TWTY_INT8) item_size = 1;
    else return fail(TWCC_BADVALUE);
    base_off = (unsigned int)((char *)&((TW_ENUMERATION *)0)->ItemList - (char *)0);
    h = cap_alloc(base_off + (TW_UINT32)(item_size * n));
    if (!h) return fail(TWCC_LOWMEMORY);
    e = (TW_ENUMERATION *)GlobalLock((HGLOBAL)h);
    if (!e) { GlobalFree((HGLOBAL)h); return fail(TWCC_LOWMEMORY); }
    e->ItemType = typ;
    e->NumItems = (TW_UINT32)n;
    if (cur < 0 || cur >= n) cur = 0;
    e->CurrentIndex = (TW_UINT32)cur;
    e->DefaultIndex = (TW_UINT32)cur;
    memcpy(&e->ItemList[0], items, (size_t)(item_size * n));
    GlobalUnlock((HGLOBAL)h);
    if (cap->hContainer)
        GlobalFree((HGLOBAL)cap->hContainer);
    cap->ConType = TWON_ENUMERATION;
    cap->hContainer = h;
    return TWRC_SUCCESS;
}

static TW_UINT16 cap_enum_u16(TW_CAPABILITY *cap, const TW_UINT16 *vals, int n, int cur)
{
    return cap_enum(cap, TWTY_UINT16, vals, n, cur);
}

static TW_UINT16 cap_array_u16(TW_CAPABILITY *cap, const TW_UINT16 *vals, int n)
{
    TW_HANDLE h;
    TW_ARRAY *a;
    unsigned int base_off = (unsigned int)((char *)&((TW_ARRAY *)0)->ItemList - (char *)0);
    h = cap_alloc(base_off + (TW_UINT32)(n * 2));
    if (!h) return fail(TWCC_LOWMEMORY);
    a = (TW_ARRAY *)GlobalLock((HGLOBAL)h);
    if (!a) { GlobalFree((HGLOBAL)h); return fail(TWCC_LOWMEMORY); }
    a->ItemType = TWTY_UINT16;
    a->NumItems = (TW_UINT32)n;
    memcpy(&a->ItemList[0], vals, (size_t)(n * 2));
    GlobalUnlock((HGLOBAL)h);
    if (cap->hContainer)
        GlobalFree((HGLOBAL)cap->hContainer);
    cap->ConType = TWON_ARRAY;
    cap->hContainer = h;
    return TWRC_SUCCESS;
}

static const TW_UINT16 g_supported_caps[] = {
    CAP_XFERCOUNT,
    CAP_FEEDERENABLED,
    CAP_SUPPORTEDCAPS,
    CAP_AUTOFEED,
    CAP_UICONTROLLABLE,
    CAP_DEVICEONLINE,
    ICAP_COMPRESSION,
    ICAP_PIXELTYPE,
    ICAP_UNITS,
    ICAP_XFERMECH,
    ICAP_PIXELFLAVOR,
    ICAP_PLANARCHUNKY,
    ICAP_BITORDER,
    ICAP_XRESOLUTION,
    ICAP_YRESOLUTION,
    ICAP_BITDEPTH,
    ICAP_ORIENTATION,
    ICAP_PHYSICALWIDTH,
    ICAP_PHYSICALHEIGHT
};

#define N_SUPPORTED ((int)(sizeof(g_supported_caps) / sizeof(g_supported_caps[0])))

static int current_index_u16(const TW_UINT16 *vals, int n, int current)
{
    int i;
    for (i = 0; i < n; i++)
        if ((int)vals[i] == current)
            return i;
    return 0;
}

static TW_UINT16 cap_get(TW_CAPABILITY *cap, TW_UINT16 msg)
{
    const TW_UINT16 pixeltypes[] = { TWPT_BW, TWPT_GRAY, TWPT_RGB };
    const TW_UINT16 reslist[] = { 50, 75, 150, 300, 600 };
    static const TW_UINT16 single_native[] = { TWSX_NATIVE };
    static const TW_UINT16 single_none[] = { TWCP_NONE };
    static const TW_UINT16 single_inches[] = { TWUN_INCHES };
    static const TW_UINT16 single_choco[] = { TWPF_CHOCOLATE };
    static const TW_UINT16 single_chunky[] = { TWPC_CHUNKY };
    static const TW_UINT16 single_lsb[] = { TWBO_LSBFIRST };
    static const TW_UINT16 single_portrait[] = { TWOR_PORTRAIT };
    static const TW_UINT16 single_depth[] = { 8 };
    int want_one = (msg == MSG_GETCURRENT) || (cap->ConType == TWON_ONEVALUE);
    int want_enum = (cap->ConType == TWON_ENUMERATION);
    int want_range = (cap->ConType == TWON_RANGE);

    switch (cap->Cap) {
    case CAP_SUPPORTEDCAPS:
        return cap_array_u16(cap, g_supported_caps, N_SUPPORTED);
    case CAP_XFERCOUNT:
        return cap_one(cap, TWTY_INT16, (TW_UINT32)(TW_INT16)g_xfercount);
    case CAP_FEEDERENABLED:
        return cap_one(cap, TWTY_BOOL, g_feeder ? 1 : 0);
    case CAP_AUTOFEED:
        return cap_one(cap, TWTY_BOOL, g_autofeed ? 1 : 0);
    case CAP_UICONTROLLABLE:
        return cap_one(cap, TWTY_BOOL, 1);
    case CAP_DEVICEONLINE:
        return cap_one(cap, TWTY_BOOL, 1);
    case ICAP_XRESOLUTION:
    case ICAP_YRESOLUTION:
        if (want_one)
            return cap_one(cap, TWTY_FIX32, fix32_u((double)g_dpi));
        if (want_enum)
            return cap_enum(cap, TWTY_FIX32, reslist, 5, 3);
        return cap_range(cap, 50.0, 600.0, 1.0, 300.0, (double)g_dpi);
    case ICAP_PIXELTYPE:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_pixeltype);
        return cap_enum_u16(cap, pixeltypes, 3,
                            current_index_u16(pixeltypes, 3, g_pixeltype));
    case ICAP_PIXELFLAVOR:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_pixelflavor);
        return cap_enum_u16(cap, single_choco, 1, 0);
    case ICAP_XFERMECH:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_xfermech);
        return cap_enum_u16(cap, single_native, 1, 0);
    case ICAP_COMPRESSION:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_compression);
        return cap_enum_u16(cap, single_none, 1, 0);
    case ICAP_UNITS:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_units);
        return cap_enum_u16(cap, single_inches, 1, 0);
    case ICAP_PLANARCHUNKY:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_planarchy);
        return cap_enum_u16(cap, single_chunky, 1, 0);
    case ICAP_BITORDER:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_bitorder);
        return cap_enum_u16(cap, single_lsb, 1, 0);
    case ICAP_BITDEPTH:
        if (want_enum)
            return cap_enum_u16(cap, single_depth, 1, 0);
        return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_bitdepth);
    case ICAP_ORIENTATION:
        if (want_one)
            return cap_one(cap, TWTY_UINT16, (TW_UINT32)g_orientation);
        return cap_enum_u16(cap, single_portrait, 1, 0);
    case ICAP_PHYSICALWIDTH:
        return cap_one(cap, TWTY_FIX32, fix32_u(8.2677));
    case ICAP_PHYSICALHEIGHT:
        return cap_one(cap, TWTY_FIX32, fix32_u(11.6929));
    default:
        return fail(TWCC_CAPUNSUPPORTED);
    }
}

static TW_UINT16 cap_reset(int which)
{
    if (which == -1 || which == ICAP_XRESOLUTION || which == ICAP_YRESOLUTION) g_dpi = 300;
    if (which == -1 || which == ICAP_PIXELTYPE) g_pixeltype = TWPT_RGB;
    if (which == -1 || which == ICAP_BITDEPTH) g_bitdepth = 8;
    if (which == -1 || which == CAP_XFERCOUNT) g_xfercount = 1;
    if (which == -1 || which == ICAP_XFERMECH) g_xfermech = TWSX_NATIVE;
    if (which == -1 || which == CAP_FEEDERENABLED) g_feeder = 0;
    if (which == -1 || which == CAP_AUTOFEED) g_autofeed = 0;
    if (which == -1 || which == ICAP_UNITS) g_units = TWUN_INCHES;
    if (which == -1 || which == ICAP_COMPRESSION) g_compression = TWCP_NONE;
    if (which == -1 || which == ICAP_PIXELFLAVOR) g_pixelflavor = TWPF_CHOCOLATE;
    if (which == -1 || which == ICAP_PLANARCHUNKY) g_planarchy = TWPC_CHUNKY;
    if (which == -1 || which == ICAP_BITORDER) g_bitorder = TWBO_LSBFIRST;
    if (which == -1 || which == ICAP_ORIENTATION) g_orientation = TWOR_PORTRAIT;
    return TWRC_SUCCESS;
}

static TW_UINT16 cap_set(TW_CAPABILITY *cap, TW_UINT16 msg)
{
    double v = 0.0;
    if (msg == MSG_RESET) {
        if (cap->Cap == CAP_SUPPORTEDCAPS) return fail(TWCC_CAPUNSUPPORTED);
        cap_reset(cap->Cap);
        return TWRC_SUCCESS;
    }
    if (msg == MSG_QUERYSUPPORT) {
        if (cap->Cap == CAP_SUPPORTEDCAPS)
            return cap_one(cap, TWTY_UINT32, TWQC_GET | TWQC_GETCURRENT);
        return cap_one(cap, TWTY_UINT32,
                       TWQC_GET | TWQC_SET | TWQC_GETDEFAULT |
                       TWQC_GETCURRENT | TWQC_RESET);
    }
    if (!cap_get_number(cap, &v))
        return fail(TWCC_BADVALUE);
    switch (cap->Cap) {
    case CAP_XFERCOUNT:
        g_xfercount = (int)(v + 0.5);
        if (g_xfercount < 1) g_xfercount = 1;
        return TWRC_SUCCESS;
    case CAP_FEEDERENABLED:
        g_feeder = v != 0.0;
        return TWRC_SUCCESS;
    case CAP_AUTOFEED:
        g_autofeed = v != 0.0;
        return TWRC_SUCCESS;
    case ICAP_XRESOLUTION:
    case ICAP_YRESOLUTION:
        if (v < 50.0 || v > 600.0) return fail(TWCC_BADVALUE);
        g_dpi = (int)(v + 0.5);
        return TWRC_SUCCESS;
    case ICAP_PIXELTYPE:
        if ((int)(v + 0.5) != TWPT_BW && (int)(v + 0.5) != TWPT_GRAY &&
            (int)(v + 0.5) != TWPT_RGB)
            return fail(TWCC_BADVALUE);
        g_pixeltype = (int)(v + 0.5);
        return TWRC_SUCCESS;
    case ICAP_BITDEPTH:
        g_bitdepth = (int)(v + 0.5);
        return TWRC_SUCCESS;
    case ICAP_XFERMECH:
        g_xfermech = (int)(v + 0.5);
        if (g_xfermech != TWSX_NATIVE)
            return fail(TWCC_BADVALUE);
        return TWRC_SUCCESS;
    case ICAP_COMPRESSION:
        g_compression = (int)(v + 0.5);
        if (g_compression != TWCP_NONE) return fail(TWCC_BADVALUE);
        return TWRC_SUCCESS;
    case ICAP_UNITS:
        g_units = (int)(v + 0.5);
        if (g_units != TWUN_INCHES) return fail(TWCC_BADVALUE);
        return TWRC_SUCCESS;
    case ICAP_PIXELFLAVOR:
        g_pixelflavor = (int)(v + 0.5);
        return TWRC_SUCCESS;
    case ICAP_PLANARCHUNKY:
        g_planarchy = (int)(v + 0.5);
        if (g_planarchy != TWPC_CHUNKY) return fail(TWCC_BADVALUE);
        return TWRC_SUCCESS;
    case ICAP_BITORDER:
        g_bitorder = (int)(v + 0.5);
        return TWRC_SUCCESS;
    case ICAP_ORIENTATION:
        g_orientation = (int)(v + 0.5);
        return TWRC_SUCCESS;
    case CAP_DEVICEONLINE:
    case CAP_UICONTROLLABLE:
    case CAP_SUPPORTEDCAPS:
    case ICAP_PHYSICALWIDTH:
    case ICAP_PHYSICALHEIGHT:
        return fail(TWCC_CAPUNSUPPORTED);
    default:
        return fail(TWCC_CAPUNSUPPORTED);
    }
}

static TW_UINT16 dat_capability(TW_UINT16 msg, TW_CAPABILITY *cap)
{
    TW_UINT16 rc;
    if (msg == MSG_RESETALL) {
        cap_reset(-1);
        log_msg("cap resetall");
        return TWRC_SUCCESS;
    }
    if (!cap) return fail(TWCC_BADVALUE);
    log_msg("cap msg=0x%04x cap=0x%04x contype=%d", msg, cap->Cap, cap->ConType);
    if (msg == MSG_GET || msg == MSG_GETCURRENT || msg == MSG_GETDEFAULT) {
        rc = cap_get(cap, msg);
    } else if (msg == MSG_SET || msg == MSG_RESET || msg == MSG_QUERYSUPPORT) {
        rc = cap_set(cap, msg);
    } else {
        rc = fail(TWCC_BADPROTOCOL);
    }
    log_msg("  -> rc=%d cc=%d contype=%d", rc, g_cc, cap->ConType);
    return rc;
}

/* ------------------------------------------------------------------ */
/* scan helper                                                         */

static void cleanup_out(void)
{
    char ready[MAX_PATH + 16];
    if (g_out[0]) {
        DeleteFileA(g_out);
        snprintf(ready, sizeof(ready), "%s.ready", g_out);
        DeleteFileA(ready);
        snprintf(ready, sizeof(ready), "%s.ready.tmp", g_out);
        DeleteFileA(ready);
    }
    g_have_bmp = 0;
    g_have_dims = 0;
    g_img_dib_ready = 0;
}

static int ready_file_exists(void)
{
    char ready[MAX_PATH + 16];
    DWORD attrs;
    snprintf(ready, sizeof(ready), "%s.ready", g_out);
    attrs = GetFileAttributesA(ready);
    return attrs != INVALID_FILE_ATTRIBUTES &&
           (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

/* Дождаться helper предыдущего скана (он уже отдал BMP и только паркует
   каретку/выключает лампу), чтобы новый скан не открыл устройство
   одновременно с ним. */
static void reap_previous_helper(DWORD wait_ms)
{
    DWORD wr, code = 0;
    if (!g_helper_proc)
        return;
    wr = WaitForSingleObject(g_helper_proc, wait_ms);
    if (wr == WAIT_OBJECT_0) {
        GetExitCodeProcess(g_helper_proc, &code);
        log_msg("previous helper finished rc=%lu", (unsigned long)code);
    } else {
        log_msg("previous helper still parking after %lu ms; terminating",
                (unsigned long)wait_ms);
        TerminateProcess(g_helper_proc, 998);
        WaitForSingleObject(g_helper_proc, 3000);
    }
    CloseHandle(g_helper_proc);
    g_helper_proc = NULL;
}

static int read_u16(const unsigned char *p)
{
    return (int)p[0] | ((int)p[1] << 8);
}

static unsigned int read_u32(const unsigned char *p)
{
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) |
           ((unsigned int)p[2] << 16) | ((unsigned int)p[3] << 24);
}

static int inspect_bmp(void)
{
    FILE *f;
    unsigned char hdr[54];
    unsigned int off;
    unsigned int xppm, yppm;
    int w, h, planes, bpp;
    f = fopen(g_out, "rb");
    if (!f) return 0;
    if (fread(hdr, 1, 54, f) != 54) { fclose(f); return 0; }
    fclose(f);
    if (hdr[0] != 'B' || hdr[1] != 'M') return 0;
    off = read_u32(hdr + 10);
    w = (int)read_u32(hdr + 18);
    h = (int)read_u32(hdr + 22);
    planes = read_u16(hdr + 26);
    bpp = read_u16(hdr + 28);
    xppm = read_u32(hdr + 38);
    yppm = read_u32(hdr + 42);
    if (w <= 0 || h == 0 || planes != 1 || (bpp != 8 && bpp != 24)) return 0;
    if (h < 0) h = -h;
    g_img_w = w;
    g_img_h = h;
    g_img_bpp = bpp;
    g_img_samples = (bpp == 24) ? 3 : 1;
    g_img_pixeltype = (bpp == 24) ? TWPT_RGB : TWPT_GRAY;
    /* The dialog may have changed the resolution or mode.  The actual
       chosen resolution is stored by the helper in the BMP header. */
    if (xppm > 0) {
        g_img_dpi = (int)((double)xppm * 0.0254 + 0.5);
    } else {
        g_img_dpi = g_dpi;
    }
    if (g_img_dpi < 30 || g_img_dpi > 1200)
        g_img_dpi = g_dpi;
    g_have_bmp = 1;
    g_have_dims = 1;
    g_img_dib_ready = 1;
    log_msg("bmp accepted: %dx%d bpp=%d dpi=%d ppm=%u/%u off=%u",
            w, h, bpp, g_img_dpi, xppm, yppm, off);
    return 1;
}

static int run_scan_helper(void)
{
    char tempdir[MAX_PATH];
    char cmd[MAX_PATH * 3];
    char logfile[MAX_PATH];
    char ready[MAX_PATH + 16];
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    DWORD wr, code = 0;
    DWORD ticks;
    int color;
    FILE *f;

    reap_previous_helper(65000);
    cleanup_out();
    tempdir[0] = 0;
    if (!GetTempPathA(MAX_PATH, tempdir))
        strcpy(tempdir, "C:\\Windows\\Temp\\");
    snprintf(g_out, MAX_PATH, "%ssvoiscan_twain_%lu.bmp", tempdir,
             (unsigned long)GetCurrentProcessId());
    snprintf(ready, sizeof(ready), "%s.ready", g_out);
    DeleteFileA(ready);
    snprintf(ready, sizeof(ready), "%s.ready.tmp", g_out);
    DeleteFileA(ready);
    color = (g_pixeltype == TWPT_RGB) ? 1 : 0;
    snprintf(cmd, sizeof(cmd), "\"%s\" --twain-scan \"%s\" --dpi %d --color %d",
             g_exe, g_out, g_dpi, color);
    log_msg("run helper: dpi=%d color=%d type=%d exe=%s out=%s",
            g_dpi, color, g_pixeltype, g_exe, g_out);
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    memset(&pi, 0, sizeof(pi));
    ticks = GetTickCount();
    if (!CreateProcessA(NULL, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW,
                        NULL, NULL, &si, &pi)) {
        log_msg("CreateProcess failed: %lu cmd=%s", (unsigned long)GetLastError(), cmd);
        return 1;
    }
    /* Ждём либо выхода helper, либо ready-маркера: helper пишет BMP, затем
       сообщает о готовности и продолжает парковку каретки уже в фоне.
       PaperPort получает изображение, не дожидаясь возврата каретки. */
    for (;;) {
        wr = WaitForSingleObject(pi.hProcess, 50);
        if (wr == WAIT_OBJECT_0)
            break;
        if (ready_file_exists() && inspect_bmp()) {
            log_msg("helper bmp ready in %lu ms; helper still parking",
                    (unsigned long)(GetTickCount() - ticks));
            g_helper_proc = pi.hProcess;
            CloseHandle(pi.hThread);
            return 0;
        }
        if (GetTickCount() - ticks > 600000UL) {
            log_msg("helper timeout, terminating");
            TerminateProcess(pi.hProcess, 999);
            WaitForSingleObject(pi.hProcess, 3000);
            break;
        }
    }
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    log_msg("helper finished rc=%lu in %lu ms", (unsigned long)code,
            (unsigned long)(GetTickCount() - ticks));
    if (code == 5)
        return 5;                 /* user pressed Cancel in the SvoiScan dialog */
    if (code != 0)
        return 1;
    if (!inspect_bmp())
        return 1;
    snprintf(logfile, sizeof(logfile), "%s.log", g_out);
    f = fopen(logfile, "rb");
    if (f) {
        char buf[2048];
        size_t n = fread(buf, 1, sizeof(buf) - 1, f);
        buf[n] = 0;
        fclose(f);
        log_msg("helper log: %s", buf);
    }
    return 0;
}

static void notify_xferready(void)
{
    typedef TW_UINT16 (__stdcall *DSM_ENTRY_FN)(pTW_IDENTITY, pTW_IDENTITY,
                                               TW_UINT32, TW_UINT16,
                                               TW_UINT16, TW_MEMREF);
    HMODULE h;
    DSM_ENTRY_FN fn;
    TW_UINT16 rc = 0xffff;
    h = GetModuleHandleA("twain_32.dll");
    if (!h) h = LoadLibraryA("twain_32.dll");
    if (!h) {
        log_msg("notify: cannot load twain_32.dll");
        return;
    }
    fn = (DSM_ENTRY_FN)GetProcAddress(h, "DSM_Entry");
    if (!fn) {
        log_msg("notify: DSM_Entry not found");
        return;
    }
    rc = fn(&g_me, &g_app, DG_CONTROL, DAT_NULL, MSG_XFERREADY, 0);
    log_msg("notify XFERREADY rc=%d", rc);
}

static void notify_closedsreq(void)
{
    typedef TW_UINT16 (__stdcall *DSM_ENTRY_FN)(pTW_IDENTITY, pTW_IDENTITY,
                                               TW_UINT32, TW_UINT16,
                                               TW_UINT16, TW_MEMREF);
    HMODULE h;
    DSM_ENTRY_FN fn;
    TW_UINT16 rc = 0xffff;
    h = GetModuleHandleA("twain_32.dll");
    if (!h) h = LoadLibraryA("twain_32.dll");
    if (!h) return;
    fn = (DSM_ENTRY_FN)GetProcAddress(h, "DSM_Entry");
    if (!fn) return;
    rc = fn(&g_me, &g_app, DG_CONTROL, DAT_NULL, MSG_CLOSEDSREQ, 0);
    log_msg("notify CLOSEDSREQ rc=%d", rc);
}

static TW_UINT16 do_enable(void)
{
    int helper_rc;
    if (g_close_notified) {
        /* PaperPort calls ENABLEDS again while polling for the next page.
           We have exactly one page, so finish the job instead of scanning
           another one. */
        log_msg("ENABLE after transfer: re-sending CLOSEDSREQ");
        notify_closedsreq();
        return TWRC_SUCCESS;
    }
    g_state = 4;
    g_img_dib_ready = 0;
    log_msg("ENABLE: starting scan");
    helper_rc = run_scan_helper();
    if (helper_rc == 5) {
        /* The user cancelled in the SvoiScan dialog.  Tell TWAIN that the
           scan was cancelled; PaperPort closes the scan without creating
           an error document. */
        log_msg("ENABLE cancelled by user");
        return TWRC_CANCEL;
    }
    if (helper_rc != 0) {
        g_state = 3;
        return fail(TWCC_OPERATIONERROR);
    }
    g_state = 5;
    notify_xferready();
    return TWRC_SUCCESS;
}

static TW_UINT16 dat_userinterface(TW_UINT16 msg, TW_USERINTERFACE *ui)
{
    if (!ui) return fail(TWCC_BADVALUE);
    switch (msg) {
    case MSG_ENABLEDS:
    case MSG_ENABLEDSUIONLY:
        log_msg("userinterface ENABLEDS showui=%d modal=%d", ui->ShowUI, ui->ModalUI);
        return do_enable();
    case MSG_DISABLEDS:
        log_msg("userinterface DISABLEDS state=%d", g_state);
        if (g_state >= 4) g_state = 3;
        return TWRC_SUCCESS;
    default:
        return fail(TWCC_BADPROTOCOL);
    }
}

static TW_UINT16 dat_pendingxfers(TW_UINT16 msg, TW_PENDINGXFERS *p)
{
    if (!p) return fail(TWCC_BADVALUE);
    if (msg == MSG_ENDXFER) {
        p->Count = 0;
        p->EOJ = 0;
        log_msg("pending ENDXFER");
        if (g_state == 5 || g_state == 6) g_state = 4;
        if (!g_close_notified) {
            g_close_notified = 1;
            notify_closedsreq();
        }
        return TWRC_SUCCESS;
    }
    if (msg == MSG_GET) {
        p->Count = (g_state == 5) ? 1 : 0;
        p->EOJ = 0;
        log_msg("pending GET -> %u", p->Count);
        return TWRC_SUCCESS;
    }
    if (msg == MSG_RESET) {
        p->Count = 0;
        p->EOJ = 0;
        if (g_state == 5 || g_state == 6) g_state = 4;
        log_msg("pending RESET");
        return TWRC_SUCCESS;
    }
    return fail(TWCC_BADPROTOCOL);
}

static TW_UINT16 dat_event(TW_UINT16 msg, TW_EVENT *ev)
{
    if (!ev) return fail(TWCC_BADVALUE);
    if (msg != MSG_PROCESSEVENT) return fail(TWCC_BADPROTOCOL);
    ev->TWMessage = MSG_NULL;
    return TWRC_NOTDSEVENT;
}

static TW_UINT16 dat_identity(pTW_IDENTITY origin, TW_UINT16 msg, pTW_IDENTITY data)
{
    if (msg == MSG_GET) {
        if (!data) return fail(TWCC_BADVALUE);
        memcpy(data, &g_me, sizeof(TW_IDENTITY));
        return TWRC_SUCCESS;
    }
    if (msg == MSG_OPENDS) {
        if (!data) return fail(TWCC_BADVALUE);
        if (origin) memcpy(&g_app, origin, sizeof(g_app));
        g_me.Id = data->Id;
        g_state = 3;
        g_have_bmp = 0;
        g_have_dims = 0;
        g_img_dib_ready = 0;
        g_close_notified = 0;
        log_msg("OPENDS id=%lu app=%s", (unsigned long)g_me.Id,
                origin ? (char *)origin->ProductName : "(null)");
        return TWRC_SUCCESS;
    }
    if (msg == MSG_CLOSEDS) {
        log_msg("CLOSEDS state=%d", g_state);
        g_state = 1;
        cleanup_out();
        return TWRC_SUCCESS;
    }
    return fail(TWCC_BADPROTOCOL);
}

static TW_UINT16 dat_status(TW_UINT16 msg, TW_STATUS *s)
{
    if (msg != MSG_GET || !s) return fail(TWCC_BADPROTOCOL);
    s->ConditionCode = g_cc;
    s->Data = 0;
    return TWRC_SUCCESS;
}

static TW_UINT16 dat_imageinfo(TW_UINT16 msg, TW_IMAGEINFO *ii)
{
    if (msg != MSG_GET || !ii) return fail(TWCC_BADPROTOCOL);
    if (!g_have_dims) return fail(TWCC_SEQERROR);
    memset(ii, 0, sizeof(TW_IMAGEINFO));
    ii->XResolution = make_fix32((double)g_img_dpi);
    ii->YResolution = make_fix32((double)g_img_dpi);
    ii->ImageWidth = g_img_w;
    ii->ImageLength = g_img_h;
    ii->SamplesPerPixel = (TW_INT16)g_img_samples;
    ii->BitsPerSample[0] = 8;
    if (g_img_samples == 3) {
        ii->BitsPerSample[1] = 8;
        ii->BitsPerSample[2] = 8;
    }
    ii->BitsPerPixel = (TW_INT16)g_img_bpp;
    ii->Planar = FALSE;
    ii->PixelType = (TW_INT16)g_img_pixeltype;
    ii->Compression = TWCP_NONE;
    log_msg("IMAGEINFO %dx%d bpp=%d type=%d dpi=%d",
            g_img_w, g_img_h, g_img_bpp, g_img_pixeltype, g_img_dpi);
    return TWRC_SUCCESS;
}

static TW_UINT16 dat_imagenativexfer(TW_UINT16 msg, TW_HANDLE *phandle)
{
    FILE *f;
    long size, dibsize;
    HGLOBAL h;
    unsigned char *dst;
    unsigned char *buf;
    size_t got;
    if (msg != MSG_GET || !phandle) return fail(TWCC_BADPROTOCOL);
    if (g_state != 5 || !g_img_dib_ready || !g_have_bmp)
        return fail(TWCC_SEQERROR);
    f = fopen(g_out, "rb");
    if (!f) return fail(TWCC_FILEWRITEERROR);
    fseek(f, 0, SEEK_END);
    size = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (size <= 14) { fclose(f); return fail(TWCC_BADVALUE); }
    buf = (unsigned char *)malloc((size_t)size);
    if (!buf) { fclose(f); return fail(TWCC_LOWMEMORY); }
    got = fread(buf, 1, (size_t)size, f);
    fclose(f);
    if (got != (size_t)size) { free(buf); return fail(TWCC_FILEWRITEERROR); }
    dibsize = size - 14;
    h = GlobalAlloc(GMEM_MOVEABLE, (SIZE_T)dibsize);
    if (!h) { free(buf); return fail(TWCC_LOWMEMORY); }
    dst = (unsigned char *)GlobalLock(h);
    if (!dst) { GlobalFree(h); free(buf); return fail(TWCC_LOWMEMORY); }
    memcpy(dst, buf + 14, (size_t)dibsize);
    GlobalUnlock(h);
    free(buf);
    *phandle = (TW_HANDLE)h;
    g_state = 6;
    g_img_dib_ready = 0;
    log_msg("IMAGENATIVEXFER -> DIB size=%ld", dibsize);
    return TWRC_XFERDONE;
}

static void cleanup_temp_file(void)
{
    if (g_out[0]) {
        char logfile[MAX_PATH];
        snprintf(logfile, sizeof(logfile), "%s.log", g_out);
        DeleteFileA(logfile);
        DeleteFileA(g_out);
    }
}

/* ------------------------------------------------------------------ */
/* exported entry point                                                */

__declspec(dllexport) TW_UINT16 FAR PASCAL DS_Entry(pTW_IDENTITY pOrigin,
                              TW_UINT32 dg, TW_UINT16 dat, TW_UINT16 msg,
                              TW_MEMREF pData)
{
    TW_UINT16 rc = TWRC_SUCCESS;
    if (dg == DG_CONTROL) {
        switch (dat) {
        case DAT_IDENTITY:
            rc = dat_identity(pOrigin, msg, (pTW_IDENTITY)pData);
            break;
        case DAT_CAPABILITY:
            rc = dat_capability(msg, (TW_CAPABILITY *)pData);
            break;
        case DAT_USERINTERFACE:
            rc = dat_userinterface(msg, (TW_USERINTERFACE *)pData);
            break;
        case DAT_PENDINGXFERS:
            rc = dat_pendingxfers(msg, (TW_PENDINGXFERS *)pData);
            break;
        case DAT_EVENT:
            rc = dat_event(msg, (TW_EVENT *)pData);
            break;
        case DAT_STATUS:
            rc = dat_status(msg, (TW_STATUS *)pData);
            break;
        default:
            log_msg("unhandled control dat=0x%04x msg=0x%04x", dat, msg);
            rc = fail(TWCC_BADPROTOCOL);
            break;
        }
    } else if (dg == DG_IMAGE) {
        switch (dat) {
        case DAT_IMAGEINFO:
            rc = dat_imageinfo(msg, (TW_IMAGEINFO *)pData);
            break;
        case DAT_IMAGENATIVEXFER:
            rc = dat_imagenativexfer(msg, (TW_HANDLE *)pData);
            break;
        default:
            log_msg("unhandled image dat=0x%04x msg=0x%04x", dat, msg);
            rc = fail(TWCC_BADPROTOCOL);
            break;
        }
    } else {
        log_msg("unhandled dg=0x%04x dat=0x%04x msg=0x%04x", dg, dat, msg);
        rc = fail(TWCC_BADPROTOCOL);
    }
    return rc;
}

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        g_hinst = hinst;
        DisableThreadLibraryCalls(hinst);
        init_globals();
        log_msg("=== SvoiScan TWAIN loaded ===");
    } else if (reason == DLL_PROCESS_DETACH) {
        cleanup_temp_file();
    }
    return TRUE;
}
