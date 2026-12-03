#!/usr/bin/env bash
# build_irmp.sh — build libirmp.so, the native IRMP library the ir_irmp protocol decoder needs
# (ATK-Logic's decoder folder has the decoder but not the library). Source: the irmp/ folder of
# libsigrokdecode (GPL-2.0+). Needs gcc, git and the Python headers of the Python that runs
# the tools; glib is NOT needed (a tiny pthread stand-in for the two glib calls is generated).
#
#   tools/irmp/build_irmp.sh [libsigrokdecode checkout]      → lib/libirmp.so
#
# atk.sigrok loads lib/libirmp.so (or $ATK_LIBIRMP) before running ir_irmp.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${ATK_LIBIRMP:-$ROOT/lib/libirmp.so}"
PY="${PYTHON:-$ROOT/myenv/bin/python3}"; [ -x "$PY" ] || PY=python3
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

SRC="${1:-}"
if [ -z "$SRC" ]; then
    git clone -q --depth 1 https://github.com/sigrokproject/libsigrokdecode.git "$WORK/libsigrokdecode"
    SRC="$WORK/libsigrokdecode"
fi
[ -f "$SRC/irmp/irmp-main-sharedlib.c" ] || { echo "no irmp/ sources in $SRC" >&2; exit 1; }

mkdir -p "$WORK/include"
cat > "$WORK/include/glib.h" <<'H'
/* the glib calls irmp-main-sharedlib.c uses, on pthreads */
#pragma once
#include <pthread.h>
#include <stdlib.h>
typedef pthread_mutex_t GMutex;
static inline void g_mutex_init(GMutex *m) { pthread_mutex_init(m, NULL); }
static inline void g_mutex_lock(GMutex *m) { pthread_mutex_lock(m); }
static inline int g_mutex_trylock(GMutex *m) { return pthread_mutex_trylock(m) == 0; }
static inline void g_mutex_unlock(GMutex *m) { pthread_mutex_unlock(m); }
static inline void *g_malloc0(size_t n) { return calloc(1, n); }
static inline void g_free(void *p) { free(p); }
H

PYINC="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')"
mkdir -p "$(dirname "$OUT")"
gcc -shared -fPIC -O2 -I"$WORK/include" -I"$PYINC" -I"$SRC/irmp" -Wl,-soname,libirmp.so \
    -o "$OUT" "$SRC/irmp/irmp-main-sharedlib.c" -lpthread
echo "built $OUT ($(nm -D "$OUT" | grep -c ' T irmp_') irmp_* functions)"
