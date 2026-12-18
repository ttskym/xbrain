#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained, relocatable macOS arm64 runtime directory:
#   runtime/python/   (python-build-standalone 3.12 + xbrain + wheels)
#   runtime/postgres/ (PostgreSQL 16 + pgvector + relocatable dylibs)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$PKG_DIR/../.." && pwd)"
OUT_DIR="${1:-$PKG_DIR/dist/runtime}"

PYTHON_STANDALONE_TAG="${PYTHON_STANDALONE_TAG:-20241206}"
PYTHON_VERSION_SHORT="${PYTHON_VERSION_SHORT:-3.12.8}"
PYTHON_ARCHIVE="cpython-${PYTHON_VERSION_SHORT}+${PYTHON_STANDALONE_TAG}-aarch64-apple-darwin-install_only_stripped.tar.gz"
PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_STANDALONE_TAG}/${PYTHON_ARCHIVE}"

PG_PREFIX="${XBRAIN_PG_PREFIX:-}"
PGVECTOR_PREFIX=""
if command -v brew >/dev/null 2>&1; then
  PGVECTOR_PREFIX="$(brew --prefix pgvector 2>/dev/null || true)"
fi

VECTOR_SO=""
if [[ -n "$PG_PREFIX" ]]; then
  VECTOR_SO="$(find -L "$PG_PREFIX" ${PGVECTOR_PREFIX:+"$PGVECTOR_PREFIX"} \( -name "vector.dylib" -o -name "vector.so" \) 2>/dev/null | head -n 1 || true)"
elif [[ -n "$PGVECTOR_PREFIX" && -d "$PGVECTOR_PREFIX" ]]; then
  # Pick the PostgreSQL formula that Homebrew's pgvector bottle was actually built against
  VECTOR_SO="$(find -L "$PGVECTOR_PREFIX" \( -name "vector.dylib" -o -name "vector.so" \) 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -n "$VECTOR_SO" && -z "$PG_PREFIX" ]]; then
    PG_FORMULA="$(basename "$(dirname "$VECTOR_SO")")"
    if command -v brew >/dev/null 2>&1; then
      PG_PREFIX="$(brew --prefix "$PG_FORMULA" 2>/dev/null || true)"
    fi
  fi
fi

if [[ -z "$PG_PREFIX" ]] && command -v brew >/dev/null 2>&1; then
  for pg_cand in postgresql@19 postgresql@18 postgresql@17 postgresql@16 postgresql; do
    CAND_PREFIX="$(brew --prefix "$pg_cand" 2>/dev/null || true)"
    if [[ -n "$CAND_PREFIX" && -x "$CAND_PREFIX/bin/initdb" ]]; then
      PG_PREFIX="$CAND_PREFIX"
      break
    fi
  done
fi

if [[ -z "$PG_PREFIX" || ! -x "$PG_PREFIX/bin/initdb" ]]; then
  echo "Error: PostgreSQL not found. Install via: brew install pgvector" >&2
  exit 1
fi

if [[ -z "$VECTOR_SO" ]]; then
  VECTOR_SO="$(find -L "$PG_PREFIX" /opt/homebrew/lib /opt/homebrew/opt \( -name "vector.dylib" -o -name "vector.so" \) 2>/dev/null | head -n 1 || true)"
fi

if [[ -z "$VECTOR_SO" || ! -f "$VECTOR_SO" ]]; then
  echo "Error: pgvector (vector.dylib/vector.so) not found. Install via: brew install pgvector" >&2
  exit 1
fi
echo "Resolved PG_PREFIX=$PG_PREFIX"
echo "Resolved VECTOR_SO=$VECTOR_SO"

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR/python" "$OUT_DIR/postgres/bin" "$OUT_DIR/postgres/lib" "$OUT_DIR/postgres/share"

