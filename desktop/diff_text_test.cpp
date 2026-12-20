// Console-only model tests. Build with MSVC /std:c++17 /EHsc /utf-8.
#include <windows.h> // also exercise the SDK macros before the header
#include "diff_text.h"
#include <cstdio>
#include <cstring>

using vpdiff::compare;
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %s:%d %s\n", __func__, __LINE__, #x); return false; } } while (0)

static bool identical() {
    for (const std::string& bytes : {std::string(), std::string(u8"ё😀\n"), std::string("\xff\0", 2)}) {
        auto m = compare(bytes, bytes);
        CHECK(m.status == L"Файлы совпадают" && m.rows.empty() && m.groups == 0);
    }
    return true;
}

static bool binary() {
    for (const std::string& bad : {std::string("a\0b", 3), std::string("\x01"), std::string("\xc0\x80"),
                                   std::string("\xed\xa0\x80"), std::string("\xf0\x9f")}) {
        for (auto m : {compare(bad, "ok"), compare("ok", bad), compare(bad, "\xff")}) {
            CHECK(m.status == L"Двоичные файлы различаются" && m.rows.empty() && m.groups == 0);
        }
    }
    return true;
}

static bool size_limit() {
    const std::string tooBig(1024 * 1024 + 1, 'x');
    for (auto m : {compare(tooBig, ""), compare("", tooBig)}) {
        CHECK(m.rows.empty() && !m.groups && m.status.find(L"1 МиБ") != m.status.npos);
    }
    return true;
}

static bool alignment() {
    auto m = compare(u8"[api]\nport=80\nlegacy\nkeep\nold\nend\n", u8"[api]\nport=443\nkeep\nновая\nextra\nend\n");
    CHECK(m.status.empty() && m.groups == 2 && m.rows.size() == 7);
    const auto& r = m.rows;
    CHECK(r[0].group == -1 && r[0].a == L"[api]" && r[0].b == r[0].a && !r[0].aLen && !r[0].bLen);
    CHECK(r[1].group == 0 && r[1].left == 2 && r[1].right == 2 && r[1].b == L"port=443");
    CHECK(r[2].group == 0 && r[2].left == 3 && !r[2].right && r[2].b.empty() && r[2].aLen == 6);
    CHECK(r[3].group == -1 && r[3].left == 4 && r[3].right == 3 && r[3].a == L"keep");
    CHECK(r[4].group == 1 && r[4].left == 5 && r[4].right == 4 && r[4].b == L"новая");
    CHECK(r[5].group == 1 && !r[5].left && r[5].right == 5 && r[5].a.empty() && r[5].bLen == 5);
    CHECK(r[6].group == -1 && r[6].left == 6 && r[6].right == 6 && r[6].a == L"end");
    return true;
}

static bool utf16_ranges() {
    auto m = compare(u8"ё😀=😀;\na\U00010000.\nab\naXXb", u8"ё😀=😄;\na\U00010400.\naXXb\nab!");
    CHECK(m.rows.size() >= 2);
    const auto& a = m.rows[0];
    CHECK(a.aStart == 4 && a.bStart == 4 && a.aLen == 2 && a.bLen == 2);
    const auto& b = m.rows[1];
    CHECK(b.aStart == 1 && b.bStart == 1 && b.aLen == 2 && b.bLen == 2);
    for (auto v : {compare("ab", "aXXb"), compare("aXXb", "ab")}) {
        CHECK(v.rows.size() == 1);
        const auto& r = v.rows[0];
        CHECK(r.aStart == 1 && r.bStart == 1 && r.aLen == r.a.size() - 2 && r.bLen == r.b.size() - 2);
    }
    return true;
}

static bool line_endings() {
    auto m = compare("one\r\ntwo\rthree\nlast", "one\ntwo\nthree\nlast\n");
    CHECK(m.status.empty() && m.groups == 2 && m.rows.size() == 4);
    CHECK(m.rows[0].a.find(L"CRLF") != std::wstring::npos && m.rows[0].b.find(L"LF") != std::wstring::npos);
    CHECK(m.rows[1].a.find(L"CR") != std::wstring::npos);
    CHECK(m.rows[2].group == -1 && m.rows[2].a == L"three");
    CHECK(m.rows[3].group == 1 && m.rows[3].a != m.rows[3].b && m.rows[3].bLen);
    for (const auto& r : m.rows) {
        CHECK(r.a.find_first_of(L"\r\n") == r.a.npos && r.b.find_first_of(L"\r\n") == r.b.npos);
    }
    auto blank = compare("", "\n\n");
    CHECK(blank.groups == 1 && blank.rows.size() == 2 && !blank.rows[0].left && blank.rows[1].right == 2);
    auto extra = compare("x\n\n", "x\n");
    CHECK(extra.rows.size() == 2 && extra.rows[0].group == -1 && extra.rows[1].left == 2 && !extra.rows[1].right);
    return true;
}

