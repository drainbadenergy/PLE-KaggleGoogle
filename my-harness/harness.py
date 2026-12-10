# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Resilient, deterministically-audited, dual-verified Pi harness for PLE (V8.2).

Upgrades over V8/V8.1:
1. Prioritized, crash-safe `RECON_SCRIPT`: emits runtime package/CLI manifest,
   active-vs-superseded file separation, `.json`/`.csv`/`.xlsx` template schemas,
   DXF entity summaries, rendered PDF PNGs, and 2x2 high-res drawing tiles
   BEFORE full path dumps (writing all paths to `/tmp/recon/files.txt`) so long
   projects never truncate schemas or tiles under `out[:12000]`.
2. Strengthened `AUDIT_SCRIPT` (shared helpers across `.xlsx`/`.csv`/`.json`/`.dxf`/`.docx`):
   fixes zipped `.xlsx` template lookup (`label.split(":", 1)[-1]`), compares
   template row counts, catches <6-row stub repeats & synthetic arithmetic ramps,
   validates `.json` `<...>`/`null`/`"LRFD or ASD"`, rejects <200B/<3-entity stub
   DXFs, catches vague prose in `constraint_register` `value` columns, validates
   standalone `/files/` deliverables, and fails loud if `/tmp/.ple_audit.py` exits != 0.
3. Token & stability tuning: blocks binary reads in `task-tools.ts`, sets Pi internal
   `maxRetries: 0` (letting `run_pi_pass` own `retryDelay` backoff), raises
   `flash-lite`/`gemma` compaction thresholds to protect prefix caching, protects
   long rubric `final_message` memos from short repair overwrites, and bounds
   the read-only `run_independent_verifier` to a single verification script pass.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
from typing import Any

import taskbridge

HERE = pathlib.Path(__file__).resolve().parent
PI = shutil.which("pi") or str(HERE / "node_modules" / ".bin" / "pi")
STOP_BEFORE_SEC = 90
CATALOG_TIMEOUT_SEC = 30
MAX_CONSECUTIVE_ERRORS = 10
MAX_TOTAL_RESUMES = 80
MAX_AUDIT_FIXES = 3
MAX_INDEP_FIXES = 1
RETRY_DELAYS_SEC = (15, 30, 45, 65, 90, 120)
VERIFY_PASS = os.environ.get("PLE_VERIFY_PASS", "1") != "0"
INDEP_VERIFY = os.environ.get("PLE_INDEP_VERIFY", "0") == "1"

TRANSIENT_ERR_RE = re.compile(
    r"429|500|502|503|504|unavailable|overloaded|high demand|fetch failed"
    r"|econnreset|etimedout|socket|rate.?limit|temporarily|incomplete json",
    re.I,
)
RETRY_DELAY_RE = re.compile(
    r"(?:retryDelay[\"':\s]+|Please retry in\s+)([0-9]+(?:\.[0-9]+)?)s",
    re.I,
)

# Request features the Google Cloud route for Claude refuses. pi leaves them
# out, and the Anthropic API works without them too.
COMPAT = {
    "supportsStrictTools": False,
    "supportsMidConvoEffort": False,
    "supportsMidConvoSystemMessages": False,
    "supportsMidConvoToolChanges": False,
}

