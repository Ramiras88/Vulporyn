"""Data-only Tabby block YAML subset. Keep in sync with ssh_tabby.rs."""

import re

_FORMAT = "Неподдерживаемая структура YAML Tabby."
_BOUNDS = "Превышено ограничение размера или сложности файла Tabby."
# First colon followed by space or end: hotkey IDs may themselves contain colons.
_FIELD = re.compile(r"([a-zA-Z0-9_][a-zA-Z0-9_.:-]*?) *:(?: +(.*)|$)")


def _scalar(raw):
    if raw.startswith(("'", '"')):
        quote = raw[0]
        value = []
        i = 1
        while i < len(raw):
            c = raw[i]
            i += 1
            if c == quote:
                if quote == "'" and raw[i:i+1] == "'":
                    i += 1
                elif i == len(raw) or raw[i:].startswith(" ") and raw[i:].lstrip(" ").startswith("#"):
                    return "".join(value)
                else:
                    break
            elif quote == '"' and c == "\\":
                if i == len(raw) or raw[i] not in '\\"/':
                    break
                c = raw[i]
                i += 1
            value.append(c)
        raise ValueError(_FORMAT)
    raw = raw.partition(" #")[0].rstrip(" ")
    if raw == "[]":
        return []
    if raw == "{}":
        return {}
    if raw in ("", "~", "null", "Null", "NULL"):
        return ""
    if raw in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return raw.lower() == "true"
    if raw in ("?", "-"):
        raise ValueError(_FORMAT)
    if raw[0] in "&*!|>{}[],%@`" or raw.startswith(("- ", "? ")) or raw.endswith(":") or ": " in raw:
        raise ValueError(_FORMAT)
    return raw


def _tokens(text):
    # Expand '- key: value' to a list item and a mapping at its actual column.
    tokens = []
    for line in text.split("\n"):
        body = line.strip(" ")
        if not body or body.startswith("#"):
            continue
        if len(tokens) >= 65536:
            raise ValueError(_BOUNDS)
        indent = len(line) - len(line.lstrip(" "))
        item = body == "-" or body.startswith("- ")
        if item:
            content = body[1:].lstrip(" ")
            if not _FIELD.fullmatch(content):
                tokens.append((indent, "", content))
                continue
            tokens.append((indent, "", ""))
            indent += len(body) - len(content)
            body = content
        field = _FIELD.fullmatch(body)
        if not field:
            raise ValueError(_FORMAT)
        tokens.append((indent, field[1], field[2] or ""))
    return tokens


def _document(text):
    if len(text.encode("utf-8")) > 1024 * 1024:
        raise ValueError(_BOUNDS)
    if re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff]", text):
        raise ValueError(_FORMAT)
    # Encrypted vaults can precede this flag and span several lines.
    for match in re.finditer(r"^encrypted *:(?: +(.*)|$)", text, re.MULTILINE):
        if (match[1] or "").partition(" #")[0].rstrip(" ") != "false":
            raise ValueError("Файл Tabby зашифрован. Нужен незашифрованный файл.")
    tokens = _tokens(text)
    pos = 0

    def block(depth):
        nonlocal pos
        if depth > 24:
            raise ValueError(_BOUNDS)
        column, first, _ = tokens[pos]
        mapping, items = {}, []
        while pos < len(tokens):
            indent, key, raw = tokens[pos]
            if indent != column or bool(first) != bool(key):
                break
            pos += 1
            if not raw or raw.startswith("#"):
                child = pos < len(tokens) and (tokens[pos][0] > column or (
                    key and tokens[pos][0] == column and not tokens[pos][1]))
                value = block(depth + 1) if child else ""
            else:
                value = _scalar(raw)
            if not key:
                items.append(value)
            elif key in mapping:
                raise ValueError(_FORMAT)
            else:
                mapping[key] = value
        return mapping if first else items

    if not tokens or tokens[0][0] or not tokens[0][1]:
        raise ValueError(_FORMAT)
    root = block(0)
    if pos != len(tokens):
        raise ValueError(_FORMAT)
    return root


def _records(value):
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(_FORMAT)
    if len(value) > 4096:
        raise ValueError(_BOUNDS)
    return value


def _field(record, key):
    value = record.get(key, "")
    if not isinstance(value, str):
        raise ValueError(_FORMAT)
    return value


_PROFILE = {
    "type", "id", "name", "group", "options", "icon", "color", "weight", "disableDynamicTitle",
    "terminalColorScheme", "behaviorOnSessionEnd", "clearServiceMessagesOnConnect",
    "isTemplate", "isBuiltin",
}
_OPTIONS = {
    "host", "user", "port", "auth", "password", "privateKeys", "privateKey", "identityFile",
    "passphrase", "keepaliveInterval", "keepaliveCountMax", "readyTimeout", "x11", "skipBanner",
    "agentForward", "warnOnClose", "algorithms", "scripts", "reuseSession", "input", "cwd",
    "rememberCwd", "term",
}
_ROUTES = {
    "jumpHost", "proxyCommand", "socksProxyHost", "socksProxyPort", "httpProxyHost",
    "httpProxyPort", "forwardedPorts", "gateway", "proxy", "proxyJump", "socksProxy",
    "httpProxy", "tunnel",
}


