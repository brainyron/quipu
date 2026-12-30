#!/bin/bash
# The test keeps each palace in its own home folder, never in the real one.
[ -n "${MP_HOME:-}" ] || { echo "MP_HOME missing" >&2; exit 1; }
export HOME="$MP_HOME"; unset XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME
exec $HOME/.cache/qb/dl/mpal/venv/bin/mempalace "$@"
