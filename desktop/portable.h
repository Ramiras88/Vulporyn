#pragma once
#include <windows.h>
#include <string>

// The current process owns at most one portable window. No plaintext shadow
// directory, ambient profile redirection, or password in the child command line.
bool portable_export(unsigned mask,std::string& data,std::wstring& error);
bool portable_validate(const std::string& data);
namespace portable {
bool active() noexcept;
const std::string& payload() noexcept;
bool persist(const std::string& data);
bool create(const std::wstring& directory,const std::string& data,const std::wstring& password,std::wstring& error);
bool attach(const std::wstring& directory,const std::wstring& password,std::wstring& error);
bool spawn(HWND owner);
char readLog();
bool writeLog(char value);
}