def _status(profile, opts):
    # Only known non-routing options may be discarded. An unfamiliar transport
    # must never become a selectable direct connection.
    for record in (profile, opts):
        for key in _ROUTES & record.keys():
            value = record[key]
            if value != "" and not (key == "forwardedPorts" and value == []):
                return "proxy"
    if profile.keys() - _PROFILE - _ROUTES or opts.keys() - _OPTIONS - _ROUTES:
        return "skip"
    if any(profile.get(k, False) is not False for k in ("isTemplate", "isBuiltin")):
        return "skip"
    if not _field(opts, "user"):
        return "missing"
    if "port" in opts and not _field(opts, "port"):
        return "invalid"
    auth = _field(opts, "auth")
    if auth not in ("", "password", "keyboardInteractive", "publicKey", "agent"):
        return "skip"
    if auth in ("publicKey", "agent") or any(opts.get(k, "") not in ("", [], {}) for k in (
            "privateKeys", "privateKey", "identityFile")):
        return "key"
    return "new"


_ROOT = {
    "version", "profiles", "groups", "profileDefaults", "ssh", "encrypted", "vault",
    "configSync", "terminal", "hotkeys", "appearance", "accessibility", "hacks", "recoverTabs",
    "enableAnalytics", "enableWelcomeTab", "electronFlags", "enableAutomaticUpdates",
    "hideTray", "enableExperimentalFeatures", "pluginBlacklist", "commandBlacklist",
    "providerBlacklist", "profileBlacklist", "language", "defaultQuickConnectProvider",
    "showProfileTree", "local", "serial", "telnet", "pluginManager", "clickThroughLinks",
    "titleControl", "colorSchemes",
}
_GROUP = {
    "id", "name", "parentGroupId", "icon", "color", "defaults", "editable", "profiles",
}
_SSH = {
    "warnOnClose", "winSCPPath", "agentType", "agentPath", "x11Display", "knownHosts",
    "verifyHostKeys", "clearServiceMessagesOnConnect",
}
_PROVIDERS = {
    "ssh", "local", "serial", "telnet", "__nonStructural",
}
_DEFAULT_PROFILE = {
    "disableDynamicTitle", "clearServiceMessagesOnConnect", "behaviorOnSessionEnd", "icon",
    "color", "terminalColorScheme", "options",
}
_DEFAULT_OPTIONS = {
    "keepaliveInterval", "keepaliveCountMax", "readyTimeout", "x11", "skipBanner",
    "agentForward", "warnOnClose", "algorithms", "reuseSession", "input", "cwd", "rememberCwd",
    "term",
}


def _section(obj, key, allowed):
    value = obj.get(key, {})
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ValueError(_FORMAT)
    return value


def _defaults(obj, key):
    # Never resolve inherited endpoints, authentication or routes ourselves.
    providers = _section(obj, key, _PROVIDERS)
    ssh = _section(providers, "ssh", _DEFAULT_PROFILE)
    _section(ssh, "options", _DEFAULT_OPTIONS)


def parse(text: str) -> list[tuple[str, str, str, str, str, str]]:
    root = _document(text)
    if root.keys() - _ROOT:
        raise ValueError(_FORMAT)
    _section(root, "ssh", _SSH)
    _defaults(root, "profileDefaults")
    groups = {}
    for group in _records(root.get("groups", [])):
        gid = _field(group, "id")
        name = _field(group, "name")
        if not gid or gid in groups or not name or group.keys() - _GROUP:
            raise ValueError(_FORMAT)
        # Limit expansion before a single group name is fanned out to all rows.
        if len(name.encode("utf-16-le")) > 128:
            raise ValueError(_BOUNDS)
        if group.get("profiles", []) != []:
            raise ValueError(_FORMAT)
        _defaults(group, "defaults")
        groups[gid] = name
    rows = []
    for profile in _records(root.get("profiles")):
        name = _field(profile, "name")
        gid = _field(profile, "group")
        group_name = groups.get(gid, gid)
        if _field(profile, "type") != "ssh":
            rows.append((name, "", "", "", group_name, "protocol"))
            continue
        opts = profile.get("options", {})
        if not isinstance(opts, dict):
            raise ValueError(_FORMAT)
        rows.append((name, _field(opts, "host"), _field(opts, "user"),
                     _field(opts, "port"), group_name, _status(profile, opts)))
    return rows
