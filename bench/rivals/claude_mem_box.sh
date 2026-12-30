#!/bin/bash
# Runs a claude-mem program in a closed box: no internet, no password store, no files of the user, its own home.
D=$HOME/.cache/qb/dl; : "${CM_HOME:?CM_HOME missing}"
# The project it is started in, but only when that is a test project.
case "$PWD" in $D/*|$HOME/.cache/qb/rivals/ask/*) HERE="$PWD";; *) HERE="$CM_HOME";; esac
P="(version 1)(allow default)(deny network*)(allow network-outbound (remote ip \"localhost:*\") (remote unix-socket))(allow network-bind (local ip \"localhost:*\") (local unix-socket))(allow network-inbound (local ip \"localhost:*\") (local unix-socket))
(deny file-read* (subpath \"$HOME\"))(allow file-read-metadata)(allow file-read* (subpath \"$D/cmem\") (subpath \"$D/bun\") (subpath \"$HOME/.nvm/versions\") (subpath \"$CM_HOME\") (subpath \"${CM_LOGS:-$CM_HOME}\") (subpath \"$HERE\"))
(deny file-write*)(allow file-write* (subpath \"$CM_HOME\") (subpath \"/private/tmp\") (subpath \"/private/var/folders\") (subpath \"/dev\"))
(deny process-exec (literal \"/usr/bin/security\") (literal \"/usr/bin/osascript\") (literal \"/usr/bin/open\"))(deny mach-lookup (global-name \"com.apple.SecurityServer\") (global-name \"com.apple.securityd.xpc\"))"
export HOME="$CM_HOME" CLAUDE_MEM_DATA_DIR="$CM_HOME/.claude-mem" DO_NOT_TRACK=1 CLAUDE_MEM_TELEMETRY=0 BUN="$D/bun/bun-darwin-aarch64/bun" CLAUDE_PLUGIN_ROOT="$D/cmem/plug" PATH="$D/cmem/bin:$D/bun/bun-darwin-aarch64:$PATH"
unset CLAUDE_CODE_OAUTH_TOKEN ANTHROPIC_API_KEY CLAUDE_CONFIG_DIR
exec sandbox-exec -p "$P" "$@"