RECON_SCRIPT = r"""
import importlib.util, os, re, shutil

print("CWD:", os.getcwd())
PY_PKGS = [
    ("numpy", "numpy"), ("scipy", "scipy"), ("pandas", "pandas"),
    ("openpyxl", "openpyxl"), ("python-docx", "docx"), ("pymupdf", "pymupdf"),
    ("pypdf", "pypdf"), ("ezdxf", "ezdxf"), ("ifcopenshell", "ifcopenshell"),
    ("PIL", "PIL"), ("pyyaml", "yaml"), ("reportlab", "reportlab"),
    ("shapely", "shapely"), ("sympy", "sympy"),
]
avail = [n for n, m in PY_PKGS if importlib.util.find_spec(m) is not None]
missing = [n for n, m in PY_PKGS if importlib.util.find_spec(m) is None]
bins = [
    b for b in (
        "gcc", "g++", "node", "octave", "fds", "freecad", "freecadcmd",
        "gmsh", "ccx", "omc", "soffice", "pdftotext", "libreoffice",
        "tesseract", "strings",
    ) if shutil.which(b)
]
print("PYTHON_OK:", ", ".join(avail) or "stdlib only")
print("PYTHON_MISSING (do NOT import/pip install — NO INTERNET):", ", ".join(missing))
if bins:
    print("CLI_OK:", ", ".join(bins))
try:
    mem_kb = next(int(l.split()[1]) for l in open("/proc/meminfo") if l.startswith("MemAvailable:"))
    st = os.statvfs("/tmp")
    tmp_mb = (st.f_bavail * st.f_frsize) >> 20
    print(f"SYSTEM_RESOURCES: cpus={os.cpu_count()} mem_avail_mb={mem_kb >> 10} tmp_free_mb={tmp_mb}")
except Exception:
    pass

roots = [p for p in [os.getcwd(), "/app"] if os.path.isdir(p)]
seen = set()
files = []
for r in roots:
    for dp, dns, fns in os.walk(r):
        dns[:] = sorted([d for d in dns if not d.startswith(".") and d != "__pycache__"])
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            if fp in seen:
                continue
            seen.add(fp)
            try:
                sz = os.path.getsize(fp)
            except OSError:
                sz = -1
            files.append((fp, sz))

os.makedirs("/tmp/recon", exist_ok=True)
SUP_RE = re.compile(r"(?:^|[/\\._-])(archive|superseded|cancelled|canceled|obsolete|preliminary|rev[_-]?0|draft)(?:$|[/\\._-])", re.I)
active_files = [(fp, sz) for fp, sz in files if not SUP_RE.search(fp)]
sup_files = [(fp, sz) for fp, sz in files if SUP_RE.search(fp)]
with open("/tmp/recon/files.txt", "w") as f:
    for fp, sz in active_files:
        f.write(f"ACTIVE     {sz:9d}  {fp}\n")
    for fp, sz in sup_files:
        f.write(f"SUPERSEDED {sz:9d}  {fp}\n")

print(f"TOTAL_FILES: {len(files)} (active={len(active_files)}, superseded/archive={len(sup_files)}; full list in /tmp/recon/files.txt)")

for fp, sz in active_files:
    bn = os.path.basename(fp).lower()
    if (bn.startswith("readme") or bn.endswith(".txt") or bn == "task.md") and 0 < sz <= 6144:
        if "/templates/" in fp or "/library/" in fp or bn in ("readme.txt", "readme.md", "task.md"):
            try:
                txt = open(fp, "r", errors="replace").read(1400).strip()
                print(f"\n--- {fp} ---\n{txt}")
            except Exception:
                pass
    elif bn.endswith(".csv") and "/templates/" in fp and 0 < sz <= 16384:
        try:
            lines = open(fp, "r", errors="replace").read().splitlines()[:6]
            print(f"\n--- TEMPLATE CSV: {fp} ---\n" + "\n".join(lines))
        except Exception:
            pass
    elif bn.endswith(".json") and ("/templates/" in fp or "template" in bn) and 0 < sz <= 24576:
        try:
            txt = open(fp, "r", errors="replace").read(1800).strip()
            print(f"\n--- TEMPLATE JSON: {fp} ---\n{txt}")
        except Exception:
            pass

try:
    import openpyxl
    for fp, _ in active_files:
        if fp.endswith(".xlsx") and ("/templates/" in fp or "template" in fp.lower() or "register" in fp.lower()):
            try:
                wb = openpyxl.load_workbook(fp, data_only=False, read_only=True)
                print(f"\n--- TEMPLATE XLSX: {fp} ---")
                for s in wb.sheetnames:
                    ws = wb[s]
                    rows = []
                    for idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if idx < 4:
                            rows.append(list(row[:10]))
                        else:
                            break
                    print(f"  Sheet {s} (max_row={ws.max_row}, max_col={ws.max_column}): {rows}")
                wb.close()
            except Exception:
                pass
except Exception:
    pass

try:
    import ezdxf
    for fp, _ in active_files:
        if fp.endswith(".dxf"):
            try:
                doc = ezdxf.readfile(fp)
                layers = [l.dxf.name for l in doc.layers]
                ents = len(doc.modelspace())
                print(f"\n--- DXF: {fp} --- entities={ents} layers={layers[:25]}")
            except Exception:
                pass
except Exception:
    pass

try:
    import pymupdf
    draw_dir = "/tmp/recon/drawings"
    os.makedirs(draw_dir, exist_ok=True)
    rendered = []
    PDF_DRAW_RE = re.compile(r"(?:^|[/_-])(drawing|plan|sheet|survey|site|[aecms]-?\d{2,3})", re.I)
    for fp, sz in active_files:
        low = fp.lower()
        if low.endswith(".pdf") and 0 < sz <= 40_000_000 and PDF_DRAW_RE.search(os.path.basename(low) + " " + os.path.dirname(low)):
            try:
                doc = pymupdf.open(fp)
                for pg in range(min(2, len(doc))):
                    if len(rendered) >= 4:
                        break
                    out_png = os.path.join(draw_dir, f"{os.path.basename(fp)}_p{pg+1}.png")
                    doc[pg].get_pixmap(dpi=130).save(out_png)
                    rendered.append(out_png)
                doc.close()
            except Exception:
                pass
        if len(rendered) >= 4:
            break
    if rendered:
        print("\n--- PRE-RENDERED DRAWING PNGS (inspect selectively via `read`) ---")
        for rp in rendered:
            print(" ", rp)
except Exception:
    pass

try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    tile_dir = "/tmp/recon/tiles"
    os.makedirs(tile_dir, exist_ok=True)
    tiled = []
    PNG_DRAW_RE = re.compile(r"(?:^|[/_-])(legend|symbol|drawing|plan|e-\d{3}|a-1\d|m-\d|s-\d|c-\d|p-\d)", re.I)
    def png_prio(fp):
        b = os.path.basename(fp).lower()
        if "legend" in b or "symbol" in b:
            return (0, b)
        if re.match(r"^[empscf]-\d", b):
            return (1, b)
        return (2, b)
    sheet_pngs = sorted(
        [
            fp for fp, sz in active_files
            if fp.lower().endswith(".png") and 100_000 <= sz <= 25_000_000
            and PNG_DRAW_RE.search(os.path.basename(fp))
        ],
        key=png_prio,
    )
    for fp in sheet_pngs[:3]:
        try:
            with Image.open(fp) as im:
                w, h = im.size
                if max(w, h) >= 2200:
                    stem = os.path.splitext(os.path.basename(fp))[0][:28]
                    mx, my = w // 2, h // 2
                    pad_x, pad_y = int(w * 0.04), int(h * 0.04)
                    boxes = [
                        ("TL", (0, 0, min(w, mx + pad_x), min(h, my + pad_y))),
                        ("TR", (max(0, mx - pad_x), 0, w, min(h, my + pad_y))),
                        ("BL", (0, max(0, my - pad_y), min(w, mx + pad_x), h)),
                        ("BR", (max(0, mx - pad_x), max(0, my - pad_y), w, h)),
                    ]
                    for tag, box in boxes:
                        if len(tiled) >= 12:
                            break
                        out_tile = os.path.join(tile_dir, f"{stem}_{tag}.png")
                        im.crop(box).save(out_tile)
                        tiled.append((out_tile, w, h))
        except Exception:
            pass
        if len(tiled) >= 12:
            break
    if tiled:
        print("\n--- HIGH-RES DRAWING TILES (inspect via `read` for small symbols/tags) ---")
        for tp, w, h in tiled:
            print(f"  {tp} (from {w}x{h})")
except Exception:
    pass

try:
    digest_parts = []
    digest_bytes = 0
    DIGEST_CAP = 120000
    SKIP_DIRS = ("library/", "standards/", "climate/", "reference_codes/", "references/")
    DOC_EXTS = {".md", ".txt", ".csv", ".json", ".docx", ".xlsx", ".xlsm", ".pdf"}
    for fp, sz in active_files:
        if digest_bytes >= DIGEST_CAP:
            break
        low = fp.lower()
        if any(sd in low for sd in SKIP_DIRS):
            continue
        ext = os.path.splitext(low)[1]
        if ext not in DOC_EXTS:
            continue
        if ext == ".pdf" and sz > 3_000_000:
            continue
        txt = ""
        try:
            if ext in (".md", ".txt", ".csv", ".json"):
                with open(fp, "r", errors="replace") as fh:
                    txt = fh.read(3500)
            elif ext == ".docx":
                import docx as _dx
                doc = _dx.Document(fp)
                chunks = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
                for tbl in doc.tables[:8]:
                    for row in tbl.rows[:30]:
                        cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
                        if cells:
                            chunks.append(" | ".join(cells))
                txt = "\n".join(chunks)
            elif ext in (".xlsx", ".xlsm"):
                import openpyxl as _ox
                wb = _ox.load_workbook(fp, data_only=True, read_only=True)
                chunks = []
                for sname in wb.sheetnames[:12]:
                    ws = wb[sname]
                    chunks.append(f"[Sheet: {sname}]")
                    rc = 0
                    for row in ws.iter_rows(values_only=True):
                        vals = [str(v).strip() for v in row if v is not None and str(v).strip() != ""]
                        if vals:
                            chunks.append(" | ".join(vals[:18]))
                            rc += 1
                            if rc >= 35:
                                break
                wb.close()
                txt = "\n".join(chunks)
            elif ext == ".pdf":
                try:
                    import pypdf as _pp
                    rd = _pp.PdfReader(fp)
                    txt = "\n".join((pg.extract_text() or "").strip() for pg in rd.pages[:12])
                except Exception:
                    import fitz as _fz
                    doc = _fz.open(fp)
                    txt = "\n".join(doc[i].get_text().strip() for i in range(min(12, len(doc))))
        except Exception:
            continue
        txt = txt.strip()
        if not txt:
            continue
        snippet = txt[:3000]
        if len(txt) > 3000:
            snippet += "\n... [truncated]"
        block = f"=== FILE: {fp} ({sz} bytes) ===\n{snippet}\n\n"
        b_len = len(block.encode("utf-8", errors="replace"))
        if digest_bytes + b_len > DIGEST_CAP:
            rem = DIGEST_CAP - digest_bytes
            if rem > 300:
                digest_parts.append(block[:rem])
                digest_bytes += rem
            break
        digest_parts.append(block)
        digest_bytes += b_len
    if digest_parts:
        digest_path = os.path.join(RECON_DIR, "digest.txt")
        with open(digest_path, "w", encoding="utf-8") as dfh:
            dfh.write("".join(digest_parts))
        d_lines = sum(p.count("\n") for p in digest_parts)
        print(f"\n--- PRE-EXTRACTED PROJECT DIGEST ({d_lines} lines, {digest_bytes} bytes in {digest_path}) ---")
        print("  Read /tmp/recon/digest.txt via `read` (offset/limit) FIRST before writing one-file-at-a-time extraction scripts!")
except Exception:
    pass

print("\n--- ACTIVE FILES (up to 65) ---")
for fp, sz in active_files[:65]:
    print(f"  {sz:9d}  {fp}")
if len(active_files) > 65:
    print(f"  ... ({len(active_files) - 65} more active files in /tmp/recon/files.txt)")
if sup_files:
    print("\n--- SUPERSEDED / ARCHIVE / CANCELLED FILES (check latest rev before using) ---")
    for fp, sz in sup_files[:20]:
        print(f"  {sz:9d}  {fp}")
    if len(sup_files) > 20:
        print(f"  ... ({len(sup_files) - 20} more in /tmp/recon/files.txt)")
""".strip()

