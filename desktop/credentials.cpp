#define UNICODE
#include <string>
#include <windows.h>

#include <wincred.h>
// Invoked as an OpenSSH askpass helper. Never type secrets into terminal cells.
extern "C" int credential_dialog(const wchar_t *endpoint,
                                 const wchar_t *prompt) {
  HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
  if (GetFileType(out) != FILE_TYPE_PIPE)
    return 1;
  DWORD written = 0;
  std::wstring target = L"Vulporyn/SSH/";
  target += endpoint;
  std::wstring caption = L"Vulporyn · SSH · ";
  caption += endpoint;
  std::wstring question(prompt);
  if (question.find(L"Are you sure you want to continue connecting") !=
      std::wstring::npos) {
    if (question.find(L"SHA256:") == std::wstring::npos)
      return 1;
    const bool yes =
        MessageBoxW(nullptr,
                    (L"Сверьте отпечаток ключа с владельцем сервера. Если он "
                     L"не совпадает, нажмите «Нет».\n\n" +
                     question)
                        .c_str(),
                    caption.c_str(),
                    MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING |
                        MB_SETFOREGROUND) == IDYES;
    const char *response = yes ? "yes\n" : "no\n";
    return WriteFile(out, response, (DWORD)strlen(response), &written, nullptr)
               ? 0
               : 1;
  }
  const bool passphrase = question.rfind(L"Enter passphrase for key ",0)==0;
  if ((!passphrase && question.find(L"password:") == std::wstring::npos) ||
      question.find(L'\n') != std::wstring::npos)
    return 1;
  wchar_t name[CREDUI_MAX_USERNAME_LENGTH + 1] = {};
  wchar_t secret[CREDUI_MAX_PASSWORD_LENGTH + 1] = {};
  auto user = std::wstring(endpoint);
  user.resize(user.find(L'@'));
  wcscpy_s(name, user.c_str());
  CREDUI_INFOW info{sizeof(CREDUI_INFOW)};
  info.pszCaptionText = passphrase ? L"Vulporyn — пароль закрытого ключа" : L"Vulporyn — пароль SSH";
  info.pszMessageText = caption.c_str();
  BOOL save = FALSE;
  DWORD flags = CREDUI_FLAGS_GENERIC_CREDENTIALS | CREDUI_FLAGS_ALWAYS_SHOW_UI |
                CREDUI_FLAGS_KEEP_USERNAME | CREDUI_FLAGS_DO_NOT_PERSIST;
  if (!passphrase && !GetEnvironmentVariableW(L"VULPORYN_TEST_DIR", nullptr, 0) &&
      !GetEnvironmentVariableW(L"VULPORYN_NO_CREDENTIAL_STORE", nullptr, 0)) {
    flags |= CREDUI_FLAGS_SHOW_SAVE_CHECK_BOX;
    PCREDENTIALW record = nullptr;
    if (CredReadW(target.c_str(), CRED_TYPE_GENERIC, 0, &record)) {
      if (record->UserName && user == record->UserName &&
          record->CredentialBlobSize < sizeof(secret) && record->CredentialBlobSize > 0) {
        memcpy(secret, record->CredentialBlob, record->CredentialBlobSize);
      }
      if(record->CredentialBlob) SecureZeroMemory(record->CredentialBlob, record->CredentialBlobSize);
      CredFree(record);
    }
  }
  auto rc = CredUIPromptForCredentialsW(&info, target.c_str(), nullptr, 0, name,
                                        ARRAYSIZE(name), secret,
                                        ARRAYSIZE(secret), &save, flags);
  int result = 1;
  if (rc == NO_ERROR && secret[0] && !wcspbrk(secret, L"\r\n")) {
    if (save && (flags & CREDUI_FLAGS_SHOW_SAVE_CHECK_BOX)) {
      CREDENTIALW item{};
      item.Type = CRED_TYPE_GENERIC;
      item.Persist = CRED_PERSIST_LOCAL_MACHINE;
      item.TargetName = target.data();
      item.UserName = user.data();
      item.CredentialBlob = (LPBYTE)secret;
      item.CredentialBlobSize = (DWORD)(wcslen(secret) * sizeof(wchar_t));
      if (!CredWriteW(&item, 0))
        MessageBoxW(nullptr,
                    L"Не удалось сохранить пароль. Продолжаем без сохранения.",
                    caption.c_str(), MB_ICONWARNING);
    }
    char bytes[4 * ARRAYSIZE(secret) + 1] = {};
    int len = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, secret,
                                  (int)wcslen(secret), bytes, sizeof(bytes) - 1,
                                  nullptr, nullptr);
    if (len > 0) {
      bytes[len++] = '\n';
      if (WriteFile(out, bytes, len, &written, nullptr) &&
          written == (DWORD)len)
        result = 0;
    }
    SecureZeroMemory(bytes, sizeof bytes);
  }
  SecureZeroMemory(secret, sizeof secret);
  return result;
}
