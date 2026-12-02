"""
Inspect AoT3 files WITHOUT extracting them (no disk space used).

- summarize_types: one row per file type: how many, how big, how many are in the demo, first bytes (magic)
- peek_files: hex view of the first bytes of matching files

Both work from the TOC made by rdb_extract.make_toc.
"""

import csv
import os
from custom_libraries import rdb_extract

PEEK_BYTES = 32


def show_data(data):
    hex_str = " ".join(f"{b:02x}" for b in data)
    ascii_str = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    print(f"{hex_str}  |  {ascii_str}")


def read_first_bytes(RELEASE_FOLDER, row, byte_count=PEEK_BYTES):
    ### only the first chunk gets decompressed, so this is fast even for huge files
    first_piece = next(rdb_extract.read_entry_data(f"{RELEASE_FOLDER}/{row['container']}", int(row["offset"])), b"")
    return first_piece[:byte_count]


def summarize_types(RELEASE_FOLDER, TOC_FILE, OUTPUT_PATH):
    ### group toc rows by type
    types = {}

    with open(TOC_FILE, "r", encoding="utf-8") as toc:
        for row in csv.DictReader(toc):
            type_name = row["type_name"]

            if type_name not in types:
                types[type_name] = {
                    "type_name": type_name,
                    "type_ktid": row["type_ktid"],
                    "extension": row["extension"],
                    "files": 0,
                    "available": 0,
                    "total_mb": 0.0,
                    "available_mb": 0.0,
                    "magic": "",
                    "example": row["name"],
                }

            summary = types[type_name]
            size_mb = int(row["file_size"]) / 1024 ** 2

            summary["files"] += 1
            summary["total_mb"] += size_mb

            if row["available"] == "True":
                summary["available"] += 1
                summary["available_mb"] += size_mb

                # read magic bytes of the first available file of this type
                if not summary["magic"]:
                    first_bytes = read_first_bytes(RELEASE_FOLDER, row, 8)
                    summary["magic"] = "".join(chr(b) if 32 <= b < 127 else "." for b in first_bytes)

    ### biggest types first
    rows = sorted(types.values(), key=lambda summary: summary["total_mb"], reverse=True)

    toc_stem = os.path.splitext(os.path.basename(TOC_FILE))[0].replace("_toc", "")
    SUMMARY_FILE = f"{OUTPUT_PATH}/{toc_stem}_types.csv"

    with open(SUMMARY_FILE, "w", newline="", encoding="utf-8") as summary_file:
        writer = csv.DictWriter(summary_file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for summary in rows:
            writer.writerow({**summary,
                             "total_mb": round(summary["total_mb"], 2),
                             "available_mb": round(summary["available_mb"], 2)})

    print(f"\n{'type':<48} {'ext':<10} {'files':>6} {'in demo':>8} {'MB':>10} {'magic':<10}")
    for summary in rows:
        short_type = summary["type_name"].replace("TypeInfo::Resource::", "")
        print(f"{short_type:<48} {summary['extension']:<10} {summary['files']:>6} {summary['available']:>8} "
              f"{summary['available_mb']:>10.1f} {summary['magic']:<10}")

    print(f"\nType summary written: {SUMMARY_FILE}")
    return SUMMARY_FILE


def peek_files(RELEASE_FOLDER, TOC_FILE, NAME_CONTAINS, MAX_PEEKS=10):
    ### print the first bytes of files whose name contains NAME_CONTAINS
    matches = rdb_extract.select_files(TOC_FILE, NAME_CONTAINS=NAME_CONTAINS, MAX_FILES=MAX_PEEKS)

    print(f"\nPeek '{NAME_CONTAINS}': {len(matches)} files")
    for row in matches:
        print(f"{row['entry']} {row['file_name']} ({int(row['file_size'])} bytes)")
        show_data(read_first_bytes(RELEASE_FOLDER, row))