AUDIT_SCRIPT = r"""
import csv, glob, io, json, os, py_compile, sys, zipfile

EXPECTS_ZIP = "--expects-zip" in sys.argv
issues = []
templates = {}
for r in ["/filesystem", "/app"]:
    if not os.path.isdir(r):
        continue
    for dp, dns, fns in os.walk(r):
        dns[:] = [d for d in dns if not d.startswith(".") and d != "__pycache__"]
        for fn in fns:
            if ("/templates" in dp or "\\templates" in dp) and fn.endswith(".xlsx"):
                templates[fn.lower()] = os.path.join(dp, fn)

MULTI_ROW_SHEET_HINTS = (
    "zone", "pier", "wall", "diaphragm", "chord", "feeder", "circuit",
    "segment", "structure", "pull", "item", "takeoff", "bom", "location",
    "register", "schedule", "flush", "chemistry", "acceptance", "section",
    "offdesign", "alternative", "drift", "convergence", "designpoint",
    "waterbalance", "energy", "lifecyclecost", "designbasis", "calcsummary",
)
SAMPLE_WORDS = {"sample", "placeholder", "todo", "tbd", "dummy", "scenario1", "lrfd or asd", "asd or lrfd"}
VAGUE_REG_VALUES = {
    "as per criteria", "per criteria", "per manual", "per spec", "specified",
    "authorised", "authorized", "not less than criteria", "as per site allocation",
    "proportional", "n/a", "na", "none", "tbd", "todo", "sample", "as required",
}
GRID_OR_ID_HINTS = ("x0", "y0", "x1", "y1", "start", "end", "station", "hour", "temp", "bulb", "freq", "year", "day", "step", "index", "id")

def is_placeholder_str(sval):
    low = sval.strip().lower()
    return low in SAMPLE_WORDS or (sval.strip().startswith("<") and sval.strip().endswith(">"))

def check_register_rows(label, rows):
    if not rows:
        return
    headers = [str(c or "").strip().lower() for c in rows[0]]
    id_col = next((i for i, h in enumerate(headers) if h in ("id", "req_id", "rule_id", "family", "constraint_id")), None)
    doc_col = next((i for i, h in enumerate(headers) if h in ("document", "doc", "source_doc", "basis_doc", "ref_doc")), None)
    val_col = next((i for i, h in enumerate(headers) if h in ("value", "limit", "criteria", "bound", "requirement_value")), None)
    data_rows = rows[1:]
    if len(data_rows) < 4:
        issues.append(f"{label}: constraint register has only {len(data_rows)} row(s); enumerate ALL governing clauses/requirements from source docs")
    bad_placeholders = []
    bad_docs = 0
    vague_vals = 0
    id_vals = []
    for r_idx, row in enumerate(data_rows, start=2):
        for c_idx, val in enumerate(row):
            sval = str(val or "").strip()
            if sval.startswith("<") and sval.endswith(">"):
                bad_placeholders.append(f"R{r_idx}C{c_idx+1}={sval}")
        if id_col is not None and id_col < len(row):
            id_vals.append(str(row[id_col] or "").strip())
        if doc_col is not None and doc_col < len(row):
            dval = str(row[doc_col] or "").strip().lower()
            if not dval or dval in ("n/a", "na", "none", "tbd", "todo", "sample"):
                bad_docs += 1
        if val_col is not None and val_col < len(row):
            vval = str(row[val_col] or "").strip().lower()
            if not vval or vval in VAGUE_REG_VALUES:
                vague_vals += 1
    if len(data_rows) >= 4 and len(id_vals) >= 4:
        non_empty_ids = [v for v in id_vals if v]
        if non_empty_ids and (len(set(non_empty_ids)) == 1 or all(v.isdigit() for v in non_empty_ids)):
            issues.append(f"{label}: register ID/family column uses generic/bare numbers ({non_empty_ids[:4]}); preserve exact source requirement/family IDs (e.g. R01..Rxx, E-01..E-xx)")
    if bad_placeholders:
        issues.append(f"{label}: unreplaced template placeholder rows left in register: {bad_placeholders[:4]}")
    if bad_docs > max(1, len(data_rows) // 2):
        issues.append(f"{label}: {bad_docs}/{len(data_rows)} register rows lack valid source document citations")
    if data_rows and vague_vals > max(1, len(data_rows) // 3):
        issues.append(f"{label}: {vague_vals}/{len(data_rows)} register rows use vague filler ('As per criteria'/'Per spec'/empty) in value column instead of exact numerical/clause criteria")

SPEC_CONST_HINTS = ("fc_psi", "fy_ksi", "wcm", "depth", "cover", "margin", "voltage", "spare_pct", "unit_price", "factor", "ratio", "limit", "grade")
RESULT_VAR_HINTS = ("qty", "quantity", "count", "flow", "velocity", "reynold", "load", "force", "shear", "moment", "drift", "deflect", "settle", "cost", "extended_price", "drop", "ampacity", "volume", "head_ft", "packages", "surcharge")

def check_stub_numeric_cols(label, headers, data_n, col_nums, tier):
    if data_n < 3 or not col_nums:
        return
    const_cols = []
    suspicious_const = []
    ramp_cols = []
    total_num_cols = 0
    for c_idx, vals in col_nums.items():
        if len(vals) < 4:
            continue
        total_num_cols += 1
        hdr = str(headers[c_idx] if c_idx < len(headers) else f"C{c_idx+1}").strip()
        hlow = hdr.lower()
        if any(k in hlow for k in SPEC_CONST_HINTS):
            continue
        min_const = max(4, data_n // 2) if tier >= 1 else max(6, data_n // 2)
        if len(vals) >= min_const and len(set(vals)) == 1 and vals[0] != 0.0:
            item = f"{hdr}={vals[0]}"
            const_cols.append(item)
            if any(k in hlow for k in RESULT_VAR_HINTS):
                suspicious_const.append(item)
        elif len(vals) >= 6 and not any(k in hlow for k in GRID_OR_ID_HINTS):
            diffs = [round(b - a, 5) for a, b in zip(vals, vals[1:])]
            if len(set(diffs)) == 1 and diffs[0] != 0.0:
                ramp_cols.append(f"{hdr}(+{diffs[0]})")
    if tier >= 2 and suspicious_const:
        issues.append(f"{label}: uniform/constant stub numeric columns across {data_n} rows ({suspicious_const[:5]}); extract real values from docs/drawings")
    elif len(suspicious_const) >= 2:
        issues.append(f"{label}: uniform/constant computed result columns across {data_n} rows ({suspicious_const[:5]}); compute per-item engineering values")
    elif total_num_cols >= 3 and len(const_cols) >= max(3, (total_num_cols + 1) // 2):
        issues.append(f"{label}: majority of numeric columns ({len(const_cols)}/{total_num_cols}) are constant stubs ({const_cols[:5]}); extract real values")
    if len(ramp_cols) >= 3:
        issues.append(f"{label}: synthetic arithmetic-progression stub columns detected ({ramp_cols[:5]}); compute real values from source data")

def check_xlsx_bytes(label, raw):
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    except Exception as e:
        issues.append(f"{label}: failed to open xlsx ({e})")
        return

    inner = label.split(":", 1)[-1] if ":" in label else label
    base = os.path.basename(inner).lower()
    tmpl_path = templates.get(base) or templates.get(base.replace(".xlsx", "_template.xlsx"))
    if not tmpl_path and templates:
        best_overlap, best_path = 0, None
        for _, tp in templates.items():
            try:
                twb = openpyxl.load_workbook(tp, data_only=False, read_only=True)
                overlap = len(set(twb.sheetnames) & set(wb.sheetnames))
                twb.close()
                if overlap > best_overlap:
                    best_overlap, best_path = overlap, tp
            except Exception:
                pass
        if best_overlap >= 2 or len(templates) == 1:
            tmpl_path = best_path

    tmpl_rows = {}
    if tmpl_path:
        try:
            twb = openpyxl.load_workbook(tmpl_path, data_only=False, read_only=True)
            missing_sheets = [s for s in twb.sheetnames if s not in wb.sheetnames]
            if missing_sheets:
                issues.append(f"{label}: missing template sheets {missing_sheets}")
            for s in twb.sheetnames:
                if s in wb.sheetnames:
                    tws = twb[s]
                    tcols = tws.max_column or 0
                    acols = wb[s].max_column or 0
                    if tcols >= 3 and acols < tcols:
                        issues.append(f"{label}[{s}]: only {acols} cols vs template {tcols} cols")
                    t_nonempty = sum(1 for r_idx, row in enumerate(tws.iter_rows(values_only=True), 1) if r_idx > 1 and any(v is not None and str(v).strip() != "" for v in row))
                    tmpl_rows[s] = t_nonempty
            twb.close()
        except Exception:
            pass

    empty_sheets = []
    tiny_sheets = []
    sample_hits = []
    for s in wb.sheetnames:
        ws = wb[s]
        rows_list = []
        data_rows = 0
        col_nums = {}
        headers = []
        for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if r_idx == 1:
                headers = [str(c or "").strip() for c in row]
            if any(v is not None and str(v).strip() != "" for v in row):
                rows_list.append(list(row))
            if r_idx == 1:
                continue
            if any(v is not None and str(v).strip() != "" for v in row):
                data_rows += 1
                for c_idx, v in enumerate(row):
                    sval = str(v).strip() if isinstance(v, str) else ""
                    if sval and is_placeholder_str(sval):
                        sample_hits.append(f"{s}!R{r_idx}C{c_idx+1}={sval}")
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        col_nums.setdefault(c_idx, []).append(round(float(v), 6))
        if "register" in s.lower() or ("register" in base and len(wb.sheetnames) == 1):
            check_register_rows(f"{label}[{s}]", rows_list)
        t_cnt = tmpl_rows.get(s, 0)
        if data_rows == 0:
            empty_sheets.append(s)
        elif t_cnt >= 4 and data_rows < max(2, t_cnt // 2):
            tiny_sheets.append(f"{s}({data_rows}<template:{t_cnt})")
        elif data_rows == 1 and any(h in s.lower() for h in MULTI_ROW_SHEET_HINTS):
            tiny_sheets.append(s)
        else:
            tier = 2 if any(k in s.lower() for k in ("drift", "takeoff", "bom")) else (1 if any(k in s.lower() for k in ("schedule", "flush", "tier", "pier", "zone")) else 0)
            check_stub_numeric_cols(f"{label}[{s}]", headers, data_rows, col_nums, tier)
    if empty_sheets:
        issues.append(f"{label}: header-only/empty sheets with 0 data rows: {empty_sheets}")
    if tiny_sheets:
        issues.append(f"{label}: truncated/1-row schedule sheet(s) {tiny_sheets}")
    if sample_hits:
        issues.append(f"{label}: placeholder/sample cell values detected: {sample_hits[:5]}")

def check_csv_bytes(label, raw):
    text = raw.decode("utf-8", errors="replace")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if len(rows) <= 1:
        issues.append(f"{label}: CSV has <= 1 non-empty line (no data rows)")
        return
    base = os.path.basename(label.split(":", 1)[-1]).lower()
    if "register" in base:
        check_register_rows(label, rows)
    elif len(rows) <= 3 and any(h in base for h in MULTI_ROW_SHEET_HINTS):
        issues.append(f"{label}: CSV has only {len(rows)-1} data rows; enumerate ALL items from project docs")
    headers = [c.strip() for c in rows[0]]
    col_nums = {}
    sample_hits = []
    for r_idx, row in enumerate(rows[1:], start=2):
        for c_idx, val in enumerate(row):
            sval = str(val).strip()
            if sval and is_placeholder_str(sval):
                sample_hits.append(f"R{r_idx}C{c_idx+1}={sval}")
            try:
                if sval and not sval.endswith("%"):
                    col_nums.setdefault(c_idx, []).append(round(float(sval), 6))
            except ValueError:
                pass
    if sample_hits:
        issues.append(f"{label}: placeholder/sample CSV cell values: {sample_hits[:5]}")
    tier = 2 if any(k in base for k in ("takeoff", "bom", "locations", "drift")) else (1 if any(k in base for k in ("schedule", "flush", "occupancy")) else 0)
    check_stub_numeric_cols(label, headers, len(rows) - 1, col_nums, tier)

def check_json_obj(obj):
    placeholders, nulls, leaves = [], 0, 0
    def walk(v, p):
        nonlocal nulls, leaves
        if isinstance(v, dict):
            for k, val in v.items():
                walk(val, f"{p}.{k}" if p else str(k))
        elif isinstance(v, list):
            for i, val in enumerate(v[:40]):
                walk(val, f"{p}[{i}]")
        else:
            leaves += 1
            if v is None:
                nulls += 1
            elif isinstance(v, str) and is_placeholder_str(v):
                placeholders.append(f"{p}={v[:50]}")
    walk(obj, "")
    return placeholders, nulls, leaves

def check_other_bytes(label, raw):
    low = label.lower()
    if low.endswith(".json"):
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            if not obj:
                issues.append(f"{label}: empty JSON object/list")
                return
            ph, nulls, leaves = check_json_obj(obj)
            if ph:
                issues.append(f"{label}: unreplaced JSON placeholder/template fields: {ph[:5]}")
            if leaves >= 4 and nulls * 2 >= leaves:
                issues.append(f"{label}: {nulls}/{leaves} JSON leaf fields are null; compute all engineering fields")
        except Exception as e:
            issues.append(f"{label}: invalid JSON ({e})")
    elif low.endswith(".dxf"):
        if len(raw) < 200:
            issues.append(f"{label}: trivial/stub DXF ({len(raw)} bytes); draw full geometry")
            return
        try:
            import ezdxf
        except ImportError:
            return
        try:
            doc = ezdxf.read(io.StringIO(raw.decode("utf-8", errors="replace")))
            ents = len(doc.modelspace())
            if ents < 3:
                issues.append(f"{label}: trivial/stub DXF ({len(raw)} bytes, {ents} entities); draw full geometry")
        except Exception as e:
            issues.append(f"{label}: invalid DXF ({e})")
    elif low.endswith(".docx"):
        try:
            import docx
        except ImportError:
            return
        try:
            d = docx.Document(io.BytesIO(raw))
            txt_len = sum(len(p.text.strip()) for p in d.paragraphs) + sum(
                len(c.text.strip()) for t in d.tables for r in t.rows for c in r.cells
            )
            if len(d.paragraphs) + len(d.tables) == 0 or txt_len < 250:
                issues.append(f"{label}: DOCX is empty or a minimal stub ({txt_len} chars text); populate full engineering content")
        except Exception as e:
            issues.append(f"{label}: invalid DOCX ({e})")
    elif low.endswith(".pdf"):
        try:
            import pymupdf
        except ImportError:
            return
        try:
            doc = pymupdf.open(stream=raw, filetype="pdf")
            txt = "".join(p.get_text() for p in doc)
            if len(doc) == 0 or len(txt.strip()) < 40:
                issues.append(f"{label}: PDF has 0 pages or <40 chars text")
        except Exception as e:
            issues.append(f"{label}: invalid PDF ({e})")

checked_zips = set()
for p in sorted(glob.glob("/filesystem/**/output/*.zip", recursive=True) + glob.glob("/app/**/output/*.zip", recursive=True)):
    checked_zips.add(p)
    try:
        z = zipfile.ZipFile(p)
        names = [n for n in z.namelist() if not n.endswith("/") and os.path.basename(n) != ".keep"]
        if not names:
            issues.append(f"{p}: zip archive has no real deliverable files")
            continue
        if any(n.startswith("output/") for n in names):
            issues.append(f"{p}: files are nested inside 'output/' inside the zip ({names[:4]}); archive files directly at the zip root")
        for n in names:
            raw = z.read(n)
            if len(raw) == 0:
                issues.append(f"{p}:{n}: 0-byte file")
            elif n.endswith(".xlsx"):
                check_xlsx_bytes(f"{p}:{n}", raw)
            elif n.endswith(".csv"):
                check_csv_bytes(f"{p}:{n}", raw)
            else:
                check_other_bytes(f"{p}:{n}", raw)
    except Exception as e:
        issues.append(f"{p}: zip error ({e})")

if EXPECTS_ZIP and not checked_zips:
    issues.append("Required output/submission.zip not found under /filesystem/**/output/ or /app/**/output/")

if os.path.exists("/tmp/.ple_start"):
    mtime_ref = os.path.getmtime("/tmp/.ple_start")
    for root in ("/filesystem", "/app"):
        if not os.path.isdir(root):
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not d.startswith(".") and d != "__pycache__"]
            for fn in fns:
                fp = os.path.join(dp, fn)
                if fp in checked_zips or "/templates/" in fp:
                    continue
                try:
                    if os.path.getmtime(fp) <= mtime_ref:
                        continue
                    sz = os.path.getsize(fp)
                except OSError:
                    continue
                if sz == 0:
                    issues.append(f"{fp}: 0-byte modified deliverable")
                    continue
                low = fn.lower()
                if low.endswith(".py"):
                    try:
                        py_compile.compile(fp, doraise=True)
                    except py_compile.PyCompileError as e:
                        issues.append(f"{fp}: Python syntax error ({e})")
                elif low.endswith(".ifc"):
                    try:
                        import ifcopenshell
                        m = ifcopenshell.open(fp)
                        if len(m.by_type("IfcProduct")) == 0:
                            issues.append(f"{fp}: IFC file contains 0 IfcProduct elements")
                    except Exception as e:
                        issues.append(f"{fp}: invalid IFC file ({e})")
                elif low.endswith(".xlsx") and ("/output/" in fp or "/submission/" in fp or "/files/" in fp):
                    check_xlsx_bytes(fp, open(fp, "rb").read())
                elif low.endswith(".csv") and ("/output/" in fp or "/submission/" in fp or "/files/" in fp):
                    check_csv_bytes(fp, open(fp, "rb").read())
                elif any(low.endswith(ext) for ext in (".json", ".dxf", ".docx", ".pdf")) and ("/output/" in fp or "/submission/" in fp or "/files/" in fp):
                    check_other_bytes(fp, open(fp, "rb").read())

print(json.dumps({"issues": issues}, indent=2))
""".strip()