echo "==> Bundling relocatable Python ${PYTHON_VERSION_SHORT}..."
TMP_DL="$(mktemp -d)"
SMOKE_SRV_PID=""
cleanup_tmp() {
  if [[ -n "${SMOKE_SRV_PID:-}" ]]; then
    kill "$SMOKE_SRV_PID" >/dev/null 2>&1 || true
    wait "$SMOKE_SRV_PID" >/dev/null 2>&1 || true
  fi
  if [[ -d "${TMP_DL:-}/pgdata_smoke" && -x "${OUT_DIR:-}/postgres/bin/pg_ctl" ]]; then
    "$OUT_DIR/postgres/bin/pg_ctl" -D "$TMP_DL/pgdata_smoke" -m immediate stop >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP_DL"
}
trap cleanup_tmp EXIT
curl -fsSL "$PYTHON_URL" -o "$TMP_DL/python.tar.gz"
tar -xzf "$TMP_DL/python.tar.gz" -C "$OUT_DIR/python" --strip-components=1

PY_BIN="$OUT_DIR/python/bin/python3"
"$PY_BIN" -m pip install --no-cache-dir --upgrade pip >/dev/null
"$PY_BIN" -m pip install --no-cache-dir "$REPO_ROOT"

mkdir -p "$OUT_DIR/python/share/xbrain"
cp -R "$REPO_ROOT/sql" "$OUT_DIR/python/share/xbrain/sql"
cp "$REPO_ROOT/models.yaml" "$OUT_DIR/python/share/xbrain/models.yaml"
cp "$REPO_ROOT/policy.yaml" "$OUT_DIR/python/share/xbrain/policy.yaml"

# Trim test/cache bloat from Python runtime
find "$OUT_DIR/python" -type d -name "__pycache__" -prune -exec rm -rf {} + || true
find "$OUT_DIR/python" -type d -name "tests" -prune -exec rm -rf {} + || true

echo "==> Bundling PostgreSQL + pgvector from $PG_PREFIX..."
PG_REAL_PREFIX="$(cd "$PG_PREFIX" && pwd -P)"
PG_CELLAR_VER="$(basename "$PG_REAL_PREFIX")"
PG_CELLAR_FORMULA="$(basename "$(dirname "$PG_REAL_PREFIX")")"
PG_CELLAR_DIR="$OUT_DIR/postgres/Cellar/$PG_CELLAR_FORMULA/$PG_CELLAR_VER"
mkdir -p "$PG_CELLAR_DIR/bin"
ln -sfn "../../../lib" "$PG_CELLAR_DIR/lib"

for bin_name in initdb postgres pg_ctl pg_isready psql pg_dump createdb; do
  cp "$PG_PREFIX/bin/$bin_name" "$PG_CELLAR_DIR/bin/$bin_name"
  chmod +x "$PG_CELLAR_DIR/bin/$bin_name"
  ln -sfn "../Cellar/$PG_CELLAR_FORMULA/$PG_CELLAR_VER/bin/$bin_name" "$OUT_DIR/postgres/bin/$bin_name"
done

PG_LIB_SUB="$(find -L "$PG_PREFIX/lib" -maxdepth 1 -type d -name "postgresql*" 2>/dev/null | head -n 1 || true)"
PG_LIB_DIRNAME="$PG_CELLAR_FORMULA"
if [[ -n "$PG_LIB_SUB" ]]; then
  cp -R "$PG_LIB_SUB" "$OUT_DIR/postgres/lib/$PG_LIB_DIRNAME"
  rm -rf "$OUT_DIR/postgres/lib/$PG_LIB_DIRNAME/pgxs"
fi
mkdir -p "$OUT_DIR/postgres/lib/$PG_LIB_DIRNAME"
cp -f "$VECTOR_SO" "$OUT_DIR/postgres/lib/$PG_LIB_DIRNAME/$(basename "$VECTOR_SO")"

PG_SHARE_SUB="$(find -L "$PG_PREFIX/share" -maxdepth 1 -type d -name "postgresql*" 2>/dev/null | head -n 1 || true)"
PG_SHARE_DIRNAME="$PG_CELLAR_FORMULA"
if [[ -n "$PG_SHARE_SUB" ]]; then
  cp -R "$PG_SHARE_SUB" "$OUT_DIR/postgres/share/$PG_SHARE_DIRNAME"
