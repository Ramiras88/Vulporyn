#pragma once
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <algorithm>
#include <map>
#include <string>
#include <string_view>
#include <vector>

namespace vpdiff {
struct Row {
    int left = 0, right = 0;
    std::wstring a, b;
    size_t aStart = 0, aLen = 0, bStart = 0, bLen = 0;
    int group = -1;
};
struct Model {
    std::vector<Row> rows;
    int groups = 0;
    std::wstring status;
};

namespace detail {
inline bool decode(const std::string& raw, std::wstring& text) {
    if (raw.empty()) return true;
    text.resize(raw.size());
    const int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, raw.data(), int(raw.size()),
                                      text.data(), int(text.size()));
    if (!n) return false;
    text.resize(n);
    for (wchar_t c : text)
        if (c < 32 && c != L'\r' && c != L'\n' && c != L'\t') return false;
    return true;
}

using View = std::wstring_view;
using Lines = std::vector<View>;

// Include terminators in the keys. A final separator ends the current line;
// it does not invent an additional numbered row.
inline Lines lines(View text) {
    Lines out;
    while (!text.empty()) {
        size_t n = text.find_first_of(L"\r\n");
        if (n == text.npos) n = text.size();
        else if (text[n++] == L'\r' && n < text.size() && text[n] == L'\n') ++n;
        out.push_back(text.substr(0, n));
        text.remove_prefix(n);
    }
    return out;
}

inline View ending(View& s) {
    if (s.empty()) return {};
    if (s.back() == L'\r') { s.remove_suffix(1); return L"⟨CR⟩"; }
    if (s.back() != L'\n') return L"⟨без перевода строки⟩";
    s.remove_suffix(1);
    if (!s.empty() && s.back() == L'\r') { s.remove_suffix(1); return L"⟨CRLF⟩"; }
    return L"⟨LF⟩";
}

inline void display(Row& r, View a, View b) {
    View ea = ending(a), eb = ending(b);
    auto render = [](View text, std::wstring& cell, bool escape = false) {
        cell.clear();
        for (wchar_t c : text) {
            if (c == L'\t') cell += L"⟨TAB⟩";
            else if (c == L'\ufeff') cell += L"⟨BOM⟩";
            else if (escape && c == L'⟨') cell += L"⟨⟨";
            else cell += c;
        }
    };
    render(a, r.a); render(b, r.b);
    // A literal marker in the file must not hide a change to an actual tab/BOM.
    if (a != b && r.a == r.b) { render(a, r.a, true); render(b, r.b, true); }
    if (ea != eb && r.left && r.right) { r.a += ea; r.b += eb; }
    else if (!r.left && b.empty()) r.b = eb;
    else if (!r.right && a.empty()) r.a = ea;
}

// A single highlighted range per cell. Don't split a UTF-16 surrogate pair
// even if the two code points share only their high or only their low half.
inline void highlight(Row& r) {
    const auto& a = r.a;
    const auto& b = r.b;
    size_t i = 0, u = a.size(), v = b.size();
    while (i < u && i < v && a[i] == b[i]) ++i;
    if (i && IS_HIGH_SURROGATE(a[i - 1])) --i;
    while (u > i && v > i && a[u - 1] == b[v - 1]) { --u; --v; }
    if (u < a.size() && IS_LOW_SURROGATE(a[u])) { ++u; ++v; }
    r.aStart = r.bStart = i;
    r.aLen = u - i; r.bLen = v - i;
}

inline Model align(const Lines& a, const Lines& b) {
    Model m;
    m.rows.reserve((std::max)(a.size(), b.size()));
    size_t i = 0, j = 0;
    auto common = [&] {
        Row& r = m.rows.emplace_back();
        r.left = int(i + 1); r.right = int(j + 1);
        display(r, a[i++], b[j++]);
    };
    auto gap = [&](size_t endA, size_t endB) {
        if (i == endA && j == endB) return;
        while (i < endA || j < endB) {
            Row& r = m.rows.emplace_back();
            r.group = m.groups;
            if (i < endA) r.left = int(i + 1);
            if (j < endB) r.right = int(j + 1);
            display(r, r.left ? a[i++] : View{}, r.right ? b[j++] : View{});
            highlight(r);
        }
        ++m.groups;
    };
    while (i < a.size() && j < b.size() && a[i] == b[j]) common();
    size_t u = a.size(), v = b.size();
    while (i < u && j < v && a[u - 1] == b[v - 1]) { --u; --v; }

    // Give equal lines the same ID once, without hashes. This bounds even
    // repeated comparisons of very long, almost identical lines. Ordered
    // interning is O(bytes log lines); all subsequent probes use integers.
    std::vector<int> ax, by;
    if (i < u && j < v) {
        std::map<View, int> keys;
        auto index = [&](const Lines& src, size_t first, size_t last, std::vector<int>& ids) {
            ids.resize(last);
            for (size_t k = first; k < last; ++k)
                ids[k] = keys.try_emplace(src[k], int(keys.size())).first->second;
        };
        index(a, i, u, ax);
        index(b, j, v, by);
    }

    // At most one million LCS comparisons (plus the zero row and column).
    const size_t n = u - i, p = v - j;
    if (n && p && n <= 1'000'000 / p) {
        std::vector<int> table((n + 1) * (p + 1));
        auto at = [&](size_t x, size_t y) -> int& { return table[(u - x) * (p + 1) + v - y]; };
        for (size_t x = u; x-- > i; ) {
            for (size_t y = v; y-- > j; ) {
                at(x, y) = ax[x] == by[y] ? 1 + at(x + 1, y + 1) : (std::max)(at(x + 1, y), at(x, y + 1));
            }
        }
        size_t x = i, y = j;
        while (x < u && y < v) {
            if (ax[x] == by[y]) { gap(x, y); common(); ++x; ++y; }
            else if (at(x + 1, y) >= at(x, y + 1)) ++x;
            else ++y;
        }
    } else {
        // Large interiors: grow both frontiers until an exact line on one
        // side matches the other. Each search consumes at least its radius
        // in rows. Ordered maps bound worst-case work to O(bytes log lines)
        // and space to O(lines); alignment here need not be a shortest edit.
        std::map<int, size_t> left, right;
        while (i < u && j < v) {
            if (ax[i] == by[j]) { common(); continue; }
            left.clear(); right.clear();
            size_t x = i, y = j;
            while (x < u || y < v) {
                if (x < u) {
                    auto match = right.find(ax[x]);
                    if (match != right.end()) { gap(x, match->second); break; }
                    left.try_emplace(ax[x], x);
                }
                if (y < v) {
                    auto match = left.find(by[y]);
                    if (match != left.end()) { gap(match->second, y); break; }
                    right.try_emplace(by[y], y);
                }
                ++x; ++y;
            }
            if (x >= u && y >= v) break;
        }
    }
    gap(u, v);
    while (i < a.size()) common();
    return m;
}
} // namespace detail

inline Model compare(const std::string& a, const std::string& b) {
    constexpr size_t limit = 1024 * 1024;
    if (a.size() > limit || b.size() > limit)
        return {{}, 0, L"Для сравнения размер каждого файла не должен превышать 1 МиБ"};
    if (a == b) return {{}, 0, L"Файлы совпадают"};
    std::wstring x, y;
    if (!detail::decode(a, x) || !detail::decode(b, y))
        return {{}, 0, L"Двоичные файлы различаются"};
    if (!x.empty() && !y.empty() && x.front() == L'\ufeff' && y.front() == L'\ufeff') {
        x.erase(0, 1); y.erase(0, 1);
    }
    return detail::align(detail::lines(x), detail::lines(y));
}
} // namespace vpdiff