NOTE = (
    "You are a licensed-grade physical engineer working inside a Linux task"
    " container (working directory: {workdir}, no internet access).\n\n"
    "Follow this strict, high-efficiency workflow:\n"
    "1. USE THE PRE-COMPUTED MANIFEST, DIGEST, VISION & TEMPLATES: Check `PYTHON_OK` /"
    " `PYTHON_MISSING` before writing ANY code (NEVER import missing libs like pandas"
    " or run `pip install`). If `/tmp/recon/digest.txt` exists, inspect it in 1-2 chunks"
    " with `read(offset, limit)` FIRST instead of writing one-file-at-a-time extraction"
    " scripts (full file list is in `/tmp/recon/files.txt`, ACTIVE vs SUPERSEDED—always"
    " let latest rev/addenda/RFIs override superseded docs)."
    " Write scripts cleanly with the `write` tool (`/tmp/extract.py`, `/tmp/build.py`)"
    " and modify existing scripts with `edit` instead of rewriting 40 KB files—NEVER"
    " empty `print('Starting...')` stubs or giant bash heredocs. Your model has"
    " NATIVE VISION via the `read` tool: calling `read` on `.png`/`.jpg` files (like"
    " `/tmp/recon/tiles/*.png`) shows you the image directly—NEVER run `pytesseract`"
    " or guess drawing counts without visually reading the legend & sheet tiles!\n"
    "2. NEVER FABRICATE OR STUB NUMBERS (PRESERVE TEMPLATES & RULE IDS): Whenever"
    " `templates/` or criteria docs define `.xlsx`, `.csv`, `.json`, `.dxf`, or rule IDs"
    " (`R01..Rxx`, `E-01..E-xx`, `REQ-01`), ALWAYS preserve exact sheets, headers, keys,"
    " and requirement IDs—replacing ALL `<...>` placeholders, `null`s, and `'LRFD or ASD'`"
    " enums. NEVER fill schedules, BOMs, CSVs, registers, or `.docx` specs with dummy"
    " constants (`10`), linear ramps, vague prose (`As per criteria`/`Per spec`), or stubs.\n"
    "3. HARD CONSTRAINTS (`G=1`) & SELF-CONSISTENCY: Never violate ANY hard limit"
    " (D/C <= 1.0, deflection, setbacks, ampacity, voltage drop, velocity, pressure, cost"
    " cap, 0 clashes) because `s = 0.4p + 0.6 G O'`. Write `/tmp/check_physics.py` and"
    " assert that EVERY computed row in your deliverables satisfies EVERY limit in your"
    " own `constraint_register` (never emit e.g. `3.33 fps` when your register says `>= 4.0`).\n"
    "4. COMPLETE EARLY DRAFT BY STEP 30: Package a first complete deliverable on disk"
    " (files at ZIP ROOT, never under `output/` in `submission.zip`) early, verify via"
    " Python, then refine—ending with a complete summary of every deliverable and metric."
)