static bool format_marks() {
    auto bom = compare(u8"\ufeffимя\nend", u8"имя\nend");
    CHECK(bom.rows.size() == 2 && bom.groups == 1 && bom.rows[1].group == -1);
    CHECK(bom.rows[0].a.find(L"BOM") != std::wstring::npos && bom.rows[0].b == L"имя");
    CHECK(bom.rows[0].aStart == 0 && bom.rows[0].aLen && !bom.rows[0].bLen);
    auto only = compare("", u8"\ufeff");
    CHECK(only.rows.size() == 1 && !only.rows[0].left && only.rows[0].b.find(L"BOM") != std::wstring::npos);
    auto tabs = compare(u8"\ufeff\tпуть\n\tа", u8"\ufeff\tпуть\n а");
    CHECK(tabs.rows.size() == 2 && tabs.rows[0].group == -1);
    CHECK(tabs.rows[0].a.find_first_of(L"\ufeff\t") == std::wstring::npos && tabs.rows[0].a == tabs.rows[0].b);
    CHECK(tabs.rows[1].a != tabs.rows[1].b && tabs.rows[1].a.find(L'\t') == std::wstring::npos);
    CHECK(tabs.rows[1].aLen && tabs.rows[1].bLen == 1);
    return true;
}

static bool large_files() {
    // Widely separated edits around repeated context, including a long insertion.
    std::string context, inserted;
    for (int i = 0; i < 30000; ++i) context += "same\n";
    for (int i = 0; i < 5000; ++i) inserted += "new\n";
    auto m = compare("old\n" + context + "a", inserted + context + "b");
    CHECK(m.status.empty() && m.groups == 2 && m.rows.size() == 35001);
    CHECK(m.rows.front().left == 1 && m.rows.front().right == 1 && !m.rows[4999].left);
    CHECK(m.rows[5000].group == -1 && m.rows[5000].left == 2 && m.rows[5000].right == 5001);
    CHECK(m.rows.back().group == 1 && m.rows.back().left == 30002 && m.rows.back().right == 35001);
    constexpr size_t limit = 1024 * 1024;
    auto big = compare(std::string(limit, 'a'), std::string(limit - 1, 'a') + "z");
    CHECK(big.rows.size() == 1 && big.rows[0].aStart == limit - 1 && big.rows[0].bLen == 1);
    auto dense = compare(std::string(limit, '\n'), std::string(limit, '\r'));
    CHECK(dense.groups == 1 && dense.rows.size() == limit && dense.rows.back().left == int(limit));
    return true;
}

static bool literal_markers() {
    for (auto m : {compare(u8"⟨BOM⟩a", u8"\ufeffa"), compare("\t", u8"⟨TAB⟩"),
                   compare(u8"\t⟨TAB⟩", u8"⟨TAB⟩\t")}) {
        CHECK(m.rows.size() == 1 && m.groups == 1);
        const auto& r = m.rows[0];
        CHECK(r.a != r.b && (r.aLen || r.bLen));
    }
    return true;
}

static bool empty_line_marks() {
    auto plus = compare("", "\r\n");
    CHECK(plus.rows.size() == 1 && !plus.rows[0].left && plus.rows[0].right == 1);
    CHECK(plus.rows[0].b.find(L"CRLF") != std::wstring::npos && plus.rows[0].bLen == plus.rows[0].b.size());
    auto minus = compare("x\n\n", "x\n");
    CHECK(minus.rows.size() == 2 && !minus.rows[1].right && minus.rows[1].aLen);
    CHECK(minus.rows[1].a.find(L"LF") != std::wstring::npos && minus.rows[1].b.empty());
    return true;
}

int main(int argc, char** argv) {
    int ran = 0;
#define RUN(name) if (argc == 1 || !std::strcmp(argv[1], #name)) { if (!name()) return 1; ++ran; std::puts("PASS " #name); }
    RUN(identical);
    RUN(binary);
    RUN(size_limit);
    RUN(alignment);
    RUN(utf16_ranges);
    RUN(line_endings);
    RUN(format_marks);
    RUN(large_files);
    RUN(literal_markers);
    RUN(empty_line_marks);
    if (!ran) return 2;
    std::printf("PASS %d diff tests\n", ran);
}
