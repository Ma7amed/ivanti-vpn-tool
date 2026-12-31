/* VPN Tool launcher - the tiny vpn.exe that Win+R starts.
 *
 * It has no console window of its own. It reads %LOCALAPPDATA%\VPNTool\launch.txt
 * (line 1: program, line 2: script or empty - written by "vpn install") and starts
 *     wt.exe -w new --title "VPN Tool" <program> [script] [args]
 * so the tool opens straight in Windows Terminal: no black window. As administrator, except for
 * the commands that don't need it (see NO_ADMIN): those open without the Windows question.
 * vpn-core.exe older than v20261231.3 can only run as administrator: PLAIN_OK (a file next to it,
 * written by the tool) says that it can do without.
 * Without Windows Terminal it starts the program as administrator directly.
 * Named vpnoff.exe it adds "off".
 *
 * Build: windres vpnlauncher.rc -O coff -o res.o
 *        gcc -O2 -s -municode -mwindows -o vpnlauncher.exe vpnlauncher.c res.o -lshell32
 */
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

#define BIG 8192

static void trim(wchar_t *s) {
    size_t n = wcslen(s);
    while (n && (s[n - 1] == L'\r' || s[n - 1] == L'\n' || s[n - 1] == L' ')) s[--n] = 0;
}

/* "report" and "inspect" are not here: they read Ivanti's window, and Windows doesn't allow that
   without administrator rights when the tool (as administrator) had started Ivanti */
static const wchar_t *NO_ADMIN[] = { L"config", L"update", L"rollback", L"setup", L"profile", L"install", L"help" };
#define PLAIN_OK L"no-admin-ok.txt"

/* is it just one of the commands above? */
static int no_admin_needed(const wchar_t *args) {
    wchar_t w[16] = {0};
    size_t n = wcscspn(args, L" \t"), k;
    if (n == 0 || n > 15 || args[n + wcsspn(args + n, L" \t")]) return 0;
    wmemcpy(w, args, n);
    for (k = 0; k < sizeof(NO_ADMIN) / sizeof(*NO_ADMIN); k++)
        if (!_wcsicmp(w, NO_ADMIN[k])) return 1;
    return 0;
}

static int launch(const wchar_t *file, const wchar_t *params, const wchar_t *dir, int admin) {
    SHELLEXECUTEINFOW si = { sizeof(si) };
    si.fMask = SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI;
    si.lpVerb = admin ? L"runas" : L"open";
    si.lpFile = file;
    si.lpParameters = params;
    si.lpDirectory = dir;
    si.nShow = SW_SHOWNORMAL;
    if (ShellExecuteExW(&si)) return 0;
    return (int)GetLastError();
}

/* the command line after our own program name */
static const wchar_t *own_args(void) {
    const wchar_t *p = GetCommandLineW();
    if (*p == L'"') { p++; while (*p && *p != L'"') p++; if (*p) p++; }
    else while (*p && *p != L' ' && *p != L'\t') p++;
    while (*p == L' ' || *p == L'\t') p++;
    return p;
}

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, PWSTR cmd, int show) {
    wchar_t local[MAX_PATH], home[MAX_PATH], cfg[MAX_PATH], me[MAX_PATH], wt[MAX_PATH];
    if (!GetEnvironmentVariableW(L"LOCALAPPDATA", local, MAX_PATH)) return 1;
    _snwprintf(home, MAX_PATH, L"%ls\\VPNTool", local);
    _snwprintf(cfg, MAX_PATH, L"%ls\\launch.txt", home);

    /* read launch.txt (UTF-8) */
    char raw[4 * MAX_PATH] = {0};
    DWORD got = 0;
    HANDLE f = CreateFileW(cfg, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) {
        MessageBoxW(NULL, L"VPN Tool isn't set up on this PC yet.\n\n"
                          L"Run the vpn.exe you downloaded from GitHub once - it sets up Win+R → vpn.",
                    L"VPN Tool", MB_ICONINFORMATION);
        return 1;
    }
    ReadFile(f, raw, sizeof(raw) - 1, &got, NULL);
    CloseHandle(f);
    char *start = raw;
    if ((unsigned char)raw[0] == 0xEF && (unsigned char)raw[1] == 0xBB && (unsigned char)raw[2] == 0xBF) start += 3;
    wchar_t text[4 * MAX_PATH] = {0};
    MultiByteToWideChar(CP_UTF8, 0, start, -1, text, 4 * MAX_PATH);
    wchar_t *prog = text, *script = wcschr(text, L'\n');
    if (script) { *script++ = 0; trim(script); } else script = L"";
    trim(prog);
    if (!*prog) return 1;

    /* vpnoff.exe -> "off" */
    GetModuleFileNameW(NULL, me, MAX_PATH);
    wchar_t *base = wcsrchr(me, L'\\'); base = base ? base + 1 : me;
    CharLowerW(base);
    const wchar_t *extra = wcsstr(base, L"off") ? L"off " : L"";

    /* "program" ["script"] [off] [your args] */
    static wchar_t line[BIG], params[BIG];
    if (*script) _snwprintf(line, BIG, L"\"%ls\" \"%ls\" %ls%ls", prog, script, extra, own_args());
    else         _snwprintf(line, BIG, L"\"%ls\" %ls%ls", prog, extra, own_args());

    int admin = *extra || !no_admin_needed(own_args());
    if (!admin && !*script) {                               /* vpn-core.exe: an old one? */
        wchar_t ok[MAX_PATH];
        _snwprintf(ok, MAX_PATH, L"%ls\\%ls", home, PLAIN_OK);
        if (GetFileAttributesW(ok) == INVALID_FILE_ATTRIBUTES) admin = 1;
    }

    /* Windows Terminal */
    _snwprintf(wt, MAX_PATH, L"%ls\\Microsoft\\WindowsApps\\wt.exe", local);
    if (GetFileAttributesW(wt) != INVALID_FILE_ATTRIBUTES) {
        _snwprintf(params, BIG, L"-w new --title \"VPN Tool\" -d \"%ls\" %ls", home, line);
        int err = launch(wt, params, home, admin);
        if (err == 0 || err == ERROR_CANCELLED) return 0;     /* started, or you said No */
    }
    /* no Windows Terminal: the program itself */
    if (*script) _snwprintf(params, BIG, L"\"%ls\" %ls%ls", script, extra, own_args());
    else         _snwprintf(params, BIG, L"%ls%ls", extra, own_args());
    int err = launch(prog, params, home, admin);
    if (err && err != ERROR_CANCELLED) {
        wchar_t msg[BIG];
        _snwprintf(msg, BIG, L"Couldn't start:\n%ls\n\nError %d. Run the vpn.exe from GitHub again to repair.", prog, err);
        MessageBoxW(NULL, msg, L"VPN Tool", MB_ICONWARNING);
        return 1;
    }
    return 0;
}