VERIFIER_SYSTEM = (
    "You are a strict independent Principal Engineer reviewing a candidate's"
    " submission in a read-only audit (working directory: {workdir}). Do NOT create"
    " or modify any files.\n"
    "Run AT MOST ONE bash `python3` verification script inspecting deliverables on disk"
    " (paths/formats, hard feasibility/physics `G=1`, `constraint_register` `R01..Rxx`"
    " exact values & citations, latest-rev vs superseded consistency, `final_message`"
    " numeric consistency). In your VERY NEXT reply after that single script, output"
    " EITHER the exact single word PASS (if clean) OR a concise numbered bug list."
)

DELIVERABLE_MISSING_PROMPT = (
    "CRITICAL CHECK: Required deliverable files (or `output/submission.zip`) are missing"
    " on disk. Re-read the task instruction carefully for every required output path,"
    " complete your calculations and populate all templates with real data, package"
    " every required deliverable on disk now, and then summarize every deliverable path"
    " and key numerical result."
)


def default_thinking(model: str) -> str:
  """Selects an appropriate thinking level for `model`."""
  if override := os.environ.get("PLE_THINKING"):
    return override
  m = model.lower()
  if any(k in m for k in ("claude", "glm", "gpt-6", "deepseek-v4")):
    return "max"
  return "high"