fi
VECTOR_CONTROL=""
if [[ -n "${PG_FORMULA:-}" && -n "$PGVECTOR_PREFIX" ]]; then
  VECTOR_CONTROL="$(find -L "$PGVECTOR_PREFIX" -path "*${PG_FORMULA}*" -name "vector.control" 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$VECTOR_CONTROL" ]]; then
  VECTOR_CONTROL="$(find -L ${PGVECTOR_PREFIX:+"$PGVECTOR_PREFIX"} "$PG_PREFIX" -name "vector.control" 2>/dev/null | head -n 1 || true)"
fi
if [[ -n "$VECTOR_CONTROL" ]]; then
  mkdir -p "$OUT_DIR/postgres/share/$PG_SHARE_DIRNAME/extension"
  cp -f "$(dirname "$VECTOR_CONTROL")/"vector* "$OUT_DIR/postgres/share/$PG_SHARE_DIRNAME/extension/"
fi

# Relocate non-system dylibs (including transitive @loader_path deps) into runtime/postgres/lib
relocate_macho() {
  local target="$1"
  local rel_prefix="$2"
  local src_dir="${3:-}"
  local target_base
  target_base="$(basename "$target")"
  otool -L "$target" | awk 'NR>1 {print $1}' | while read -r dep; do
    local dep_src=""
    case "$dep" in
      /System/*|/usr/lib/*) continue ;;
      @loader_path/*)
        local rel="${dep#@loader_path/}"
        if [[ -n "$src_dir" && -f "$src_dir/$rel" ]]; then
          dep_src="$src_dir/$rel"
        else
          continue
        fi
        ;;
      @*) continue ;;
      *) dep_src="$dep" ;;
    esac
    if [[ ! -f "$dep_src" ]]; then continue; fi
    local base
    base="$(basename "$dep_src")"
    if [[ "$base" == "$target_base" ]]; then
      chmod u+w "$target"
      install_name_tool -id "@loader_path/${base}" "$target" 2>/dev/null || true
      continue
    fi
    if [[ ! -f "$OUT_DIR/postgres/lib/$base" ]]; then
      cp -f "$dep_src" "$OUT_DIR/postgres/lib/$base"
      chmod u+w "$OUT_DIR/postgres/lib/$base"
      install_name_tool -id "@loader_path/${base}" "$OUT_DIR/postgres/lib/$base" 2>/dev/null || true
      relocate_macho "$OUT_DIR/postgres/lib/$base" "@loader_path" "$(dirname "$dep_src")"
    fi
    chmod u+w "$target"
    install_name_tool -change "$dep" "${rel_prefix}/${base}" "$target" 2>/dev/null || true
  done
}

for b in "$PG_CELLAR_DIR/bin/"*; do
  relocate_macho "$b" "@loader_path/../lib" "$PG_PREFIX/bin"
done
for s in "$OUT_DIR/postgres/lib/$PG_LIB_DIRNAME/"*.so "$OUT_DIR/postgres/lib/$PG_LIB_DIRNAME/"*.dylib; do
  [[ -f "$s" ]] || continue
  relocate_macho "$s" "@loader_path/.." "${PG_LIB_SUB:-$PG_PREFIX/lib}"
done

echo "==> Ad-hoc signing bundled runtime Mach-O files..."
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q "Mach-O"; then
    chmod u+w "$f" 2>/dev/null || true
    codesign --force --sign - "$f"
  fi
done < <(find "$OUT_DIR" -type f -print0)

echo "==> Verifying PostgreSQL runtime signatures & dylib completeness..."
codesign -vv "$OUT_DIR/postgres/bin/initdb"
for dylib in "$OUT_DIR/postgres/lib/"*.dylib; do
  [[ -f "$dylib" ]] || continue
  codesign -vv "$dylib"
done

python3 - "$OUT_DIR/postgres" <<'PYEOF'
import pathlib, subprocess, sys
root = pathlib.Path(sys.argv[1])
missing = []
for p in sorted(root.rglob("*")):
    if not p.is_file():
        continue
    ftype = subprocess.run(["file", "-b", str(p)], capture_output=True, text=True).stdout
    if "Mach-O" not in ftype:
        continue
    ot = subprocess.run(["otool", "-L", str(p)], capture_output=True, text=True).stdout
    for line in ot.splitlines()[1:]:
        dep = line.strip().split(" ")[0]
        if dep.startswith("/System/") or dep.startswith("/usr/lib/"):
            continue
        if dep.startswith("@loader_path/"):
            resolved = (p.parent / dep[len("@loader_path/"):]).resolve()
            if not resolved.exists():
                missing.append((str(p.relative_to(root)), dep))
        else:
            missing.append((str(p.relative_to(root)), dep))
if missing:
    for item in missing:
        print("MISSING/UNRELOCATED:", item, file=sys.stderr)
    sys.exit(1)
print("Dylib completeness audit passed: 0 missing/unrelocated dependencies.")
PYEOF

echo "==> Smoke-testing bundled initdb, postgres, pgvector & xbrain.server..."
TZ=Asia/Shanghai "$OUT_DIR/postgres/bin/initdb" \
  -D "$TMP_DL/pgdata_smoke" \
  -U xbrain \
  --encoding=UTF8 \
  --auth=trust \
  --no-sync >/dev/null

TZ=Asia/Shanghai "$OUT_DIR/postgres/bin/pg_ctl" \
  -D "$TMP_DL/pgdata_smoke" \
  -l "$TMP_DL/pg.log" \
  -o "-h 127.0.0.1 -p 15499 -k '$TMP_DL'" \
  -w start

"$OUT_DIR/postgres/bin/psql" -h 127.0.0.1 -p 15499 -U xbrain -d postgres -c "CREATE DATABASE xbrain;" >/dev/null
"$OUT_DIR/postgres/bin/psql" -h 127.0.0.1 -p 15499 -U xbrain -d xbrain -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS pgcrypto;" >/dev/null

mkdir -p "$TMP_DL/xbrain_home/data"
env -u PYTHONPATH -u PYTHONHOME -u VIRTUAL_ENV -u CONDA_PREFIX \
  XBRAIN_HOME="$TMP_DL/xbrain_home" \
  DATABASE_URL="postgresql://xbrain@127.0.0.1:15499/xbrain" \
  SERVER_HOST="127.0.0.1" \
  SERVER_PORT="18799" \
  LOCAL_DATA_DIR="$TMP_DL/xbrain_home/data" \
  "$OUT_DIR/python/bin/python3" -m xbrain.server >"$TMP_DL/server.log" 2>&1 &
SMOKE_SRV_PID=$!

READY=0
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:18799/health" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 0.5
done

if [[ "$READY" -ne 1 ]]; then
  echo "Smoke test failed: xbrain.server did not become healthy" >&2
  echo "--- pg.log ---" >&2
  cat "$TMP_DL/pg.log" >&2 || true
  echo "--- server.log ---" >&2
  cat "$TMP_DL/server.log" >&2 || true
  exit 1
fi

curl -fsS "http://127.0.0.1:18799/health" >/dev/null
curl -fsS "http://127.0.0.1:18799/api/v1/admin/overview" >/dev/null
curl -fsS "http://127.0.0.1:18799/api/v1/admin/config/llm" >/dev/null
echo "End-to-end smoke test passed: postgres + pgvector + xbrain.server healthy."

kill "$SMOKE_SRV_PID" >/dev/null 2>&1 || true
wait "$SMOKE_SRV_PID" >/dev/null 2>&1 || true
SMOKE_SRV_PID=""
"$OUT_DIR/postgres/bin/pg_ctl" -D "$TMP_DL/pgdata_smoke" -m fast stop >/dev/null

echo "Bundled runtime ready at: $OUT_DIR"