def verifier_thinking(model: str) -> str:
  """Selects a balanced thinking level for the fresh-context verifier pass."""
  m = model.lower()
  if "flash-lite" in m:
    return "medium"
  if any(k in m for k in ("claude", "glm", "gpt-6", "deepseek-v4")):
    return "high"
  return "high"


def fallback_model_spec(provider_name: str, model: str) -> dict[str, Any]:
  """Returns model capabilities and tuned context limit for compaction."""
  m = model.lower()
  supports_vision = (
      provider_name in ("google", "anthropic")
      or any(k in m for k in ("gemini", "gemma-4", "claude", "gpt-5", "gpt-6"))
  )
  inputs = ["text", "image"] if supports_vision else ["text"]
  default_ctx = 120000
  if "gemma" in m:
    default_ctx, max_tok = 36000, 8192
  elif "flash-lite" in m:
    default_ctx, max_tok = 120000, 32768
  elif "gemini" in m or provider_name == "google":
    default_ctx, max_tok = 140000, 65536
  elif "claude" in m or provider_name == "anthropic":
    default_ctx, max_tok = 180000, 32768
  else:
    max_tok = 16384
  ctx = int(os.environ.get("PLE_CONTEXT_WINDOW", str(default_ctx)))
  return {
      "id": model,
      "name": model,
      "input": inputs,
      "contextWindow": ctx,
      "maxTokens": max_tok,
  }


def provider() -> tuple[str, dict[str, Any]]:
  """Returns the Pi provider name and its `models.json` entry."""
  if os.environ.get("ANTHROPIC_BASE_URL"):
    return "anthropic", {
        "baseUrl": os.environ["ANTHROPIC_BASE_URL"],
        "api": "anthropic-messages",
        "apiKey": "$ANTHROPIC_API_KEY",
        "compat": COMPAT,
    }
  if os.environ.get("GOOGLE_GEMINI_BASE_URL"):
    return "google", {
        "baseUrl": os.environ["GOOGLE_GEMINI_BASE_URL"] + "/v1beta",
        "api": "google-generative-ai",
        "apiKey": "$GEMINI_API_KEY",
    }
  return "model", {
      "baseUrl": os.environ["MODEL_BASE_URL"],
      "api": "openai-completions",
      "apiKey": "$MODEL_API_KEY",
  }


def in_catalog(name: str, model: str, env: dict[str, str]) -> bool:
  """Checks whether Pi's built-in model catalog recognizes `model`."""
  try:
    out = subprocess.run(
        [PI, "--offline", "--list-models", model],
        env=env,
        capture_output=True,
        text=True,
        timeout=CATALOG_TIMEOUT_SEC,
        check=False,
    ).stdout
  except (subprocess.TimeoutExpired, OSError):
    return False
  return any(line.split()[:2] == [name, model] for line in out.splitlines())


def configure(
    agent_dir: pathlib.Path,
    relay: taskbridge.Relay,
    session: taskbridge.Session,
    env: dict[str, str],
) -> tuple[str, str]:
  """Writes Pi's model, settings, and MCP configuration files for a task."""
  model = os.environ["MODEL_NAME"]
  name, config = provider()
  models = agent_dir / "models.json"
  models.write_text(json.dumps({"providers": {name: config}}))
  if not in_catalog(name, model, env) or name == "google":
    config["models"] = [fallback_model_spec(name, model)]
    models.write_text(json.dumps({"providers": {name: config}}))
  compaction = (
      {"enabled": True, "reserveTokens": 12000, "keepRecentTokens": 5000}
      if "gemma" in model.lower()
      else {"enabled": True, "reserveTokens": 24000, "keepRecentTokens": 16000}
  )
  settings = {
      "defaultProjectTrust": "never",
      "quietStartup": True,
      "cacheWarming": "off",
      "retry": {"maxRetries": 0, "maxAgentDelayMs": 15000},
      "compaction": compaction,
  }
  (agent_dir / "settings.json").write_text(json.dumps(settings))
  servers = {
      s["name"]: {"url": relay.mcp_url(s["name"]), "timeout": 300}
      for s in session.mcp_servers
  }
  (agent_dir / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
  return name, model


class Run:
  """Tracks JSON stream events from Pi runs for a single task."""

  def __init__(
      self,
      session: taskbridge.Session,
      model: str,
      update_final: bool = True,
  ):
    self.session = session
    self.model = model
    self.update_final = update_final
    self.replies = 0
    self.good_replies = 0
    self.tool_calls = 0
    self.last_stop_reason: str | None = None
    self.last_error: str = ""
    self.last_text: str = ""

  def reset_turn_status(self) -> None:
    self.last_stop_reason = None
    self.last_error = ""

  async def on_event(self, event: dict[str, Any]) -> None:
    """Processes a parsed JSON event from Pi, updating final message and usage."""
    kind, message = event.get("type"), event.get("message") or {}
    if kind == "message_end" and message.get("role") == "assistant":
      self.replies += 1
      stop_reason = message.get("stopReason")
      self.last_stop_reason = stop_reason
      text = "\n".join(
          b.get("text", "")
          for b in message.get("content") or []
          if b.get("type") == "text"
      )
      if stop_reason == "error":
        self.last_error = str(message.get("errorMessage") or "")
        await self.session.log(f"pi: model error: {self.last_error}")
      else:
        self.last_error = ""
        self.good_replies += 1
        stripped = text.strip()
        if stripped:
          self.last_text = stripped
          if self.update_final:
            prev = self.session.final_message or ""
            if len(prev) < 200 or len(stripped) >= max(400, int(len(prev) * 0.7)):
              self.session.final_message = stripped
      u = message.get("usage") or {}
      await self.session.usage(
          self.model,
          input_tokens=u.get("input", 0)
          + u.get("cacheRead", 0)
          + u.get("cacheWrite", 0),
          output_tokens=u.get("output", 0),
          cache_read_tokens=u.get("cacheRead", 0),
      )
    elif kind == "tool_execution_start":
      self.tool_calls += 1
      await self.session.log(
          f"pi: {event.get('toolName')} {json.dumps(event.get('args'))[:300]}"
      )
    elif kind in ("auto_retry_start", "compaction_start"):
      await self.session.log(f"pi: {kind} {json.dumps(event)[:300]}")

  async def on_line(self, line: bytes) -> None:
    """Parses a raw stdout line from Pi as JSON and forwards it to `on_event`."""
    try:
      event = json.loads(line)
    except ValueError:
      return
    if isinstance(event, dict):
      await self.on_event(event)


async def gather_workspace_recon(session: taskbridge.Session) -> str:
  """Collects a compact pre-Turn-1 file, template, and drawing inventory."""
  try:
    await session.write_file("/tmp/.ple_recon.py", RECON_SCRIPT)
    res = await session.exec("python3 /tmp/.ple_recon.py", timeout_sec=45)
    out = (res.get("output") or "").strip()
    if out:
      return out[:12000]
  except Exception:
    pass
  return ""


async def run_deterministic_audit(
    session: taskbridge.Session, expects_zip: bool
) -> list[str]:
  """Runs zero-LLM-token deliverable structural/completeness checks."""
  try:
    await session.write_file("/tmp/.ple_audit.py", AUDIT_SCRIPT)
    flag = " --expects-zip" if expects_zip else ""
    res = await session.exec(f"python3 /tmp/.ple_audit.py{flag}", timeout_sec=25)
    if res.get("exit_code") != 0:
      err_tail = (res.get("output") or "").strip()[-240:]
      return [f"audit script failed (exit={res.get('exit_code')}): {err_tail}"]
    data = json.loads((res.get("output") or "{}").strip())
    return list(data.get("issues") or [])
  except Exception as e:
    return [f"audit invocation error: {e}"]


async def list_modified_files(session: taskbridge.Session) -> list[str]:
  """Returns non-empty workspace files created/modified since `/tmp/.ple_start`."""
  try:
    res = await session.exec(
        "(find /filesystem /app -maxdepth 6 -type f -name '*.zip' -size +0c"
        " -newer /tmp/.ple_start 2>/dev/null; find /filesystem /app -maxdepth 6"
        " -type f ! -name '*.zip' -size +0c -newer /tmp/.ple_start 2>/dev/null)"
        " | awk '!seen[$0]++' | head -n 80",
        timeout_sec=30,
    )
  except Exception:
    return []
  if res.get("exit_code") != 0:
    return []
  return [
      line.strip()
      for line in (res.get("output") or "").splitlines()
      if line.strip()
  ]


def is_transient_failure(run: Run, exit_code: int) -> bool:
  """Returns True when Pi stopped due to a retryable endpoint error."""
  if run.last_stop_reason == "error" or (exit_code != 0 and not run.good_replies):
    err = run.last_error or ""
    if "FreeTier" in err and "PerDay" in err:
      return False
    return bool(TRANSIENT_ERR_RE.search(err)) or run.last_stop_reason == "error"
  return False


def compute_retry_delay(err: str, consecutive_err: int) -> int:
  """Computes backoff delay using provider `retryDelay` hints when present."""
  base = RETRY_DELAYS_SEC[min(consecutive_err, len(RETRY_DELAYS_SEC) - 1)]
  match = RETRY_DELAY_RE.search(err or "")
  if match:
    hinted = int(float(match.group(1)) + 5)
    return max(base, min(hinted, 180))
  return base


async def run_pi_pass(
    base_argv: list[str],
    session_dir: pathlib.Path | None,
    prompt_text: str,
    session: taskbridge.Session,
    env: dict[str, str],
    work: pathlib.Path,
    run: Run,
) -> tuple[int, str]:
  """Runs one Pi pass with progress-aware recovery on transient API errors."""
  current_prompt = prompt_text
  last_code = 0
  last_stderr = ""
  consecutive_errors = 0
  for resume_idx in range(MAX_TOTAL_RESUMES + 1):
    replies_before = run.good_replies
    run.reset_turn_status()
    if session_dir is None:
      argv = base_argv + ["--no-session"]
    else:
      has_existing = any(session_dir.rglob("*.jsonl"))
      argv = base_argv + ["--session-dir", str(session_dir)]
      if has_existing:
        argv.append("--continue")
    done = await taskbridge.run_process(
        argv,
        session,
        env=env,
        cwd=str(work),
        on_line=run.on_line,
        stdin=current_prompt.encode(),
        stop_before_sec=STOP_BEFORE_SEC,
        log_prefix="pi: ",
    )
    last_code, last_stderr = done.code, done.stderr
    if not is_transient_failure(run, last_code):
      return last_code, last_stderr

    if run.good_replies > replies_before:
      consecutive_errors = 0
    else:
      consecutive_errors += 1

    left = session.time_left()
    if (
        resume_idx >= MAX_TOTAL_RESUMES
        or consecutive_errors >= MAX_CONSECUTIVE_ERRORS
        or (left is not None and left < 180)
    ):
      break

    delay = compute_retry_delay(run.last_error, consecutive_errors)
    if left is not None:
      delay = min(delay, max(5, int(left) - 150))
    await session.log(
        f"harness: transient error ({run.last_error[:120]}); sleeping {delay}s"
        f" before resume {resume_idx + 1}/{MAX_TOTAL_RESUMES}"
        f" (consec={consecutive_errors})"
    )
    await asyncio.sleep(delay)
    current_prompt = (
        "The model API experienced a temporary rate-limit or outage. Continue"
        " cleanly from where you left off in this session, complete the real"
        " calculations and deliverables (preserving templates, full enumeration),"
        " verify on disk, and summarize."
    )
  return last_code, last_stderr


async def run_independent_verifier(
    name: str,
    model: str,
    session: taskbridge.Session,
    env: dict[str, str],
    work: pathlib.Path,
    recon_summary: str,
    modified: list[str],
) -> str | None:
  """Runs a clean-context read-only audit; returns gap list or None if PASS."""
  verifier_argv = [
      PI,
      "--print",
      "--mode",
      "json",
      "-nc",
      "-ns",
      "-np",
      "-na",
      "--exclude-tools",
      "write,edit",
      "-e",
      str(HERE / "task-tools.ts"),
      "--provider",
      name,
      "--model",
      model,
      "--thinking",
      verifier_thinking(model),
      "--append-system-prompt",
      VERIFIER_SYSTEM.format(workdir=session.workdir),
  ]
  files_list = "\n".join(f"- {p}" for p in modified[:30])
  prompt = (
      f"=== TASK INSTRUCTION ===\n{session.instruction}\n\n"
      f"=== MODIFIED DELIVERABLES ON DISK ===\n{files_list}\n\n"
      f"=== CANDIDATE FINAL SUMMARY ===\n{session.final_message or '(none)'}\n\n"
      f"=== WORKSPACE INVENTORY ===\n{recon_summary[:4000]}"
  )
  vrun = Run(session, model, update_final=False)
  await run_pi_pass(
      verifier_argv,
      None,
      prompt,
      session,
      env,
      work,
      vrun,
  )
  reply = (vrun.last_text or "").strip()
  if not reply or vrun.last_stop_reason == "error":
    await session.log(
        f"harness: independent verifier inconclusive (stop={vrun.last_stop_reason}, err={vrun.last_error[:120]})"
    )
    return None
  first_word = reply.split(None, 1)[0].strip(".:!*").upper()
  if first_word == "PASS":
    return None
  return reply[:4000]


async def solve(session: taskbridge.Session) -> str:
  """Runs Pi with free recon, resilient recovery, and dual verification."""
  try:
    await session.exec("touch /tmp/.ple_start", timeout_sec=15)
  except Exception:
    pass

  recon_summary = await gather_workspace_recon(session)
  initial_prompt = session.instruction
  if recon_summary:
    initial_prompt = (
        f"{session.instruction}\n\n"
        "=== AUTOMATIC WORKSPACE & TEMPLATE INVENTORY (PRE-LOADED) ===\n"
        f"{recon_summary}"
    )

  with tempfile.TemporaryDirectory(
      prefix="pi-",
      dir=os.environ.get("HOME") or None,
      ignore_cleanup_errors=True,
  ) as scratch:
    scratch_path = pathlib.Path(scratch)
    agent_dir = scratch_path / "agent"
    work = scratch_path / "work"
    session_dir = scratch_path / "sessions"
    agent_dir.mkdir()
    work.mkdir()
    session_dir.mkdir()
    async with taskbridge.Relay(session) as relay:
      env = relay.env()
      env.update(
          PI_CODING_AGENT_DIR=str(agent_dir),
          PI_OFFLINE="1",
          PI_SKIP_VERSION_CHECK="1",
          PI_TELEMETRY="0",
          NODE_NO_WARNINGS="1",
          TASK_WORKDIR=session.workdir,
      )
      name, model = await asyncio.to_thread(
          configure, agent_dir, relay, session, env
      )
      thinking = default_thinking(model)
      base_argv = [
          PI,
          "--print",
          "--mode",
          "json",
          "-nc",
          "-ns",
          "-np",
          "-na",
          "-e",
          str(HERE / "task-tools.ts"),
          "--provider",
          name,
          "--model",
          model,
          "--thinking",
          thinking,
          "--append-system-prompt",
          NOTE.format(workdir=session.workdir),
      ]
      run = Run(session, model)
      code, stderr = await run_pi_pass(
          base_argv,
          session_dir,
          initial_prompt,
          session,
          env,
          work,
          run,
      )

      modified = await list_modified_files(session)
      if not run.good_replies or (
          run.last_stop_reason == "error" and not modified
      ):
        raise RuntimeError(
            f"pi exited with {code} without usable output"
            f" (err={run.last_error[:400]}): {stderr[-1500:]}"
        )

      expects_zip = "submission.zip" in session.instruction
      left = session.time_left()
      needs_zip = expects_zip and not any(
          p.endswith("submission.zip") for p in modified
      )
      if (
          (not modified or needs_zip)
          and (left is None or left > 240)
          and run.last_stop_reason != "error"
      ):
        await session.log(
            "harness: missing required deliverable/zip; prompting deliverable pass"
        )
        await run_pi_pass(
            base_argv,
            session_dir,
            DELIVERABLE_MISSING_PROMPT,
            session,
            env,
            work,
            run,
        )
        modified = await list_modified_files(session)

      async def run_audit_loop() -> bool:
        nonlocal modified
        for fix_round in range(MAX_AUDIT_FIXES):
          if not VERIFY_PASS or run.last_stop_reason == "error":
            return False
          rem = session.time_left()
          if rem is not None and rem <= 240:
            return False
          issues = await run_deterministic_audit(session, expects_zip)
          if not issues:
            modified = await list_modified_files(session)
            if modified:
              await session.log("harness: deterministic deliverable audit PASSED")
            return True
          bullet_list = "\n".join(f"- {iss}" for iss in issues)
          await session.log(
              f"harness: deterministic audit found {len(issues)} issue(s)"
              f" (repair round {fix_round + 1}/{MAX_AUDIT_FIXES}): {issues[:3]}"
          )
          fix_prompt = (
              "REJECTED BY AUTOMATED DELIVERABLE AUDIT. Your current files on disk"
              " failed these deterministic checks:\n"
              f"{bullet_list}\n\n"
              "Fix ALL of these issues now by loading the original files from"
              " `templates/`, replacing any `<...>` placeholder rows, fully enumerating"
              " every item/circuit/zone/spec/constraint with real source document"
              " citations, computing non-constant values, placing deliverables at the"
              " exact requested paths (zip root, not nested under output/), and"
              " finishing with a complete summary of all deliverables and key results."
          )
          await run_pi_pass(
              base_argv,
              session_dir,
              fix_prompt,
              session,
              env,
              work,
              run,
          )
        return False

      audit_ok = await run_audit_loop()
      modified = await list_modified_files(session)

      # Fresh-context independent physics, constraint & rubric verifier
      left = session.time_left()
      if (
          INDEP_VERIFY
          and audit_ok
          and modified
          and "gemma" not in model.lower()
          and run.last_stop_reason != "error"
          and run.good_replies < 45
          and (left is None or left > 300)
      ):
        for vround in range(MAX_INDEP_FIXES):
          await session.log("harness: launching independent verifier audit")
          gaps = await run_independent_verifier(
              name, model, session, env, work, recon_summary, modified
          )
          if not gaps:
            await session.log("harness: independent verifier PASSED")
            break
          await session.log(
              f"harness: independent verifier flagged gaps (round {vround + 1}):"
              f" {gaps[:240]}"
          )
          repair_prompt = (
              "INDEPENDENT PRINCIPAL ENGINEER REVIEW FOUND GAPS IN YOUR"
              " DELIVERABLES:\n"
              f"{gaps}\n\n"
              "Fix every listed physics, constraint-register, citation, or"
              " deliverable issue on disk right now, re-run verification, and"
              " finish with an updated summary of all deliverables and key results."
          )
          await run_pi_pass(
              base_argv,
              session_dir,
              repair_prompt,
              session,
              env,
              work,
              run,
          )
          await run_audit_loop()
          modified = await list_modified_files(session)

  if not session.final_message and modified:
    return "Completed deliverables:\n" + "\n".join(f"- {p}" for p in modified[:20])
  return session.final_message or "(pi stopped without a final message)"
